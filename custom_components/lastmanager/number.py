from homeassistant.components.number import NumberDeviceClass, NumberEntity
from homeassistant.const import UnitOfPower

from .const import CONF_LIMIT
from .entity import LastmanagerEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([LimitNumber(entry.runtime_data, "limit")])


class LimitNumber(LastmanagerEntity, NumberEntity):
    _attr_device_class = NumberDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_native_min_value = 2
    _attr_native_max_value = 30
    _attr_native_step = 0.1

    @property
    def native_value(self):
        return self.manager.entry.data[CONF_LIMIT]

    async def async_set_native_value(self, value: float) -> None:
        entry = self.manager.entry
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_LIMIT: value}
        )
