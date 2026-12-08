"""Verbindet die Regellogik mit Home Assistant."""

from __future__ import annotations

import asyncio
import logging
import time
from copy import deepcopy
from dataclasses import asdict, fields
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_GRID,
    CONF_INVERT,
    CONF_LIMIT,
    CONF_MARGIN,
    DOMAIN,
    EVENT,
    FAILSAFE_S,
    INTERVAL_S,
    SIGNAL,
    STALE_S,
)
from .core import Action, Controller, Device, Memory, Reading, Window

_LOGGER = logging.getLogger(__name__)
BAD = ("unknown", "unavailable", "", None)


def store_for(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")


async def async_execute(hass: HomeAssistant, cfg: dict, action: Action) -> None:
    """Eine Aktion auf die Entitäten eines Geräts anwenden."""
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
        option = cfg["on_option"] if action.cmd == "on" else cfg["off_option"]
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
        self.month = ""
        self.month_peak = 0.0
        self.status = "start"
        self.allowed: float | None = None
        self.last_action = ""
        self._lock = asyncio.Lock()
        self._missing_since: float | None = None
        self._logged: dict[str, tuple] = {}
        self._unsub = None

    @property
    def target_w(self) -> float:
        d = self.entry.data
        return (d[CONF_LIMIT] - d[CONF_MARGIN]) * 1000

    async def async_start(self) -> None:
        saved = await self.store.async_load() or {}
        self.enabled = saved.get("enabled", True)
        self.dry_run = saved.get("dry_run", True)
        self.month = saved.get("month", "")
        self.month_peak = saved.get("month_peak", 0.0)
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
            values["can_off"] = bool(cfg.get("switch_entity"))
            devices.append(Device(id=sid, kind=sub.subentry_type, **values))

        memory = {}
        for sid, item in saved.get("devices", {}).items():
            mem = Memory(**item["memory"])
            mem.idle_since = None
            if sid in self.configs:
                memory[sid] = mem
                continue
            # Gerät wurde gelöscht, während es abgeschaltet/gedrosselt war
            cfg = item["config"]
            if mem.restore_a is not None:
                await self._safe_execute(cfg, Action(sid, "amps", mem.restore_a))
            if mem.shed_off:
                await self._safe_execute(cfg, Action(sid, "on"))
        self.controller = Controller(devices, memory)

        self._unsub = async_track_time_interval(
            self.hass, self.async_tick, timedelta(seconds=INTERVAL_S)
        )

    async def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
        async with self._lock:
            await self.store.async_save(self._data())

    def _data(self) -> dict:
        return {
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "month": self.month,
            "month_peak": self.month_peak,
            "window": dict(self.window.__dict__),
            "devices": {
                sid: {"memory": asdict(m), "config": self.configs[sid]}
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

    def _reading(self, cfg: dict) -> Reading:
        reading = Reading(power_w=self._power(cfg.get("power_sensor")))
        if entity := cfg.get("switch_entity"):
            state = self.hass.states.get(entity)
            if state is None or state.state in BAD:
                reading.available = False
            elif entity.split(".")[0] == "select":
                reading.is_on = state.state != cfg["off_option"]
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

    async def _safe_execute(self, cfg: dict, action: Action) -> None:
        try:
            await async_execute(self.hass, cfg, action)
        except Exception:  # ein defektes Gerät darf die Regelung nicht stoppen
            _LOGGER.exception("Schalten von %s fehlgeschlagen", cfg.get("name"))

    async def _apply(self, actions: list[Action], dry: bool) -> None:
        for action in actions:
            cfg = self.configs[action.device_id]
            key = (action.cmd, action.value)
            if dry and self._logged.get(action.device_id) == key:
                continue
            self._logged[action.device_id] = key
            text = f"{cfg['name']}: {action.cmd}"
            if action.value is not None:
                text += f" {action.value:g} A"
            text += f" ({action.reason})"
            if dry:
                text = "[Test] " + text
            self.last_action = text
            _LOGGER.info(text)
            self.hass.bus.async_fire(
                EVENT, {"device": cfg["name"], "text": text, "test": dry}
            )
            if not dry:
                await self._safe_execute(cfg, action)

    async def async_tick(self, _now=None) -> None:
        if self._lock.locked():
            return
        async with self._lock:
            await self._tick(time.time())
        self._notify()

    async def _tick(self, now: float) -> None:
        readings = {sid: self._reading(cfg) for sid, cfg in self.configs.items()}
        grid = self._grid()

        # Im Testmodus auf einer Kopie rechnen: nichts gilt als geschaltet
        controller = deepcopy(self.controller) if self.dry_run else self.controller

        if grid is None:
            self.status = "keine_messung"
            self.allowed = None
            if self._missing_since is None:
                self._missing_since = now
            if self.enabled and now - self._missing_since >= FAILSAFE_S:
                await self._apply(controller.failsafe(now, readings), self.dry_run)
            return
        self._missing_since = None

        month = dt_util.now().strftime("%Y-%m")
        finished = self.window.add(now, grid)
        if month != self.month:
            self.month, self.month_peak, finished = month, 0.0, None
        if finished is not None:
            self.month_peak = max(self.month_peak, finished)
        self.allowed = self.window.allowed(now, self.target_w)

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
            limited = any(
                m.shed_off or m.restore_a is not None
                for m in self.controller.memory.values()
            )
            if grid > self.allowed:
                self.status = "ueberlast"
            elif limited:
                self.status = "begrenzt"
            else:
                self.status = "ok"
        self.store.async_delay_save(self._data, 10)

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
            await self.store.async_save(self._data())
        self._notify()

    def limited_devices(self) -> list[str]:
        return [
            self.configs[sid]["name"]
            for sid, m in self.controller.memory.items()
            if sid in self.configs and (m.shed_off or m.restore_a is not None)
        ]

    @callback
    def _notify(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL.format(self.entry.entry_id))
