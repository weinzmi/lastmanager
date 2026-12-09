"""Lastmanager: hält die Viertelstundenleistung unter einer Grenze."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import PLATFORMS
from .coordinator import Manager, async_execute, store_for
from .core import Action


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    manager = Manager(hass, entry)
    await manager.async_start()
    entry.runtime_data = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        manager: Manager = entry.runtime_data
        if entry.disabled_by:
            await manager.async_set_flag("enabled", False)
            manager.enabled = True
        await manager.async_stop()
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Beim Löschen nichts abgeschaltet zurücklassen."""
    store = store_for(hass, entry)
    saved = await store.async_load() or {}
    for sid, item in saved.get("devices", {}).items():
        mem, cfg = item["memory"], item["config"]
        snapshot = item.get("snapshot", {})
        if "settings" in snapshot:
            await async_execute(hass, cfg, Action(sid, "bat_stop"), snapshot)
        if "charger" in snapshot:
            await async_execute(hass, cfg, Action(sid, "charge_on"), snapshot)
        if mem.get("restore_a") is not None:
            await async_execute(hass, cfg, Action(sid, "amps", mem["restore_a"]))
        if mem.get("shed_off"):
            await async_execute(hass, cfg, Action(sid, "on"))
    await store.async_remove()
