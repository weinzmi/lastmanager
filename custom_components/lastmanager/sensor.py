from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import UnitOfPower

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
    async_add_entities(
        [PowerSensor(manager, key) for key in VALUES] + [StatusSensor(manager)]
    )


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
    _attr_options = ["start", "ok", "begrenzt", "ueberlast", "keine_messung", "aus"]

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
