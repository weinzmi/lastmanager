"""Wechselrichter-Einstellungen sicher setzen, sichern und zurückstellen.

Wechselrichter verändern Einstellungen oft gegenseitig (z. B. setzt eine neue
Ausgangs-Priorität die Entlade-Freigaben zurück) und bestätigen Änderungen erst
nach Sekunden. Deshalb gilt:
  * feste Reihenfolge: erst Prioritäten, dann Ein/Aus-Freigaben
  * nach jeder Änderung warten, bis die Entität den Wert wirklich zeigt
  * danach alle Werte erneut prüfen, bis ein Durchlauf nichts mehr ändert
  * gelingt das nicht, wird ein Fehler gemeldet (nichts bleibt halb gesetzt)
"""

from __future__ import annotations

import asyncio

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

# Reihenfolge, in der gesetzt wird (und in der die Formulare sie zeigen)
SETTINGS = (
    "solar_priority",
    "output_priority",
    "pv_charger",
    "discharge_pv",
    "discharge_nopv",
    "feed_grid",
)
ON_WORDS = ("on", "ein", "enabled", "enable", "true", "1")
BAD = ("unknown", "unavailable", "")
CONFIRM_TIMEOUT = 30.0  # so lange auf die Bestätigung durch den Wechselrichter warten
POLL_S = 0.5
MAX_PASSES = 4  # Durchläufe über alle Einstellungen, bis nichts mehr abweicht


class BatteryError(RuntimeError):
    """Eine Einstellung konnte nicht sicher gesetzt werden."""


def _state(hass: HomeAssistant, entity: str) -> str:
    state = hass.states.get(entity)
    if state is None or state.state in BAD:
        raise BatteryError(f"{entity} ist nicht verfügbar")
    return state.state


def _same(hass: HomeAssistant, entity: str, value) -> bool:
    current = _state(hass, entity)
    domain = entity.split(".")[0]
    if domain in ("number", "input_number"):
        try:
            return abs(float(current) - float(value)) < 0.01
        except ValueError:
            return False
    if domain == "select":
        return current == str(value)
    return (current == "on") == (str(value).strip().lower() in ON_WORDS)


async def async_set(hass: HomeAssistant, entity: str, value) -> bool:
    """Wert setzen und warten, bis er bestätigt ist.

    Liefert True, wenn geschrieben werden musste, False wenn der Wert schon stimmte.
    """
    if _same(hass, entity, value):
        return False
    domain = entity.split(".")[0]
    if domain in ("number", "input_number"):
        service, data = "set_value", {"value": float(value)}
    elif domain == "select":
        service, data = "select_option", {"option": str(value)}
    else:
        on = str(value).strip().lower() in ON_WORDS
        domain, service, data = "homeassistant", f"turn_{'on' if on else 'off'}", {}
    try:
        await hass.services.async_call(
            domain, service, {"entity_id": entity, **data}, blocking=True
        )
    except HomeAssistantError as err:
        raise BatteryError(f"{entity}: Schreiben fehlgeschlagen ({err})") from err
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONFIRM_TIMEOUT
    while True:
        try:
            ok = _same(hass, entity, value)
        except BatteryError:  # kurz nicht verfügbar: weiter warten
            ok = False
        if ok:
            return True
        if loop.time() > deadline:
            state = hass.states.get(entity)
            raise BatteryError(
                f"{entity}: Wert {value} wurde vom Wechselrichter nicht übernommen "
                f"(steht auf {state.state if state else '?'})"
            )
        await asyncio.sleep(POLL_S)


async def _converge(hass: HomeAssistant, targets: list[tuple[str, object]]) -> None:
    """Alle Einstellungen der Reihe nach setzen und so oft prüfen, bis sie halten."""
    for _ in range(MAX_PASSES):
        changed = False
        for entity, value in targets:
            if await async_set(hass, entity, value):
                changed = True
        if not changed:
            return
    wrong = []
    for entity, value in targets:
        try:
            if not _same(hass, entity, value):
                wrong.append(entity)
        except BatteryError:
            wrong.append(entity)
    raise BatteryError(
        "Die Einstellungen beeinflussen sich gegenseitig und halten nicht: "
        + ", ".join(wrong or [e for e, _ in targets])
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


def targets(cfg: dict) -> list[tuple[str, object]]:
    return [
        (cfg[f"{key}_entity"], cfg[f"{key}_value"])
        for key in SETTINGS
        if cfg.get(f"{key}_entity") and cfg.get(f"{key}_value") not in (None, "")
    ]


async def async_discharge(
    hass: HomeAssistant, cfg: dict, snapshot: dict, amps: float
) -> None:
    """Entlademodus herstellen. Darf beliebig oft aufgerufen werden: Es wird nur
    geschrieben, was abweicht."""
    current = cfg["current_entity"]
    wanted = targets(cfg)
    if "settings" not in snapshot:
        # Reihenfolge fürs Zurückstellen: Prioritäten/Freigaben, Strombegrenzung zuletzt
        saved = [(entity, _state(hass, entity)) for entity, _ in wanted]
        saved.append((current, _state(hass, current)))
        snapshot["settings"] = saved
        snapshot["v"] = 2
    # erst den Strom begrenzen, dann die Entladung freigeben
    await _converge(
        hass, [(current, _current_value(hass, current, amps)), *wanted]
    )


async def async_stop_discharge(hass: HomeAssistant, snapshot: dict) -> None:
    saved = [tuple(item) for item in snapshot.get("settings", [])]
    if saved and snapshot.get("v") != 2:
        saved.reverse()  # Stand vor Version 0.4: umgekehrte Reihenfolge
    if saved:
        await _converge(hass, saved)
    snapshot.pop("settings", None)
    snapshot.pop("v", None)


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
