from homeassistant.components.switch import SwitchEntity

from .entity import LastmanagerEntity


async def async_setup_entry(hass, entry, async_add_entities):
    manager = entry.runtime_data
    keys = ["enabled", "dry_run"]
    if manager.battery():
        keys.append("use_battery")
    async_add_entities([FlagSwitch(manager, key) for key in keys])


class FlagSwitch(LastmanagerEntity, SwitchEntity):
    def __init__(self, manager, key):
        super().__init__(manager, key)
        self._key = key

    @property
    def is_on(self):
        return getattr(self.manager, self._key)

    async def async_turn_on(self, **kwargs):
        await self.manager.async_set_flag(self._key, True)

    async def async_turn_off(self, **kwargs):
        await self.manager.async_set_flag(self._key, False)
