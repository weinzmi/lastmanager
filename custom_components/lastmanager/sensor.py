from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfEnergy, UnitOfPower

from .entity import LastmanagerEntity


def _kw(value):
    return None if value is None else round(value / 1000, 2)


VALUES = {
    # Mittelwert, falls die Leistung bis zum Fensterende gleich bleibt
    "forecast": lambda m: None
    if m.window.start is None or m.allowed is None
    else _kw(m.window.projected(m.window.last_t)),
    "allowed": lambda m: _kw(m.allowed),
    "month_peak": lambda m: _kw(m.month_peak),
}


async def async_setup_entry(hass, entry, async_add_entities):
    manager = entry.runtime_data
    sensors = [PowerSensor(manager, key) for key in VALUES]
    sensors.append(StatusSensor(manager))
    sensors.append(DashboardSensor(manager))
    if manager.battery():
        sensors += [BatteryEnergy(manager), BatteryLimit(manager)]
    async_add_entities(sensors)


class BatteryEnergy(LastmanagerEntity, SensorEntity):
    """Energie oberhalb des Mindest-SoC."""

    _attr_device_class = SensorDeviceClass.ENERGY_STORAGE
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, manager):
        super().__init__(manager, "battery_energy")

    @property
    def native_value(self):
        device, _ = self.manager.battery()
        state = self.hass.states.get(
            self.manager.configs[device.id]["soc_entity"]
        )
        try:
            soc = float(state.state)
        except (AttributeError, ValueError):
            return None
        return round(max(soc - device.min_soc, 0) / 100 * device.capacity_kwh, 1)


class BatteryLimit(LastmanagerEntity, SensorEntity):
    """Vom Regler freigegebene Entladeleistung (0 = greift nicht ein)."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT

    def __init__(self, manager):
        super().__init__(manager, "battery_limit")

    @property
    def native_value(self):
        device, memory = self.manager.battery()
        return round((memory.bat_a or 0) * device.volt / 1000, 2)


class PowerSensor(LastmanagerEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, manager, key):
        super().__init__(manager, key)
        self._key = key

    @property
    def native_value(self):
        return VALUES[self._key](self.manager)


class StatusSensor(LastmanagerEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["start", "ok", "begrenzt", "ueberlast", "keine_messung", "aus", "netzausfall"]

    def __init__(self, manager):
        super().__init__(manager, "status")

    @property
    def native_value(self):
        return self.manager.status

    @property
    def extra_state_attributes(self):
        return {
            "begrenzte_geraete": self.manager.limited_devices(),
            "letzte_aktion": self.manager.last_action,
        }


class DashboardSensor(LastmanagerEntity, SensorEntity):
    """Alle Daten für die Lastmanager-Karte (nicht in der Historie gespeichert)."""

    _unrecorded_attributes = frozenset(
        {"series", "hist", "devices", "log", "upcoming", "paused"}
    )
    _attr_entity_registry_enabled_default = True

    def __init__(self, manager):
        super().__init__(manager, "dashboard")

    @property
    def native_value(self):
        return self.manager.status

    @property
    def extra_state_attributes(self):
        return self.manager.dashboard()
