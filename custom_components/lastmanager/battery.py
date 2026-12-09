"""Wechselrichter-Einstellungen setzen, vorher sichern, später zurückstellen."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

# Einstellungen für die Entladung: <key>_entity / <key>_value in der Konfiguration
SETTINGS = (
    "pv_charger",
    "solar_priority",
    "feed_grid",
    "discharge_pv",
    "discharge_nopv",
    "output_priority",
)
ON_WORDS = ("on", "ein", "enabled", "enable", "true", "1")
BAD = ("unknown", "unavailable", "")


def _state(hass: HomeAssistant, entity: str) -> str:
    state = hass.states.get(entity)
    if state is None or state.state in BAD:
        # HA überspringt nicht verfügbare Entitäten still: als Fehler werten
        raise RuntimeError(f"{entity} ist nicht verfügbar")
    return state.state


async def async_set(hass: HomeAssistant, entity: str, value) -> None:
    domain = entity.split(".")[0]
    current = _state(hass, entity)
    if domain in ("number", "input_number"):
        if float(current) == float(value):
            return
        service, data = "set_value", {"value": float(value)}
    elif domain == "select":
        if current == str(value):
            return
        service, data = "select_option", {"option": str(value)}
    else:
        on = str(value).strip().lower() in ON_WORDS
        if (current == "on") == on:
            return
        domain, service, data = "homeassistant", f"turn_{'on' if on else 'off'}", {}
    await hass.services.async_call(
        domain, service, {"entity_id": entity, **data}, blocking=True
    )


def _current_value(hass: HomeAssistant, entity: str, amps: float) -> float | str:
    """Sollstrom an die Möglichkeiten der Entität anpassen."""
    state = hass.states.get(entity)
    if entity.startswith("select."):
        options = []
        for option in state.attributes.get("options", []):
            try:
                options.append((float(option.rstrip(" A")), option))
            except ValueError:
                continue
        fitting = [o for o in options if o[0] >= amps]
        return (min(fitting) if fitting else max(options))[1]
    low = state.attributes.get("min", 0)
    high = state.attributes.get("max", amps)
    return max(low, min(high, amps))


def is_charger_on(hass: HomeAssistant, cfg: dict) -> bool:
    if not (entity := cfg.get("ac_charger_entity")):
        return False
    state = hass.states.get(entity)
    if state is None or state.state in BAD:
        return False
    if entity.startswith("select."):
        return state.state != (cfg.get("ac_off_value") or "off")
    return state.state == "on"


async def async_discharge(
    hass: HomeAssistant, cfg: dict, snapshot: dict, amps: float
) -> None:
    current = cfg["current_entity"]
    active = [
        (cfg[f"{key}_entity"], cfg[f"{key}_value"])
        for key in SETTINGS
        if cfg.get(f"{key}_entity") and cfg.get(f"{key}_value") not in (None, "")
    ]
    if "settings" not in snapshot:
        saved = [(current, _state(hass, current))]
        saved += [(entity, _state(hass, entity)) for entity, _ in active]
        snapshot["settings"] = saved
    # erst den Strom begrenzen, dann die Entladung freigeben
    await async_set(hass, current, _current_value(hass, current, amps))
    for entity, value in active:
        await async_set(hass, entity, value)


async def async_stop_discharge(hass: HomeAssistant, snapshot: dict) -> None:
    # umgekehrte Reihenfolge: Entladung sperren, Strombegrenzung zuletzt
    for entity, value in reversed(snapshot.get("settings", [])):
        await async_set(hass, entity, value)
    snapshot.pop("settings", None)


async def async_charger(
    hass: HomeAssistant, cfg: dict, snapshot: dict, on: bool
) -> None:
    entity = cfg["ac_charger_entity"]
    if not on:
        snapshot.setdefault("charger", _state(hass, entity))
        await async_set(hass, entity, cfg.get("ac_off_value") or "off")
    elif "charger" in snapshot:
        await async_set(hass, entity, snapshot["charger"])
        snapshot.pop("charger")
