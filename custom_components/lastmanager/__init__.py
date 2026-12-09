"""Lastmanager: hält die Viertelstundenleistung unter einer Grenze."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_when_setup

from .const import PLATFORMS
from .coordinator import Manager, async_execute, store_for
from .core import Action

_LOGGER = logging.getLogger(__name__)
CARD_URL = "/lastmanager_static/lastmanager-card.js"
CARD_KEY = "lastmanager_card_registered"


async def _ensure_resource(hass: HomeAssistant, url: str) -> None:
    try:
        from homeassistant.components.lovelace.const import LOVELACE_DATA

        data = hass.data.get(LOVELACE_DATA)
        if data is None or data.resource_mode != "storage":
            return  # YAML-Modus: Ressource bitte selbst eintragen (siehe README)
        res = data.resources
        await res._async_ensure_loaded()
        for item in res.async_items():
            if item["url"].split("?")[0] == CARD_URL:
                if item["url"] != url:
                    await res.async_update_item(item["id"], {"res_type": "module", "url": url})
                return
        await res.async_create_item({"res_type": "module", "url": url})
    except Exception:
        _LOGGER.debug("Ressource nicht automatisch eingetragen", exc_info=True)


async def _register_card(hass: HomeAssistant) -> None:
    """Karte automatisch im Frontend bekannt machen (kein Ressourcen-Eintrag nötig)."""
    if hass.data.get(CARD_KEY) or getattr(hass, "http", None) is None:
        return
    try:
        from homeassistant.components.frontend import add_extra_js_url

        card = Path(__file__).parent / "www" / "lastmanager-card.js"
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL, str(card), False)]
        )
        url = f"{CARD_URL}?v={int(card.stat().st_mtime)}"
        hass.data[CARD_KEY] = True
        if "frontend" in hass.config.components:
            add_extra_js_url(hass, url)
        else:  # Frontend startet erst später
            async def _later(hass_: HomeAssistant, _component: str) -> None:
                add_extra_js_url(hass_, url)

            async_when_setup(hass, "frontend", _later)
        # Zusätzlich als Dashboard-Ressource eintragen: Diese wird vor den Karten
        # geladen. Nur als Extra-Skript kann die Karte auf langsamen Geräten
        # (Smartphone) zu spät kommen -> "Fehlerhafte Konfiguration".
        async_when_setup(hass, "lovelace", lambda h, _c: _ensure_resource(h, url))
    except Exception:  # Karte ist optional, die Regelung darf nie daran scheitern
        _LOGGER.warning("Lastmanager-Karte konnte nicht registriert werden", exc_info=True)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await _register_card(hass)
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
