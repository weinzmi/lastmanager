"""Sichere Ansteuerung der Wechselrichter-Einstellungen (ohne Home Assistant)."""
import asyncio

import pytest

from custom_components.lastmanager import battery as b


class _S:
    def __init__(self, state, attrs=None):
        self.state, self.attributes = state, attrs or {}


class FakeHass:
    """Simuliert einen Wechselrichter mit Abhängigkeiten und Verzögerung."""

    def __init__(self, states, delay=0.0, couple=None, ignore=()):
        self._s = {k: _S(v) for k, v in states.items()}
        self._s["number.cur"].attributes = {"min": 0, "max": 120}
        self.delay, self.couple, self.ignore = delay, couple or {}, set(ignore)
        self.writes = []
        self.states = self
        self.services = self

    def get(self, entity):
        return self._s.get(entity)

    def _apply(self, entity, value):
        self._s[entity].state = value
        for target, reset in self.couple.get((entity, value), []):
            self._s[target].state = reset

    async def async_call(self, domain, service, data, blocking=False):
        entity = data["entity_id"]
        value = {
            "set_value": lambda: str(data.get("value")),
            "select_option": lambda: data.get("option"),
            "turn_on": lambda: "on",
            "turn_off": lambda: "off",
        }[service]()
        self.writes.append(entity)
        if entity in self.ignore:
            return
        if self.delay:
            asyncio.get_running_loop().call_later(
                self.delay, self._apply, entity, value
            )
        else:
            self._apply(entity, value)


CFG = {
    "current_entity": "number.cur",
    "output_priority_entity": "select.out",
    "output_priority_value": "discharge",
    "discharge_pv_entity": "switch.pv",
    "discharge_pv_value": "on",
    "discharge_nopv_entity": "switch.nopv",
    "discharge_nopv_value": "on",
}
START = {
    "number.cur": "100",
    "select.out": "no discharge",
    "switch.pv": "off",
    "switch.nopv": "off",
}
# wie beim echten Gerät: neue Ausgangs-Priorität setzt die Freigaben zurück
COUPLE = {
    ("select.out", "discharge"): [("switch.pv", "off"), ("switch.nopv", "off")],
    ("select.out", "no discharge"): [("switch.pv", "off"), ("switch.nopv", "off")],
}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(b, "POLL_S", 0.01)
    monkeypatch.setattr(b, "CONFIRM_TIMEOUT", 1.0)


def run(coro):
    return asyncio.run(coro)


def test_priority_before_flags_survives_reset():
    hass = FakeHass(START, couple=COUPLE)
    snap = {}
    run(b.async_discharge(hass, CFG, snap, 60))
    assert hass.writes[0] == "number.cur"  # erst Strom begrenzen
    assert hass.writes.index("select.out") < hass.writes.index("switch.pv")
    assert hass.get("select.out").state == "discharge"
    assert hass.get("switch.pv").state == "on" and hass.get("switch.nopv").state == "on"
    assert float(hass.get("number.cur").state) == 60


def test_restore_gets_original_state_despite_coupling():
    hass = FakeHass({**START, "switch.pv": "on"}, couple=COUPLE)
    snap = {}
    run(b.async_discharge(hass, CFG, snap, 60))
    run(b.async_stop_discharge(hass, snap))
    assert hass.get("select.out").state == "no discharge"
    assert hass.get("switch.pv").state == "on"  # war vorher an
    assert hass.get("switch.nopv").state == "off"
    assert float(hass.get("number.cur").state) == 100
    assert "settings" not in snap
    assert hass.writes[-1] == "number.cur"  # Strombegrenzung zuletzt


def test_reapplying_writes_nothing_when_all_is_fine():
    hass = FakeHass(START, couple=COUPLE)
    snap = {}
    run(b.async_discharge(hass, CFG, snap, 60))
    count = len(hass.writes)
    run(b.async_discharge(hass, CFG, snap, 60))
    assert len(hass.writes) == count


def test_waits_for_slow_inverter():
    hass = FakeHass(START, delay=0.2, couple=COUPLE)
    run(b.async_discharge(hass, CFG, {}, 60))
    assert hass.get("switch.nopv").state == "on"


def test_other_setting_resets_earlier_one_is_repaired():
    cfg = {**CFG, "solar_priority_entity": "select.sol", "solar_priority_value": "load"}
    states = {**START, "select.sol": "grid"}
    couple = {**COUPLE, ("switch.nopv", "on"): [("select.sol", "grid")]}
    hass = FakeHass(states, couple=couple)
    run(b.async_discharge(hass, cfg, {}, 60))
    assert hass.get("select.sol").state == "load"
    assert hass.get("switch.nopv").state == "on"


def test_not_accepted_value_raises():
    hass = FakeHass(START, ignore={"switch.pv"})
    with pytest.raises(b.BatteryError, match="nicht übernommen"):
        run(b.async_discharge(hass, CFG, {}, 60))


def test_never_converging_settings_raise():
    couple = {
        ("switch.pv", "on"): [("switch.nopv", "off")],
        ("switch.nopv", "on"): [("switch.pv", "off")],
    }
    hass = FakeHass(START, couple=couple)
    with pytest.raises(b.BatteryError, match="beeinflussen sich"):
        run(b.async_discharge(hass, CFG, {}, 60))


def test_snapshot_survives_failure_so_restore_is_possible():
    hass = FakeHass(START, ignore={"switch.pv"})
    snap = {}
    with pytest.raises(b.BatteryError):
        run(b.async_discharge(hass, CFG, snap, 60))
    assert snap["settings"]  # Rückstellung bleibt möglich
    hass.ignore.clear()
    run(b.async_stop_discharge(hass, snap))
    assert hass.get("select.out").state == "no discharge"


def test_old_snapshot_format_is_restored_in_reverse():
    hass = FakeHass({**START, "number.cur": "60", "select.out": "discharge"})
    snap = {"settings": [["number.cur", "100"], ["select.out", "no discharge"]]}
    run(b.async_stop_discharge(hass, snap))
    assert hass.writes == ["select.out", "number.cur"]
