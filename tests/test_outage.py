from test_battery import Sim
from test_core import Controller, Device, Reading

GOE_ON = Reading(is_on=True, amps=12.0, power_w=8280)
OFF = Reading(is_on=False, amps=12.0, power_w=0)


def setup():
    devices = Sim().devices + [
        Device("dish", "Spüler", "appliance", 60, nominal_w=2000)
    ]
    c = Controller(devices)
    c.use_battery = True
    rd = {
        "goe": GOE_ON,
        "car2": Reading(is_on=True, power_w=2300),
        "bat": Reading(soc=80, power_w=3000),
        "dish": Reading(is_on=True, power_w=1),
    }
    return c, rd


def cmds(actions):
    return [(a.device_id, a.cmd, a.value) for a in actions]


def test_outage_switches_cars_off_and_pauses():
    c, rd = setup()
    c.memory["bat"].bat_a = 40
    c.memory["dish"].shed_off = True
    rd["dish"] = Reading(is_on=False, power_w=0)
    acts = cmds(c.set_outage(True, 1000, rd))
    assert ("goe", "off", None) in acts and ("car2", "off", None) in acts
    assert ("bat", "bat_stop", None) in acts and ("dish", "on", None) in acts
    assert c.update(1100, 20_000, 9500, 9500, rd) == []


def test_restore_staggered_goe_first():
    c, rd = setup()
    c.set_outage(True, 1000, rd)
    off = {**rd, "goe": OFF, "car2": Reading(is_on=False, power_w=0)}
    c.set_outage(False, 5000, off)
    first = cmds(c.update(5000, 500, 9500, 9500, off))
    assert first == [("goe", "amps", 6), ("goe", "on", None)]
    on = {**off, "goe": Reading(is_on=True, amps=6, power_w=4140)}
    assert ("car2", "on", None) not in cmds(c.update(5100, 500, 9500, 9500, on))
    assert ("car2", "on", None) in cmds(c.update(5301, 500, 9500, 9500, on))


def test_normal_restore_ignores_outage_devices():
    c, rd = setup()
    c.set_outage(True, 1000, rd)
    off = {**rd, "goe": OFF, "car2": Reading(is_on=False, power_w=0)}
    c.outage, c.next_restore = False, 10**9
    for t in range(2000, 2600, 5):
        assert not [a for a in c.update(t, 500, 9500, 9500, off) if a.cmd == "on"]


def test_device_can_opt_out():
    c, rd = setup()
    c.devices["car2"].outage_off = False
    assert ("car2", "off", None) not in cmds(c.set_outage(True, 1000, rd))


def test_manual_switch_on_cancels_pending():
    c, rd = setup()
    c.set_outage(True, 1000, rd)
    c.update(1100, 0, 9500, 9500, rd)  # Gerät meldet weiter "an": manuell
    assert not c.memory["car2"].outage


def test_stale_shed_flag_is_cleared_before_outage():
    c, rd = setup()
    c.memory["car2"].shed_off = True  # Merker aus früherer Abschaltung
    c.memory["car2"].changed_at = 4990  # erst vor 10 s, Auto läuft aber (Messwert "an")
    assert ("car2", "off", None) in cmds(c.set_outage(True, 5000, rd))
