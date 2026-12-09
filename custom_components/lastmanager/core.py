"""Regellogik ohne Home-Assistant-Abhängigkeiten (dadurch testbar).

Priorität: kleine Zahl = wird zuerst reduziert/abgeworfen/gesperrt,
große Zahl = wichtig. Wiederhergestellt wird in umgekehrter Reihenfolge.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

WINDOW = 900  # Viertelstunde in Sekunden
VOLT = 230
MIN_DRAW_W = 100  # darunter bringt Abschalten nichts
SOC_RESUME = 3  # % über Mindest-SoC, bevor wieder entladen wird


@dataclass
class Device:
    id: str
    name: str
    kind: str  # "switch" | "range" | "appliance" | "battery" | "setpoint"
    priority: int
    nominal_w: float = 0
    priority_off: int | None = None  # nur "range"
    can_off: bool = True
    min_a: float = 6
    max_a: float = 16
    step_a: float = 1
    phases: int = 3
    min_off_s: float = 300
    idle_w: float = 5
    idle_s: float = 600
    # nur "battery"
    priority_charge: int = 5
    min_soc: float = 30
    capacity_kwh: float = 0
    max_power_w: float = 0
    volt: float = 51.2
    min_on_s: float = 300
    outage_off: bool = True  # bei Netzausfall abschalten
    # nur "setpoint" (Heizung/Klima): Sollwert während des Netzausfalls
    setpoint_outage: float | None = None

    @property
    def cap_a(self) -> float:
        """Höchster Entladestrom: Zellen/BMS und Leistungsgrenze."""
        amps = min(self.max_a, self.max_power_w / self.volt)
        return math.floor(amps / self.step_a) * self.step_a

    @property
    def wpa(self) -> float:
        return VOLT * self.phases


@dataclass
class Reading:
    available: bool = True
    is_on: bool = True
    amps: float | None = None
    power_w: float | None = None  # Batterie: positiv = Entladen
    soc: float | None = None
    charger_on: bool = False
    value: float | None = None  # Sollwert (Heizung/Klima)


@dataclass
class Memory:
    """Was der Regler selbst verändert hat. Nur das macht er rückgängig."""

    shed_off: bool = False
    pending_on: bool = False
    restore_a: float | None = None
    changed_at: float = 0
    idle_since: float | None = None
    # Batterie
    bat_a: float | None = None  # None = Regler entlädt nicht
    bat_since: float = 0
    charge_stopped: bool = False
    charge_w: float = 0
    soc_low: bool = False
    outage: bool = False  # wegen Netzausfall abgeschaltet, wartet auf Freigabe
    saved_value: float | None = None  # Sollwert vor dem Netzausfall


@dataclass
class Action:
    device_id: str
    cmd: str  # off | on | amps | bat | bat_stop | charge_off | charge_on
    value: float | None = None
    reason: str = ""


class Window:
    """Energie der laufenden Viertelstunde (Ws), an der Uhr ausgerichtet."""

    def __init__(self) -> None:
        self.start: float | None = None
        self.energy = 0.0
        self.last_t = 0.0
        self.last_p = 0.0
        self.complete = False

    def add(self, t: float, p: float) -> float | None:
        """Messwert einrechnen. Liefert den Mittelwert (W) eines beendeten,
        vollständig erfassten Fensters, sonst None."""
        start = t - t % WINDOW
        finished = None
        if self.start is None or start - self.start > WINDOW or t < self.last_t:
            # Erststart oder lange Lücke: bisherigen Anteil schätzen
            self.start, self.complete = start, t - start <= 10
            self.energy = max(p, 0) * (t - start)
        elif start != self.start:
            self.energy += max(self.last_p, 0) * (start - self.last_t)
            if self.complete:
                finished = self.energy / WINDOW
            self.start, self.complete = start, True
            self.energy = max(self.last_p, 0) * (t - start)
        else:
            self.energy += max(self.last_p, 0) * (t - self.last_t)
        self.last_t, self.last_p = t, p
        return finished

    def remaining(self, t: float) -> float:
        return self.start + WINDOW - t

    def allowed(self, t: float, target_w: float, burst: float = 1.3) -> float:
        """Leistung, die für den Rest des Fensters noch zulässig ist."""
        # Abweichung vom gleichmäßigen Verbrauch auf die Restzeit verteilen
        # (mindestens 60 s, damit der Wert am Fensterende nicht springt)
        rest = self.remaining(t)
        saved = target_w * (WINDOW - rest) - self.energy
        value = target_w + saved / max(rest, 60)
        # nach unten begrenzt, damit ein bereits "verlorenes" Fenster nicht
        # alles hart abschaltet
        return max(target_w * 0.5, min(value, target_w * burst))

    def projected(self, t: float) -> float:
        return (self.energy + max(self.last_p, 0) * self.remaining(t)) / WINDOW


class Controller:
    def __init__(
        self,
        devices: list[Device],
        memory: dict[str, Memory] | None = None,
        settle_s: float = 30,
        restore_delay_s: float = 60,
        hysteresis_w: float = 300,
    ) -> None:
        self.devices = {d.id: d for d in devices}
        self.memory = memory if memory is not None else {}
        for d in devices:
            self.memory.setdefault(d.id, Memory())
        self.settle_s = settle_s
        self.restore_delay_s = restore_delay_s
        self.hysteresis_w = hysteresis_w
        self.last_action = 0.0
        self.calm_since: float | None = None
        self.use_battery = False
        self.outage = False
        self.next_restore = 0.0
        self.stagger_s = 300.0

    def steps(self) -> list[tuple[int, int, str, Device]]:
        """Abwurf-Reihenfolge."""
        out = []
        for d in self.devices.values():
            if d.kind == "switch":
                out.append((d.priority, 1, "off", d))
            elif d.kind == "range":
                out.append((d.priority, 0, "throttle", d))
                if d.can_off:
                    off = d.priority if d.priority_off is None else d.priority_off
                    out.append((max(off, d.priority), 1, "off", d))
            elif d.kind == "battery":
                out.append((d.priority_charge, 0, "charge", d))
                out.append((d.priority, 1, "discharge", d))
        return sorted(out, key=lambda s: (s[0], s[1], s[3].name))

    @staticmethod
    def draw(d: Device, r: Reading) -> float:
        if not r.available or not r.is_on:
            return 0
        if r.power_w is not None:
            return r.power_w
        if d.kind == "range" and r.amps is not None:
            return r.amps * d.wpa
        return d.nominal_w

    def _usable(self, d: Device, r: Reading | None) -> bool:
        return (
            self.use_battery
            and r is not None
            and r.available
            and r.soc is not None
            and not self.memory[d.id].soc_low
        )

    def _spare(self, priority: int, readings: dict[str, Reading]) -> float:
        """Noch freie Batterieleistung, die vor `priority` eingesetzt wird."""
        total = 0.0
        for d in self.devices.values():
            r = readings.get(d.id)
            if d.kind != "battery" or d.priority >= priority or not self._usable(d, r):
                continue
            a = self.memory[d.id].bat_a
            if a is None:
                total += max(d.cap_a * d.volt - max(r.power_w or 0, 0), 0)
            else:
                total += max(d.cap_a - a, 0) * d.volt
        return total

    def _stop_discharge(self, did: str, reason: str) -> Action:
        self.memory[did].bat_a = None
        return Action(did, "bat_stop", None, reason)

    def _guard_battery(self, readings: dict[str, Reading]) -> list[Action]:
        """Sofort wirksam, ohne Wartezeiten."""
        actions = []
        for d in self.devices.values():
            if d.kind != "battery":
                continue
            m, r = self.memory[d.id], readings.get(d.id)
            if r is not None and r.soc is not None:
                if r.soc <= d.min_soc:
                    m.soc_low = True
                elif r.soc >= d.min_soc + SOC_RESUME:
                    m.soc_low = False
            if self._usable(d, r):
                continue
            if m.bat_a is not None:
                why = "Mindest-SoC erreicht" if m.soc_low else "Batterie nicht nutzbar"
                actions.append(self._stop_discharge(d.id, why))
            if m.charge_stopped and not self.use_battery:
                m.charge_stopped = False
                actions.append(Action(d.id, "charge_on", None, "Batterie abgewählt"))
        return actions

    def _trim_battery(
        self, now: float, headroom: float, readings: dict[str, Reading]
    ) -> list[Action]:
        """Entladung zurücknehmen, sobald das Netz wieder reicht."""
        for d in self.devices.values():
            m = self.memory[d.id]
            if d.kind != "battery" or m.bat_a is None:
                continue
            less = math.floor(headroom / d.volt / d.step_a) * d.step_a
            if less < d.step_a:
                continue
            new = m.bat_a - less
            if new < d.step_a:
                if now - m.bat_since >= d.min_on_s:
                    self.last_action = now
                    return [self._stop_discharge(d.id, "Netz reicht wieder")]
                new = d.step_a  # nicht ständig die Betriebsart wechseln
            if new < m.bat_a:
                m.bat_a = new
                self.last_action = now
                return [Action(d.id, "bat", new, "weniger Batterie nötig")]
        return []

    def _observe(self, now: float, readings: dict[str, Reading]) -> None:
        for did, m in self.memory.items():
            r = readings.get(did)
            if r is None or not r.available:
                continue
            settled = now - m.changed_at >= self.settle_s
            if m.shed_off and r.is_on and (settled or m.pending_on):
                # unser Einschalten ist angekommen, oder manuell eingeschaltet
                m.shed_off = m.pending_on = m.outage = False
                m.idle_since = None
            if (
                m.restore_a is not None
                and r.amps is not None
                and r.amps >= m.restore_a
                and not m.shed_off
                and settled
            ):
                m.restore_a = None

    def update(
        self,
        now: float,
        grid_w: float,
        allowed_w: float,
        target_w: float,
        readings: dict[str, Reading],
    ) -> list[Action]:
        self._observe(now, readings)
        if self.outage:
            # Peak Shaving pausiert; nicht erreichbare Sollwerte weiter versuchen
            return self._outage_setpoints(now, readings)
        if pend := self._outage_restore(now, readings):
            return self._guard_battery(readings) + pend
        deficit = grid_w - allowed_w
        if deficit > 0:
            self.calm_since = None
        elif self.calm_since is None:
            self.calm_since = now

        actions = self._guard_battery(readings)
        actions += self._lock_appliances(now, grid_w, target_w, readings)
        if now - self.last_action < self.settle_s:
            return actions

        if deficit > 0:
            actions += self._shed(now, deficit, readings)
        elif now - self.calm_since >= self.restore_delay_s:
            headroom = min(allowed_w, target_w) - grid_w - self.hysteresis_w
            restored = self._restore(now, grid_w, headroom, target_w, readings)
            actions += restored or self._trim_battery(now, headroom, readings)
        return actions

    def failsafe(self, now: float, readings: dict[str, Reading]) -> list[Action]:
        """Netzmessung fehlt: regelbare Verbraucher auf Minimum."""
        actions = []
        for d in self.devices.values():
            r = readings.get(d.id)
            if d.kind != "range" or r is None or not r.available or not r.is_on:
                continue
            m = self.memory[d.id]
            if r.amps is not None and r.amps > d.min_a:
                if now - m.changed_at < self.settle_s:
                    continue
                if m.restore_a is None:
                    m.restore_a = r.amps
                m.changed_at = now
                actions.append(Action(d.id, "amps", d.min_a, "Netzmessung fehlt"))
        for d in self.devices.values():
            if d.kind == "battery" and self.memory[d.id].bat_a is not None:
                actions.append(self._stop_discharge(d.id, "Netzmessung fehlt"))
        self.calm_since = None
        return actions

    def _shed(
        self, now: float, deficit: float, readings: dict[str, Reading]
    ) -> list[Action]:
        amps: dict[str, float] = {}
        left: dict[str, float] = {}
        todo: dict[str, Action] = {}
        extra: list[Action] = []  # Batterie
        reason = f"{deficit / 1000:.1f} kW über dem Budget"
        for _, _, what, d in self.steps():
            if deficit <= 0:
                break
            r = readings.get(d.id)
            m = self.memory[d.id]
            if d.kind == "battery":
                if not self._usable(d, r) and not (what == "charge" and self.use_battery
                                                   and r is not None and r.available):
                    continue
                charging = max(-(r.power_w or 0), 0)
                stop = r.charger_on and not m.charge_stopped
                if what == "charge":
                    if stop and charging >= MIN_DRAW_W:
                        m.charge_stopped, m.charge_w = True, charging
                        m.changed_at = now
                        extra.append(Action(d.id, "charge_off", None, reason))
                        deficit -= charging
                    continue
                if stop:  # nie gleichzeitig vom Netz laden und entladen
                    m.charge_stopped, m.charge_w = True, charging
                    extra.append(Action(d.id, "charge_off", None, reason))
                    deficit -= charging
                if m.bat_a is None:
                    # läuft die Batterie schon, nicht darunter begrenzen
                    base = math.ceil(max(r.power_w or 0, 0) / d.volt / d.step_a) * d.step_a
                else:
                    base = m.bat_a
                more = math.ceil(max(deficit, 0) / d.volt / d.step_a) * d.step_a
                new = min(d.cap_a, base + more)
                if more <= 0 or new <= base:
                    continue
                if m.bat_a is None:
                    m.bat_since = now
                m.bat_a = new
                extra.append(Action(d.id, "bat", new, reason))
                deficit -= (new - base) * d.volt
                continue
            if r is None or not r.available or not r.is_on or m.shed_off:
                continue
            draw = left.get(d.id, self.draw(d, r))
            if draw < MIN_DRAW_W:
                continue
            if what == "throttle":
                cur = r.amps
                if cur is None or cur <= d.min_a:
                    continue
                wanted = (draw - deficit) / d.wpa
                new = math.floor(wanted / d.step_a) * d.step_a
                new = max(d.min_a, min(new, cur - d.step_a))
                saved = max(draw - new * d.wpa, 0)
                if m.restore_a is None:
                    m.restore_a = cur
                amps[d.id] = new
                left[d.id] = draw - saved
                todo[d.id] = Action(d.id, "amps", new, reason)
            else:
                saved = draw
                m.shed_off, m.pending_on = True, False
                todo.pop(d.id, None)  # Reihenfolge der Ausführung = Priorität
                todo[d.id] = Action(d.id, "off", None, reason)
            deficit -= saved
            m.changed_at = now
        if todo or extra:
            self.last_action = now
        return extra + list(todo.values())

    def _sheddable_below(self, priority: int, readings: dict[str, Reading]) -> float:
        """Leistung, die weniger wichtige Verbraucher noch freimachen können."""
        free: dict[str, float] = {}
        for order, _, what, d in self.steps():
            r = readings.get(d.id)
            if (
                d.kind == "battery"
                or order >= priority
                or r is None
                or self.memory[d.id].shed_off
            ):
                continue
            draw = self.draw(d, r)
            if draw < MIN_DRAW_W:
                continue
            gain = draw if what == "off" else max(draw - d.min_a * d.wpa, 0)
            free[d.id] = max(free.get(d.id, 0), gain)
        return sum(free.values()) + self._spare(priority, readings)

    def _lock_appliances(
        self,
        now: float,
        grid_w: float,
        target_w: float,
        readings: dict[str, Reading],
    ) -> list[Action]:
        actions = []
        for d in self.devices.values():
            if d.kind != "appliance":
                continue
            r = readings.get(d.id)
            m = self.memory[d.id]
            # Ohne gültige Leistungsmessung wird NIE abgeschaltet.
            if (
                r is None
                or not r.available
                or not r.is_on
                or r.power_w is None
                or r.power_w > d.idle_w
            ):
                m.idle_since = None
                continue
            if m.idle_since is None:
                m.idle_since = now
            if m.shed_off or now - m.idle_since < d.idle_s:
                continue
            expected = grid_w - self._sheddable_below(d.priority, readings) + d.nominal_w
            if expected > target_w:
                m.shed_off, m.pending_on = True, False
                m.changed_at = now
                actions.append(Action(d.id, "off", None, "Start gesperrt"))
        return actions

    def _restore(
        self,
        now: float,
        grid_w: float,
        headroom: float,
        target_w: float,
        readings: dict[str, Reading],
    ) -> list[Action]:
        """Pro Durchlauf höchstens eine Aktion, wichtigste zuerst."""
        queue = [(o, s, w, d) for o, s, w, d in self.steps()]
        queue += [
            (d.priority, 2, "unlock", d)
            for d in self.devices.values()
            if d.kind == "appliance"
        ]
        for order, _, what, d in sorted(queue, key=lambda s: (s[0], s[1]), reverse=True):
            r = readings.get(d.id)
            m = self.memory[d.id]
            if r is None or not r.available or what == "discharge":
                continue
            action = None
            # wichtiger als die Batterie: deren freie Leistung zählt mit
            room = headroom + self._spare(order, readings)
            if what == "charge":
                if not m.charge_stopped or m.bat_a is not None:
                    continue
                if m.charge_w > headroom or now - m.changed_at < 60:
                    continue
                m.charge_stopped = False
                self.last_action = now
                return [Action(d.id, "charge_on", None, "wieder genug Leistung")]
            if what == "unlock":
                if not m.shed_off or r.is_on:
                    continue
                expected = (
                    grid_w
                    - self._sheddable_below(d.priority, readings)
                    + d.nominal_w
                )
                # Sperren blockieren andere Freigaben nicht
                if (
                    expected > target_w - self.hysteresis_w
                    or now - m.changed_at < 60
                ):
                    continue
                action = Action(d.id, "on", None, "Start wieder freigegeben")
            elif what == "off":
                if not m.shed_off or r.is_on or m.outage:
                    continue
                need = d.min_a * d.wpa if d.kind == "range" else d.nominal_w
                if need > room or now - m.changed_at < d.min_off_s:
                    return []  # Wichtigeres wartet: nichts Unwichtigeres vorziehen
                action = Action(d.id, "on", None, "wieder genug Leistung")
            else:  # throttle zurücknehmen
                if m.restore_a is None or m.shed_off or not r.is_on:
                    continue
                if r.amps is None or r.amps >= min(m.restore_a, d.max_a):
                    m.restore_a = None
                    continue
                more = math.floor(room / d.wpa / d.step_a) * d.step_a
                if more < d.step_a:
                    return []
                new = min(m.restore_a, d.max_a, r.amps + more)
                action = Action(d.id, "amps", new, "wieder genug Leistung")
            if action.cmd == "on":
                m.pending_on = True
            m.changed_at = now
            self.last_action = now
            if (
                action.cmd == "on"
                and d.kind == "range"
                and r.amps is not None
                and r.amps > d.min_a
            ):
                # immer mit Minimalstrom starten, dann schrittweise hoch
                m.restore_a = max(m.restore_a or 0, r.amps)
                return [Action(d.id, "amps", d.min_a, action.reason), action]
            return [action]
        return []

    def set_outage(
        self, on: bool, now: float, readings: dict[str, Reading]
    ) -> list[Action]:
        """Netzausfall beginnt/endet. Der Aufrufer wartet die Entprellzeiten ab."""
        if on == self.outage:
            return []
        self._observe(now, readings)  # veraltete Merker zuerst bereinigen
        self.outage = on
        self.calm_since = None
        self.last_action = now
        if not on:
            self.next_restore = now  # erstes Gerät sofort, die weiteren gestaffelt
            return []
        actions: list[Action] = []
        for d in self.devices.values():
            m, r = self.memory[d.id], readings.get(d.id)
            if d.kind == "battery":
                if m.bat_a is not None:
                    actions.append(self._stop_discharge(d.id, "Netzausfall"))
                if m.charge_stopped:
                    m.charge_stopped = False
                    actions.append(Action(d.id, "charge_on", None, "Netzausfall"))
            elif d.kind == "appliance":
                if m.shed_off:  # Sperren aufheben, die Batterie versorgt das Haus
                    m.shed_off = m.pending_on = False
                    m.idle_since = None
                    m.changed_at = now
                    actions.append(Action(d.id, "on", None, "Netzausfall"))
            elif d.kind == "setpoint":
                actions += self._outage_setpoints(now, readings, d.id)
            elif d.outage_off:
                if r is None or not r.available or not r.is_on:
                    if m.shed_off:
                        m.outage = True  # schon aus: Freigabe künftig gestaffelt
                    continue
                m.shed_off = False  # gemessen: läuft doch, also neu abschalten
                if d.kind == "range":
                    if m.restore_a is None and r.amps is not None:
                        m.restore_a = r.amps
                    if not d.can_off:
                        if r.amps is not None and r.amps > d.min_a:
                            m.changed_at = now
                            actions.append(
                                Action(d.id, "amps", d.min_a, "Netzausfall")
                            )
                        continue
                m.shed_off, m.pending_on, m.outage = True, False, True
                m.changed_at = now
                actions.append(Action(d.id, "off", None, "Netzausfall"))
        return actions

    def _outage_setpoints(
        self, now: float, readings: dict[str, Reading], only: str | None = None
    ) -> list[Action]:
        """Heizung/Klima: Ausfallwert setzen, den bisherigen Wert merken."""
        actions = []
        for d in self.devices.values():
            if d.kind != "setpoint" or d.setpoint_outage is None:
                continue
            if only is not None and d.id != only:
                continue
            m, r = self.memory[d.id], readings.get(d.id)
            if m.saved_value is not None:
                m.outage = True  # Wert ist schon gemerkt, wartet auf die Rückkehr
                continue
            if r is None or not r.available or r.value is None:
                continue  # nicht erreichbar: beim nächsten Durchlauf erneut
            if r.value == d.setpoint_outage:
                continue  # schon richtig eingestellt, nichts zurückzusetzen
            m.saved_value, m.outage, m.changed_at = r.value, True, now
            actions.append(Action(d.id, "setpoint", d.setpoint_outage, "Netzausfall"))
        return actions

    def _outage_restore(
        self, now: float, readings: dict[str, Reading]
    ) -> list[Action]:
        """Nach dem Netzausfall: ein Gerät pro Staffelzeit, Wichtigstes zuerst."""
        if now < self.next_restore:
            return []
        pending = [d for d in self.devices.values() if self.memory[d.id].outage]
        pending.sort(
            key=lambda d: -max(d.priority, d.priority_off or 0)
        )
        for d in pending:
            r, m = readings.get(d.id), self.memory[d.id]
            if r is None or not r.available:
                continue
            m.outage = False
            if d.kind == "setpoint":
                value, m.saved_value = m.saved_value, None
                if value is None:
                    continue
                self.last_action = now
                self.next_restore = now + self.stagger_s
                return [Action(d.id, "setpoint", value, "Netz wieder da")]
            if r.is_on:  # inzwischen von Hand eingeschaltet
                m.shed_off = False
                continue
            m.pending_on, m.changed_at = True, now
            self.last_action = now
            self.next_restore = now + self.stagger_s
            actions = []
            if d.kind == "range" and (m.restore_a or 0) > d.min_a:
                actions.append(Action(d.id, "amps", d.min_a, "Netz wieder da"))
            actions.append(Action(d.id, "on", None, "Netz wieder da"))
            return actions
        return []

    def release(self) -> list[Action]:
        """Alles zurücknehmen (Regler aus)."""
        self.outage = False
        actions = []
        for did, m in self.memory.items():
            if m.bat_a is not None:
                actions.append(Action(did, "bat_stop", None, "Freigabe"))
            if m.charge_stopped:
                actions.append(Action(did, "charge_on", None, "Freigabe"))
            if m.restore_a is not None:
                actions.append(Action(did, "amps", m.restore_a, "Freigabe"))
            if m.shed_off:
                actions.append(Action(did, "on", None, "Freigabe"))
            if m.saved_value is not None:
                actions.append(Action(did, "setpoint", m.saved_value, "Freigabe"))
            self.memory[did] = Memory()
        return actions
