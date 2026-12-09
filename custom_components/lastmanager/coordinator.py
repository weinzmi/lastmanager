"""Verbindet die Regellogik mit Home Assistant."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from copy import deepcopy
from dataclasses import asdict, fields
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import battery
from .const import (
    BATTERY_CMDS,
    CONF_GRID,
    CONF_INVERT,
    CONF_LIMIT,
    CONF_MARGIN,
    DOMAIN,
    ENFORCE_S,
    EVENT,
    HIST_MAX,
    LOG_MAX,
    SERIES_MAX,
    SERIES_S,
    FAILSAFE_S,
    INTERVAL_S,
    SIGNAL,
    STALE_S,
)
from .const import (
    CONF_MODE,
    CONF_NORMAL,
    CONF_NOTIFY,
    CONF_NOTIFY_LEVEL,
    CONF_NOTIFY_SERVICES,
    LEVELS,
    CONF_OUTAGE_DELAY,
    CONF_RESTORE_DELAY,
    CONF_STAGGER,
)
from .core import Action, Controller, Device, Memory, Reading, Window

_LOGGER = logging.getLogger(__name__)
BAD = ("unknown", "unavailable", "", None)


STATUS_NAMES = {
    "start": "Start",
    "ok": "in Ordnung",
    "begrenzt": "begrenzt",
    "ueberlast": "über dem Budget",
    "aus": "aus",
    "keine_messung": "keine Messung",
    "netzausfall": "Netzausfall",
}


def store_for(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")


async def async_execute(
    hass: HomeAssistant, cfg: dict, action: Action, snapshot: dict | None = None
) -> None:
    """Eine Aktion auf die Entitäten eines Geräts anwenden."""
    if action.cmd in BATTERY_CMDS:
        snapshot = {} if snapshot is None else snapshot
        if action.cmd == "bat":
            await battery.async_discharge(hass, cfg, snapshot, action.value)
        elif action.cmd == "bat_stop":
            await battery.async_stop_discharge(hass, snapshot)
        else:
            await battery.async_charger(
                hass, cfg, snapshot, action.cmd == "charge_on"
            )
        return
    if action.cmd == "setpoint":
        entity = cfg["setpoint_entity"]
        domain = entity.split(".")[0]
        if domain == "climate":
            service, data = "set_temperature", {"temperature": action.value}
        else:
            service, data = "set_value", {"value": action.value}
        await hass.services.async_call(
            domain, service, {"entity_id": entity, **data}, blocking=True
        )
        return
    if action.cmd == "amps":
        entity = cfg["amps_entity"]
        domain = entity.split(".")[0]
        if domain == "select":
            service, data = "select_option", {"option": str(int(action.value))}
        else:
            service, data = "set_value", {"value": action.value}
        await hass.services.async_call(
            domain, service, {"entity_id": entity, **data}, blocking=True
        )
        return
    entity = cfg["switch_entity"]
    if entity.split(".")[0] == "select":
        option = (
            cfg.get("on_option") or "neutral"
            if action.cmd == "on"
            else cfg.get("off_option") or "dont_charge"
        )
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": entity, "option": option},
            blocking=True,
        )
    else:
        await hass.services.async_call(
            "homeassistant",
            f"turn_{action.cmd}",
            {"entity_id": entity},
            blocking=True,
        )


class Manager:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store = store_for(hass, entry)
        self.configs: dict[str, dict] = {}
        self.window = Window()
        self.enabled = True
        self.dry_run = True  # erst beobachten, dann scharf schalten
        self.use_battery = False
        self.snapshots: dict[str, dict] = {}  # Wechselrichter-Zustand vorher
        self.month = ""
        self.month_peak = 0.0
        self.status = "start"
        self.allowed: float | None = None
        self.last_action = ""
        self._lock = asyncio.Lock()
        self._missing_since: float | None = None
        self._normal_since: float | None = None
        self._abnormal_since: float | None = None
        self._enforced: dict[str, float] = {}
        self._finish_retry_at = 0.0
        self._restore_warned = False
        self._logged: dict[str, tuple] = {}
        self.log: deque[dict] = deque(maxlen=LOG_MAX)
        self.series: deque[list] = deque(maxlen=SERIES_MAX)
        self.hist: deque[list] = deque(maxlen=HIST_MAX)
        self._series_at = 0.0
        self._failsafe_notified = False
        self._last_status: str | None = None
        self._unsub = None
        self._unsub_stop = None

    @property
    def target_w(self) -> float:
        d = self.entry.data
        return (d[CONF_LIMIT] - d[CONF_MARGIN]) * 1000

    async def async_start(self) -> None:
        saved = await self.store.async_load() or {}
        self.enabled = saved.get("enabled", True)
        self.dry_run = saved.get("dry_run", True)
        self.use_battery = saved.get("use_battery", False)
        self.month = saved.get("month", "")
        self.month_peak = saved.get("month_peak", 0.0)
        self.log.extend(saved.get("log", []))
        self.hist.extend(saved.get("hist", []))
        if win := saved.get("window"):
            self.window.__dict__.update(win)

        devices = []
        names = {f.name for f in fields(Device)}
        for sid, sub in self.entry.subentries.items():
            cfg = dict(sub.data)
            self.configs[sid] = cfg
            values = {k: v for k, v in cfg.items() if k in names}
            values["phases"] = int(values.get("phases", 3))
            for key in ("priority", "priority_off"):
                if values.get(key) is not None:
                    values[key] = int(values[key])
            if values.get("priority_charge") is not None:
                values["priority_charge"] = int(values["priority_charge"])
            values["can_off"] = bool(cfg.get("switch_entity"))
            devices.append(Device(id=sid, kind=sub.subentry_type, **values))

        memory = {}
        for sid, item in saved.get("devices", {}).items():
            mem = Memory(**item["memory"])
            mem.idle_since = None
            snapshot = item.get("snapshot", {})
            if sid in self.configs:
                memory[sid] = mem
                self.snapshots[sid] = snapshot
                continue
            if "settings" in snapshot:
                await self._safe_execute(
                    item["config"], Action(sid, "bat_stop"), snapshot
                )
            if "charger" in snapshot:
                await self._safe_execute(
                    item["config"], Action(sid, "charge_on"), snapshot
                )
            # Gerät wurde gelöscht, während es abgeschaltet/gedrosselt war
            cfg = item["config"]
            if mem.restore_a is not None:
                await self._safe_execute(cfg, Action(sid, "amps", mem.restore_a))
            if mem.shed_off:
                await self._safe_execute(cfg, Action(sid, "on"))
            if mem.saved_value is not None:
                await self._safe_execute(
                    cfg, Action(sid, "setpoint", mem.saved_value)
                )
        self.controller = Controller(devices, memory)
        self.controller.use_battery = self.use_battery
        self.controller.outage = saved.get("outage", False)
        self.controller.stagger_s = self.entry.data.get(CONF_STAGGER, 300)
        if any(m.outage for m in memory.values()):
            # nach einem Neustart nicht sofort alles wieder einschalten
            self.controller.next_restore = time.time() + 60
        # nach einem Absturz nicht im Entlademodus weiterlaufen
        for mem in self.controller.memory.values():
            mem.bat_a = None
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_on_ha_stop
        )

        self._unsub = async_track_time_interval(
            self.hass, self.async_tick, timedelta(seconds=INTERVAL_S)
        )

    async def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
        if self._unsub_stop:
            self._unsub_stop()
            self._unsub_stop = None
        await self._async_halt()

    async def _async_on_ha_stop(self, _event) -> None:
        self._unsub_stop = None
        if self._unsub:
            self._unsub()
            self._unsub = None
        await self._async_halt()

    async def _async_halt(self) -> None:
        """Entladung beenden, bevor niemand mehr aufpasst."""
        async with self._lock:
            for mem in self.controller.memory.values():
                mem.bat_a = None
                mem.charge_stopped = False
            await self._finish_battery(force=True)
            await self.store.async_save(self._data())

    async def _finish_battery(self, force: bool = False) -> None:
        """Offene Rückstellungen (auch fehlgeschlagene) nachholen.

        Schlägt es fehl, wird frühestens nach einer Minute erneut versucht,
        damit der Wechselrichter nicht mit Schreibzugriffen überhäuft wird.
        """
        if not force and time.time() < self._finish_retry_at:
            return
        ok = True
        for sid, snapshot in self.snapshots.items():
            mem = self.controller.memory[sid]
            if "settings" in snapshot and mem.bat_a is None:
                ok &= await self._safe_execute(
                    self.configs[sid], Action(sid, "bat_stop"), snapshot
                )
            if "charger" in snapshot and not mem.charge_stopped:
                ok &= await self._safe_execute(
                    self.configs[sid], Action(sid, "charge_on"), snapshot
                )
        if ok:
            self._restore_warned = False
            return
        self._finish_retry_at = time.time() + 60
        if not self._restore_warned:
            self._restore_warned = True
            await self._notify_user(
                "Lastmanager: Wechselrichter-Einstellungen konnten nicht "
                "zurückgestellt werden. Es wird weiter versucht. Bitte prüfen.",
                "error",
            )

    def _data(self) -> dict:
        return {
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "use_battery": self.use_battery,
            "outage": self.controller.outage,
            "month": self.month,
            "month_peak": self.month_peak,
            "window": dict(self.window.__dict__),
            "log": list(self.log),
            "hist": list(self.hist),
            "devices": {
                sid: {
                    "memory": asdict(m),
                    "config": self.configs[sid],
                    "snapshot": self.snapshots.get(sid, {}),
                }
                for sid, m in self.controller.memory.items()
                if sid in self.configs
            },
        }

    def _power(self, entity_id: str | None) -> float | None:
        if not entity_id or (state := self.hass.states.get(entity_id)) is None:
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        if state.attributes.get("unit_of_measurement") == "kW":
            value *= 1000
        return value

    def _battery_reading(self, cfg: dict) -> Reading:
        power = self._power(cfg["power_sensor"])
        if power is not None and cfg.get("invert_power"):
            power = -power
        reading = Reading(
            power_w=power, charger_on=battery.is_charger_on(self.hass, cfg)
        )
        state = self.hass.states.get(cfg["soc_entity"])
        try:
            reading.soc = float(state.state)
        except (AttributeError, ValueError):
            reading.available = False
        current = self.hass.states.get(cfg["current_entity"])
        if power is None or current is None or current.state in BAD:
            reading.available = False
        return reading

    def _setpoint_reading(self, cfg: dict) -> Reading:
        entity = cfg["setpoint_entity"]
        state = self.hass.states.get(entity)
        reading = Reading(power_w=self._power(cfg.get("power_sensor")))
        try:
            raw = (
                state.attributes.get("temperature")
                if entity.startswith("climate.")
                else state.state
            )
            reading.value = float(raw)
        except (AttributeError, TypeError, ValueError):
            reading.available = False
        return reading

    def _reading(self, cfg: dict) -> Reading:
        if "soc_entity" in cfg:
            return self._battery_reading(cfg)
        if "setpoint_entity" in cfg:
            return self._setpoint_reading(cfg)
        reading = Reading(power_w=self._power(cfg.get("power_sensor")))
        if entity := cfg.get("switch_entity"):
            state = self.hass.states.get(entity)
            if state is None or state.state in BAD:
                reading.available = False
            elif entity.split(".")[0] == "select":
                reading.is_on = state.state != (cfg.get("off_option") or "dont_charge")
            else:
                reading.is_on = state.state == "on"
        if entity := cfg.get("amps_entity"):
            state = self.hass.states.get(entity)
            try:
                reading.amps = float(state.state)
            except (AttributeError, ValueError):
                reading.available = False
        return reading

    def _grid(self) -> float | None:
        entity = self.entry.data[CONF_GRID]
        state = self.hass.states.get(entity)
        if state is None or state.state in BAD:
            return None
        if (dt_util.utcnow() - state.last_reported).total_seconds() > STALE_S:
            return None
        value = self._power(entity)
        if value is not None and self.entry.data.get(CONF_INVERT):
            value = -value
        return value

    async def _safe_execute(
        self, cfg: dict, action: Action, snapshot: dict | None = None
    ) -> bool:
        """Aktion ausführen. Liefert False, wenn sie nicht gelungen ist."""
        try:
            await async_execute(self.hass, cfg, action, snapshot)
        except battery.BatteryError as err:
            _LOGGER.error("Batterie %s: %s", cfg.get("name"), err)
            if action.cmd == "bat":
                await self._battery_failed(str(err))
            return False
        except Exception:  # ein defektes Gerät darf die Regelung nicht stoppen
            _LOGGER.exception("Schalten von %s fehlgeschlagen", cfg.get("name"))
            return False
        return True

    async def _battery_failed(self, why: str) -> None:
        """Einstellungen ließen sich nicht sicher setzen: Batterie-Funktion aus.

        Der Regler stellt danach den vorherigen Zustand wieder her.
        """
        self.use_battery = False
        self.controller.use_battery = False
        for mem in self.controller.memory.values():
            mem.bat_a = None
        self.last_action = f"Batterie abgeschaltet: {why}"
        self._log("Batterie", self.last_action, "error")
        await self._notify_user(
            "Lastmanager: Die Batterie-Funktion wurde abgeschaltet und alles wird "
            f"zurückgestellt. Grund: {why}",
            "error",
        )

    async def _enforce_battery(self, now: float) -> None:
        """Prüfen, ob der Wechselrichter die Einstellungen behalten hat."""
        for sid, mem in self.controller.memory.items():
            cfg = self.configs.get(sid)
            if cfg is None or "soc_entity" not in cfg or mem.bat_a is None:
                continue
            if now - self._enforced.get(sid, 0) < ENFORCE_S:
                continue
            self._enforced[sid] = now
            await self._safe_execute(
                cfg, Action(sid, "bat", mem.bat_a), self.snapshots.setdefault(sid, {})
            )

    async def _apply(self, actions: list[Action], dry: bool) -> None:
        # Batterie zuletzt: Das Bestätigen der Wechselrichter-Einstellungen kann
        # dauern, die schnellen Schaltvorgänge sollen nicht darauf warten.
        actions = [a for a in actions if a.cmd not in BATTERY_CMDS] + [
            a for a in actions if a.cmd in BATTERY_CMDS
        ]
        for action in actions:
            cfg = self.configs[action.device_id]
            key = (action.cmd, action.value)
            if dry and self._logged.get(action.device_id) == key:
                continue
            self._logged[action.device_id] = key
            text = f"{cfg['name']}: {action.cmd}"
            if action.cmd in BATTERY_CMDS:
                text = f"{cfg['name']}: " + {
                    "bat": "entladen mit max.",
                    "bat_stop": "Entladung beenden",
                    "charge_off": "Netzladen aus",
                    "charge_on": "Netzladen wieder ein",
                }[action.cmd]
            if action.cmd == "setpoint":
                text = f"{cfg['name']}: Sollwert {action.value:g}"
            elif action.value is not None:
                text += f" {action.value:g} A"
            text += f" ({action.reason})"
            if dry:
                text = "[Test] " + text
            self.last_action = text
            _LOGGER.info(text)
            self._log(cfg["name"], text, action.cmd, action.value, dry)
            self.hass.bus.async_fire(
                EVENT, {"device": cfg["name"], "text": text, "test": dry}
            )
            if dry:
                await self._notify_user(text, "debug", log=False)
                continue
            ok = await self._safe_execute(
                cfg, action, self.snapshots.setdefault(action.device_id, {})
            )
            if action.cmd == "bat":
                self._enforced[action.device_id] = time.time()
            if not ok and action.cmd not in BATTERY_CMDS:
                await self._notify_user(
                    f"{cfg['name']}: Schalten fehlgeschlagen ({action.cmd}). "
                    "Bitte Gerät prüfen.",
                    "error",
                )
            elif ok:
                important = action.cmd == "off" or action.reason in (
                    "Netzausfall",
                    "Netz wieder da",
                )
                await self._notify_user(
                    text, "warning" if important else "info", log=False
                )

    async def async_tick(self, _now=None) -> None:
        if self._lock.locked():
            return
        async with self._lock:
            await self._tick(time.time())
            await self._finish_battery()
            await self._notify_status()
        self._notify()

    async def _tick(self, now: float) -> None:
        readings = {sid: self._reading(cfg) for sid, cfg in self.configs.items()}

        # Im Testmodus auf einer Kopie rechnen: nichts gilt als geschaltet
        controller = deepcopy(self.controller) if self.dry_run else self.controller

        if self.enabled:
            await self._handle_outage(now, controller, readings)
        if controller.outage:
            self.status = "netzausfall"
            self.allowed = None
            self.window = Window()  # Ausfallwerte nicht in die Statistik
            self.store.async_delay_save(self._data, 10)
            return
        grid = self._grid()

        if grid is None:
            self.status = "keine_messung"
            self.allowed = None
            if self._missing_since is None:
                self._missing_since = now
            if self.enabled and now - self._missing_since >= FAILSAFE_S:
                await self._apply(controller.failsafe(now, readings), self.dry_run)
                if not self._failsafe_notified and not self.dry_run:
                    self._failsafe_notified = True
                    await self._notify_user(
                        "Keine Netzmessung seit über einer Minute: regelbare "
                        "Verbraucher wurden auf das Minimum begrenzt.",
                        "error",
                    )
            return
        self._missing_since = None
        if self._failsafe_notified:
            self._failsafe_notified = False
            await self._notify_user("Netzmessung ist wieder da.", "info")

        month = dt_util.now().strftime("%Y-%m")
        finished = self.window.add(now, grid)
        if month != self.month:
            self.month, self.month_peak, finished = month, 0.0, None
        if finished is not None:
            self.month_peak = max(self.month_peak, finished)
            self.hist.append([round(now - now % 900 - 900), round(finished)])
        self.allowed = self.window.allowed(now, self.target_w)
        if now - self._series_at >= SERIES_S:
            self._series_at = now
            self.series.append([round(now), round(grid), round(self.allowed)])

        if not self.enabled:
            self.status = "aus"
        else:
            actions = controller.update(
                now, grid, self.allowed, self.target_w, readings
            )
            if self.dry_run:
                self.controller.calm_since = controller.calm_since
                self.controller.last_action = controller.last_action
            await self._apply(actions, self.dry_run)
            if not self.dry_run:
                await self._enforce_battery(now)
            limited = bool(self.limited_devices())
            if grid > self.allowed:
                self.status = "ueberlast"
            elif limited:
                self.status = "begrenzt"
            else:
                self.status = "ok"
        self.store.async_delay_save(self._data, 10)

    async def _handle_outage(
        self, now: float, controller: Controller, readings: dict[str, Reading]
    ) -> None:
        cfg = self.entry.data
        entity = cfg.get(CONF_MODE)
        state = self.hass.states.get(entity) if entity else None
        if state is None or state.state in BAD:
            return  # unbekannt: Zustand beibehalten
        normal = str(cfg.get(CONF_NORMAL, "Hybrid")).strip().lower()
        want = None
        if state.state.strip().lower() == normal:
            self._abnormal_since = None
            self._normal_since = self._normal_since or now
            if now - self._normal_since >= cfg.get(CONF_RESTORE_DELAY, 300):
                want = False
        else:
            self._normal_since = None
            self._abnormal_since = self._abnormal_since or now
            if now - self._abnormal_since >= cfg.get(CONF_OUTAGE_DELAY, 10):
                want = True
        if want is None or want == controller.outage:
            return
        await self._apply(controller.set_outage(want, now, readings), self.dry_run)
        if self.dry_run:
            return
        if want:
            await self._notify_user(
                "Netzausfall: E-Autos werden nicht geladen, Peak Shaving pausiert",
                "warning",
            )
        else:
            await self._notify_user(
                "Netz wieder da: Verbraucher werden nacheinander freigegeben",
                "warning",
            )

    def _log(self, device, text, cmd="info", value=None, test=False) -> None:
        self.log.append(
            {
                "t": round(time.time()),
                "device": device,
                "text": text,
                "cmd": cmd,
                "value": value,
                "test": test,
            }
        )

    def _services(self) -> list[str]:
        data = self.entry.data
        found = data.get(CONF_NOTIFY_SERVICES)
        if found is None and data.get(CONF_NOTIFY):  # alte Einstellung (ein Dienst)
            found = [data[CONF_NOTIFY]]
        out = []
        for item in found or []:
            item = str(item).strip()
            if item:
                out.append(item if "." in item else f"notify.{item}")
        return out

    def _level(self) -> int:
        level = self.entry.data.get(CONF_NOTIFY_LEVEL, "warning")
        return LEVELS.index(level) if level in LEVELS else 1

    async def _send(self, text: str) -> int:
        """An alle gewählten Geräte senden. Liefert die Zahl der Erfolge."""
        sent = 0
        for service in self._services():
            domain, _, name = service.partition(".")
            try:
                await self.hass.services.async_call(
                    domain,
                    name,
                    {"title": "Lastmanager", "message": text},
                    blocking=True,
                )
                sent += 1
            except Exception:
                _LOGGER.exception("Benachrichtigung an %s fehlgeschlagen", service)
        return sent

    async def _notify_user(self, text: str, level: str = "warning", log: bool = True) -> None:
        """Meldung ins Protokoll und, passend zum Detailgrad, aufs Handy."""
        if log and level != "debug":
            self._log("Netz", text, "error" if level == "error" else "info")
        self.hass.bus.async_fire(
            EVENT, {"device": "Netz", "text": text, "test": False, "level": level}
        )
        if LEVELS.index(level) <= self._level():
            await self._send(text)

    async def async_send_test(self) -> int:
        count = await self._send(
            "Testnachricht vom Lastmanager: Diese Meldung kam auf diesem Gerät an."
        )
        if not self._services():
            _LOGGER.warning("Keine Benachrichtigungsgeräte eingestellt")
        return count

    async def _notify_status(self) -> None:
        """Statuswechsel melden (nur im Detailgrad Debug)."""
        old, self._last_status = self._last_status, self.status
        if old is not None and old != self.status:
            await self._notify_user(
                f"Status: {STATUS_NAMES.get(old, old)} → "
                f"{STATUS_NAMES.get(self.status, self.status)}",
                "debug",
                log=False,
            )

    async def async_set_flag(self, name: str, value: bool) -> None:
        async with self._lock:
            # Beim Deaktivieren oder Wechsel in den Testmodus alles freigeben
            releasing = (name == "enabled" and not value) or (
                name == "dry_run" and value
            )
            if releasing:
                await self._apply(self.controller.release(), False)
            self._logged.clear()
            setattr(self, name, value)
            self.controller.use_battery = self.use_battery
            if name == "use_battery" and not value:
                actions = self.controller._guard_battery({})
                await self._apply(actions, self.dry_run)
                await self._finish_battery(force=True)
            await self.store.async_save(self._data())
        self._notify()

    def _device_view(self, now: float) -> list[dict]:
        out = []
        c = self.controller
        for sid, cfg in self.configs.items():
            dev, mem = c.devices[sid], c.memory[sid]
            r = self._reading(cfg)
            if dev.kind == "setpoint":
                if mem.saved_value is not None:
                    state = "limited"
                    detail = (
                        f"Ausfallwert {dev.setpoint_outage:g}, "
                        f"danach wieder {mem.saved_value:g}"
                    )
                else:
                    state, detail = "ok", "normal"
            elif mem.outage:
                state, detail = "outage", "wartet auf Freigabe nach Netzausfall"
            elif mem.shed_off:
                state, detail = "off", "vom Regler abgeschaltet"
            elif mem.pending_on:
                state, detail = "pending", "wird wieder eingeschaltet"
            elif mem.restore_a is not None:
                state, detail = "limited", "gedrosselt"
            elif mem.bat_a is not None:
                state = "battery"
                detail = f"entlädt mit max. {mem.bat_a:g} A"
            elif mem.charge_stopped:
                state, detail = "limited", "Netzladen pausiert"
            else:
                state, detail = "ok", "läuft normal" if r.is_on else "aus"
            if dev.kind in ("battery", "setpoint"):
                power = r.power_w
            else:
                power = r.power_w if r.is_on else 0
            out.append(
                {
                    "id": sid,
                    "name": cfg["name"],
                    "kind": dev.kind,
                    "priority": dev.priority,
                    "state": state,
                    "detail": detail,
                    "power_w": None if power is None else round(power),
                    "amps": r.amps,
                    "soc": r.soc,
                    "value": r.value,
                    "on": bool(r.is_on),
                    "available": r.available,
                }
            )
        return out

    def _upcoming(self, now: float) -> tuple[list[dict], list[str]]:
        """Geplante Abläufe (Zeitpunkt in s) und aktive Pausen."""
        c, cfg = self.controller, self.entry.data
        items: list[dict] = []
        paused: list[str] = []

        def add(t, kind, text, device=None):
            items.append({"t": round(t), "kind": kind, "text": text, "device": device})

        if not self.enabled:
            paused.append("Regelung ist ausgeschaltet – es wird nichts begrenzt.")
        elif self.dry_run:
            paused.append("Testbetrieb – es wird nur protokolliert, nicht geschaltet.")
        if c.outage:
            paused.append("Netzausfall – Peak Shaving pausiert, E-Autos bleiben aus.")
        if self.enabled and not self.use_battery and self.battery():
            paused.append("Batterienutzung ist ausgeschaltet.")

        if self.window.start is not None and not c.outage:
            add(
                self.window.start + 900,
                "window",
                "Neue Viertelstunde – das Budget wird neu berechnet",
            )
        if not c.outage and self._abnormal_since:
            add(
                self._abnormal_since + cfg.get(CONF_OUTAGE_DELAY, 10),
                "outage",
                "Netzausfall-Modus beginnt (Wechselrichter meldet Batteriebetrieb)",
            )
        if c.outage and self._normal_since:
            add(
                self._normal_since + cfg.get(CONF_RESTORE_DELAY, 300),
                "outage",
                "Netz stabil – Netzausfall-Modus endet, Geräte werden freigegeben",
            )
        if c.outage or any(m.outage for m in c.memory.values()):
            waiting = [
                self.configs[sid]["name"]
                for sid, m in c.memory.items()
                if m.outage and sid in self.configs
            ]
            if waiting and not c.outage:
                add(
                    max(c.next_restore, now),
                    "restore",
                    "Nächstes Gerät wird freigegeben: " + ", ".join(waiting),
                )
        if self._missing_since and self.enabled:
            add(
                self._missing_since + FAILSAFE_S,
                "failsafe",
                "Keine Netzmessung – Sicherheitsabschaltung greift",
            )
        if not c.outage and self.enabled:
            for sid, m in c.memory.items():
                if sid not in self.configs:
                    continue
                dev, name = c.devices[sid], self.configs[sid]["name"]
                if m.shed_off and not m.pending_on:
                    add(
                        m.changed_at + dev.min_off_s,
                        "restore",
                        f"{name} darf frühestens wieder an (wenn das Budget reicht)",
                        sid,
                    )
                elif m.restore_a is not None:
                    add(
                        m.changed_at + c.settle_s,
                        "restore",
                        f"{name} wird schrittweise wieder hochgeregelt (wenn Platz ist)",
                        sid,
                    )
                if m.bat_a is not None:
                    add(
                        m.bat_since + dev.min_on_s,
                        "battery",
                        f"{name}: Entladebegrenzung kann frühestens enden",
                        sid,
                    )
        if self._enforced and not self.dry_run:
            add(
                min(self._enforced.values()) + ENFORCE_S,
                "battery",
                "Wechselrichter-Einstellungen werden erneut geprüft",
            )
        items.sort(key=lambda i: i["t"])
        return items, paused

    def dashboard(self) -> dict:
        now = time.time()
        upcoming, paused = self._upcoming(now)
        win = self.window
        return {
            "now": round(now),
            "status": self.status,
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "use_battery": self.use_battery,
            "outage": self.controller.outage,
            "limit_w": round(self.entry.data[CONF_LIMIT] * 1000),
            "target_w": round(self.target_w),
            "allowed_w": None if self.allowed is None else round(self.allowed),
            "forecast_w": None
            if win.start is None or self.allowed is None
            else round(win.projected(win.last_t)),
            "window_start": None if win.start is None else round(win.start),
            "window_end": None if win.start is None else round(win.start + 900),
            "month_peak_w": round(self.month_peak),
            "series": list(self.series),
            "hist": list(self.hist),
            "devices": self._device_view(now),
            "log": list(self.log)[-40:],
            "upcoming": upcoming[:8],
            "paused": paused,
        }

    def limited_devices(self) -> list[str]:
        return [
            self.configs[sid]["name"]
            for sid, m in self.controller.memory.items()
            if sid in self.configs
            and (
                m.shed_off
                or m.restore_a is not None
                or m.bat_a is not None
                or m.charge_stopped
                or m.saved_value is not None
            )
        ]

    def battery(self):
        """(Gerät, Memory) der Batterie oder None."""
        for device in self.controller.devices.values():
            if device.kind == "battery":
                return device, self.controller.memory[device.id]
        return None

    @callback
    def _notify(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL.format(self.entry.entry_id))
