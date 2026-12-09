from test_core import TARGET, Controller, Device, Reading, Window


class Sim:
    """Grundlast, zwei Autos, Speicher (max. 6 kW) mit Netzlader."""

    def __init__(self, bat_priority=25, use=True):
        self.devices = [
            Device("goe", "goE", "range", 10, priority_off=30),
            Device("car2", "Auto 2", "switch", 20, nominal_w=2300),
            Device(
                "bat", "Batterie", "battery", bat_priority, min_soc=30,
                capacity_kwh=20, max_power_w=6000, max_a=120, step_a=5,
            ),
        ]
        self.c = Controller(self.devices)
        self.c.use_battery = use
        self.w = Window()
        self.on = {"goe": True, "car2": True}
        self.amps, self.base, self.soc = 16.0, 500.0, 90.0
        self.car1 = self.car2 = True
        self.bat_a, self.charger, self.charge_w = None, False, 0
        self.t, self.log, self.windows = 900_000.0, [], []

    def bat_power(self):  # positiv = Entladen
        if self.bat_a is not None:
            return self.bat_a * 51.2
        return -self.charge_w if self.charger else 0

    def grid(self):
        cars = (self.amps * 690 if self.on["goe"] and self.car1 else 0) + (
            2300 if self.on["car2"] and self.car2 else 0
        )
        return self.base + cars - self.bat_power()

    def run(self, seconds):
        for _ in range(int(seconds / 5)):
            self.t += 5
            p = self.grid()
            avg = self.w.add(self.t, p)
            if avg is not None:
                self.windows.append(avg)
            readings = {
                "goe": Reading(is_on=self.on["goe"], amps=self.amps),
                "car2": Reading(is_on=self.on["car2"]),
                "bat": Reading(
                    soc=self.soc, power_w=self.bat_power(),
                    charger_on=self.charger,
                ),
            }
            if not self.car1:
                readings["goe"].power_w = 0
            if not self.car2:
                readings["car2"].power_w = 0
            for a in self.c.update(
                self.t, p, self.w.allowed(self.t, TARGET), TARGET, readings
            ):
                self.log.append((a.device_id, a.cmd, a.value))
                if a.cmd == "amps":
                    self.amps = a.value
                elif a.cmd in ("on", "off"):
                    self.on[a.device_id] = a.cmd == "on"
                elif a.cmd == "bat":
                    self.bat_a = a.value
                elif a.cmd == "bat_stop":
                    self.bat_a = None
                else:
                    self.charger = a.cmd == "charge_on"


def test_loads_with_lower_number_go_first():
    s = Sim()
    s.base = 6000  # 19,3 kW: Autos drosseln/abwerfen, Rest aus der Batterie
    s.run(10)
    cmds = [(d, c) for d, c, _ in s.log]
    assert {("goe", "amps"), ("car2", "off"), ("bat", "bat")} <= set(cmds)
    assert s.on["goe"], "goE ganz aus (30) kommt erst nach der Batterie (25)"
    s.run(1800)
    assert max(s.windows) <= 10_000


def test_battery_untouched_if_loads_are_enough():
    s = Sim()
    s.base = 4000
    s.run(900)
    assert s.bat_a is None and not s.on["car2"]


def test_battery_first_if_priority_is_lowest():
    s = Sim(bat_priority=1)
    s.run(900)  # 13,8 kW: 6 kW Batterie reichen
    assert s.on["goe"] and s.on["car2"] and s.amps == 16
    assert 0 < s.bat_a * 51.2 <= 6000
    assert max(s.windows) <= 10_000


def test_not_used_when_deselected():
    s = Sim(bat_priority=1, use=False)
    s.run(900)
    assert s.bat_a is None and s.amps < 16


def test_never_above_power_or_current_limit():
    s = Sim(bat_priority=1)
    s.base = 15_000
    s.run(900)
    values = [v for d, c, v in s.log if c == "bat"]
    assert values and max(values) * 51.2 <= 6000 and max(values) <= 120


def test_stops_at_min_soc_and_loads_take_over():
    s = Sim(bat_priority=1)
    s.run(300)
    assert s.bat_a
    s.soc = 30
    s.run(300)
    assert s.bat_a is None and s.amps < 16
    s.soc = 31  # Hysterese: noch nicht wieder
    s.run(300)
    assert s.bat_a is None


def test_battery_ends_when_load_drops():
    s = Sim(bat_priority=1)
    s.run(600)
    s.car1 = s.car2 = False
    s.run(900)
    assert s.bat_a is None


def test_grid_charging_stopped_first_and_restored():
    s = Sim()
    s.car2, s.charger, s.charge_w, s.amps = False, True, 3000, 10.0
    s.base = 1000  # 1 + 6,9 + 3 = 10,9 kW
    s.run(300)
    assert s.log[0][:2] == ("bat", "charge_off") and s.amps == 10
    s.car1 = False
    s.run(900)
    assert s.charger


def test_important_load_restored_with_battery_support():
    s = Sim()
    s.base = 12_000
    s.run(900)
    assert not s.on["goe"]
    s.base = 3000  # goE-Minimum passt nur mit Batterie gut hinein
    s.run(1800)
    assert s.on["goe"] and max(s.windows[-1:]) <= 10_000


def test_release_and_failsafe_stop_discharge():
    s = Sim(bat_priority=1)
    s.run(300)
    assert ("bat", "bat_stop") in {(a.device_id, a.cmd) for a in s.c.failsafe(s.t, {})}
    s = Sim(bat_priority=1)
    s.run(300)
    assert ("bat", "bat_stop") in {(a.device_id, a.cmd) for a in s.c.release()}
