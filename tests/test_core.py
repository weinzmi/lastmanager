import importlib.util
import pathlib
import sys

path = pathlib.Path(__file__).parents[1] / "custom_components/lastmanager/core.py"
spec = importlib.util.spec_from_file_location("core", path)
core = importlib.util.module_from_spec(spec)
sys.modules["core"] = core
spec.loader.exec_module(core)

Device, Reading, Controller, Window = (
    core.Device, core.Reading, core.Controller, core.Window,
)
TARGET = 9500


class House:
    """Simuliert das Haus des Anwenders."""

    def __init__(self):
        self.devices = [
            Device("goe", "goE", "range", 10, priority_off=30),
            Device("car2", "Auto 2", "switch", 20, nominal_w=2300),
            Device("dry", "Trockner", "appliance", 40, nominal_w=700),
            Device("wash", "Waschmaschine", "appliance", 50, nominal_w=2000),
            Device("dish", "Geschirrspüler", "appliance", 60, nominal_w=2000),
        ]
        self.c = Controller(self.devices)
        self.w = Window()
        self.on = {d.id: True for d in self.devices}
        self.amps = 16.0
        self.car1 = self.car2 = True
        self.running = {"dry": False, "wash": False, "dish": False}
        self.base = 500.0
        self.t = 900_000.0
        self.log, self.windows = [], []

    def load(self, did):
        if not self.on[did]:
            return 0
        if did == "goe":
            return self.amps * 690 if self.car1 else 0
        if did == "car2":
            return 2300 if self.car2 else 0
        nominal = next(d for d in self.devices if d.id == did).nominal_w
        return nominal if self.running[did] else 1

    def grid(self):
        return self.base + sum(self.load(d.id) for d in self.devices)

    def run(self, seconds):
        for _ in range(int(seconds / 5)):
            self.t += 5
            p = self.grid()
            avg = self.w.add(self.t, p)
            if avg is not None:
                self.windows.append(avg)
            readings = {
                d.id: Reading(
                    is_on=self.on[d.id],
                    amps=self.amps if d.id == "goe" else None,
                    power_w=self.load(d.id),
                )
                for d in self.devices
            }
            for a in self.c.update(
                self.t, p, self.w.allowed(self.t, TARGET), TARGET, readings
            ):
                self.log.append((self.t, a.device_id, a.cmd, a.value))
                if a.cmd == "amps":
                    self.amps = a.value
                else:
                    self.on[a.device_id] = a.cmd == "on"


def test_both_cars_stay_below_limit():
    h = House()  # 0,5 + 11 + 2,3 = 13,8 kW
    h.run(3600)
    assert max(h.windows) <= 10_000
    assert h.on["goe"] and h.on["car2"] and 6 <= h.amps < 16


def test_cooking_sheds_in_priority_order_and_restores():
    h = House()
    h.run(1800)
    h.log.clear()
    h.base = 7000  # Herd + Backrohr
    h.run(900)
    assert not h.on["car2"] and not h.on["goe"]
    order = [(d, c) for _, d, c, _ in h.log if d in ("goe", "car2")]
    assert order.index(("car2", "off")) < order.index(("goe", "off"))
    h.base = 500
    h.run(3600)
    assert h.on["goe"] and h.on["car2"]
    assert max(h.windows) <= 10_000


def test_running_appliance_is_never_switched_off():
    h = House()
    h.running["wash"] = True
    h.base = 12_000
    h.run(1800)
    assert h.on["wash"]


def test_idle_appliance_locked_then_released():
    h = House()
    h.car1 = h.car2 = False
    h.base = 9000
    h.run(500)
    assert h.on["dish"], "vor Ablauf der Leerlaufzeit nicht sperren"
    h.run(300)
    assert not h.on["dish"] and not h.on["wash"] and not h.on["dry"]
    h.base = 500
    h.run(600)
    assert h.on["dish"] and h.on["wash"] and h.on["dry"]


def test_appliance_not_locked_if_cars_can_make_room():
    h = House()
    h.run(1800)
    assert h.on["dish"] and h.on["wash"]


def test_manual_state_is_respected():
    h = House()
    h.on["car2"] = False  # selbst ausgeschaltet
    h.car1 = False
    h.run(1800)
    assert not h.on["car2"]


def test_release_restores_everything():
    h = House()
    h.base = 12_000
    h.run(300)
    cmds = {(a.device_id, a.cmd, a.value) for a in h.c.release()}
    assert ("goe", "on", None) in cmds
    assert ("car2", "on", None) in cmds


def test_failsafe_goes_to_minimum():
    h = House()
    acts = h.c.failsafe(1000, {"goe": Reading(amps=16)})
    assert [(a.cmd, a.value) for a in acts] == [("amps", 6)]


def test_no_false_shedding_at_end_of_window():
    w = Window()
    for t in range(900, 1800, 5):
        w.add(t, 9300)  # dauerhaft knapp unter dem Ziel
        assert w.allowed(t, TARGET) >= 9300, t


def test_window_average():
    w = Window()
    results = [w.add(900 + i, 4000 if i < 450 else 8000) for i in range(0, 901, 5)]
    assert abs(results[-1] - 6000) < 50


def test_release_restores_current_after_throttling():
    h = House()
    h.run(300)
    assert ("goe", "amps", 16.0) in {
        (a.device_id, a.cmd, a.value) for a in h.c.release()
    }


def test_wallbox_restarts_at_minimum_current():
    h = House()
    h.base = 12_000
    h.run(900)
    assert not h.on["goe"]
    h.base, h.log = 500, []
    h.run(1800)
    goe = [(c, v) for _, d, c, v in h.log if d == "goe"]
    assert goe[:2] == [("amps", 6), ("on", None)]
