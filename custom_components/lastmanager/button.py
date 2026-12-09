from homeassistant.components.button import ButtonEntity

from .entity import LastmanagerEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([TestNotification(entry.runtime_data)])


class TestNotification(LastmanagerEntity, ButtonEntity):
    """Schickt eine Testnachricht an die gewählten Geräte."""

    def __init__(self, manager):
        super().__init__(manager, "test_notification")

    async def async_press(self) -> None:
        await self.manager.async_send_test()
