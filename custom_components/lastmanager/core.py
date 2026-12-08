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


@dataclass
class Device:
    id: str
    name: str
    kind: str  # "switch" | "range" | "appliance"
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

    @property
    def wpa(self) -> float:
        return VOLT * self.phases


@dataclass
class Reading:
    available: bool = True
    is_on: bool = True
    amps: float | None = None
    power_w: float | None = None


@dataclass
class Memory:
    """Was der Regler selbst verändert hat. Nur das macht er rückgängig."""

    shed_off: bool = False
    pending_on: bool = False
    restore_a: float | None = None
    changed_at: float = 0
    idle_since: float | None = None


@dataclass
class Action:
    device_id: str
    cmd: str  # "off" | "on" | "amps"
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
        rest = max(self.remaining(t), 60)
        value = (target_w * WINDOW - self.energy) / rest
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

    def _observe(self, now: float, readings: dict[str, Reading]) -> None:
        for did, m in self.memory.items():
            r = readings.get(did)
            if r is None or not r.available:
                continue
            settled = now - m.changed_at >= self.settle_s
            if m.shed_off and r.is_on and (settled or m.pending_on):
                # unser Einschalten ist angekommen, oder manuell eingeschaltet
                m.shed_off = m.pending_on = False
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
        deficit = grid_w - allowed_w
        if deficit > 0:
            self.calm_since = None
        elif self.calm_since is None:
            self.calm_since = now

        actions = self._lock_appliances(now, grid_w, target_w, readings)
        if now - self.last_action < self.settle_s:
            return actions

        if deficit > 0:
            actions += self._shed(now, deficit, readings)
        elif now - self.calm_since >= self.restore_delay_s:
            headroom = min(allowed_w, target_w) - grid_w - self.hysteresis_w
            actions += self._restore(now, grid_w, headroom, target_w, readings)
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
        self.calm_since = None
        return actions

    def _shed(
        self, now: float, deficit: float, readings: dict[str, Reading]
    ) -> list[Action]:
        amps: dict[str, float] = {}
        left: dict[str, float] = {}
        todo: dict[str, Action] = {}
        reason = f"{deficit / 1000:.1f} kW über dem Budget"
        for _, _, what, d in self.steps():
            if deficit <= 0:
                break
            r = readings.get(d.id)
            m = self.memory[d.id]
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
        if todo:
            self.last_action = now
        return list(todo.values())

    def _sheddable_below(self, priority: int, readings: dict[str, Reading]) -> float:
        """Leistung, die weniger wichtige Verbraucher noch freimachen können."""
        free: dict[str, float] = {}
        for order, _, what, d in self.steps():
            r = readings.get(d.id)
            if order >= priority or r is None or self.memory[d.id].shed_off:
                continue
            draw = self.draw(d, r)
            if draw < MIN_DRAW_W:
                continue
            gain = draw if what == "off" else max(draw - d.min_a * d.wpa, 0)
            free[d.id] = max(free.get(d.id, 0), gain)
        return sum(free.values())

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
        for _, _, what, d in sorted(queue, key=lambda s: (s[0], s[1]), reverse=True):
            r = readings.get(d.id)
            m = self.memory[d.id]
            if r is None or not r.available:
                continue
            action = None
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
                if not m.shed_off or r.is_on:
                    continue
                need = d.min_a * d.wpa if d.kind == "range" else d.nominal_w
                if need > headroom or now - m.changed_at < d.min_off_s:
                    return []  # Wichtigeres wartet: nichts Unwichtigeres vorziehen
                action = Action(d.id, "on", None, "wieder genug Leistung")
            else:  # throttle zurücknehmen
                if m.restore_a is None or m.shed_off or not r.is_on:
                    continue
                if r.amps is None or r.amps >= min(m.restore_a, d.max_a):
                    m.restore_a = None
                    continue
                more = math.floor(headroom / d.wpa / d.step_a) * d.step_a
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

    def release(self) -> list[Action]:
        """Alles zurücknehmen (Regler aus)."""
        actions = []
        for did, m in self.memory.items():
            if m.restore_a is not None:
                actions.append(Action(did, "amps", m.restore_a, "Freigabe"))
            if m.shed_off:
                actions.append(Action(did, "on", None, "Freigabe"))
            self.memory[did] = Memory()
        return actions
