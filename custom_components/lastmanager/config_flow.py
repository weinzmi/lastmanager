"""Einrichtung über die Oberfläche; jedes Gerät ist ein eigener Untereintrag."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import selector as sel

from .battery import SETTINGS
from .const import (
    CONF_MODE,
    CONF_NORMAL,
    CONF_NOTIFY_LEVEL,
    CONF_NOTIFY_SERVICES,
    CONF_OUTAGE_DELAY,
    CONF_RESTORE_DELAY,
    CONF_STAGGER,
)
from .const import CONF_GRID, CONF_INVERT, CONF_LIMIT, CONF_MARGIN, DOMAIN


def _num(low, high, step=1, unit=None):
    config = {"min": low, "max": high, "step": step, "mode": "box"}
    if unit:
        config["unit_of_measurement"] = unit
    return sel.NumberSelector(sel.NumberSelectorConfig(**config))


def _entity(*domains):
    return sel.EntitySelector(sel.EntitySelectorConfig(domain=list(domains)))


NOTIFY_LEVELS = [
    {"value": "error", "label": "Nur Fehler"},
    {"value": "warning", "label": "Wichtiges (Fehler, Netzausfall, Abschaltungen)"},
    {"value": "info", "label": "Alle Aktionen (auch Drosseln, Batterie, Sollwerte)"},
    {"value": "debug", "label": "Alles (zusätzlich Testbetrieb und Statuswechsel)"},
]


def _notify_options(hass) -> list[str]:
    names = hass.services.async_services_for_domain("notify")
    return sorted(
        f"notify.{n}" for n in names if n not in ("send_message", "notify")
    )


def _main_schema(hass) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_GRID): _entity("sensor"),
            vol.Required(CONF_INVERT, default=False): sel.BooleanSelector(),
            vol.Required(CONF_LIMIT, default=10): _num(2, 30, 0.1, "kW"),
            vol.Required(CONF_MARGIN, default=0.5): _num(0, 3, 0.1, "kW"),
            vol.Optional(CONF_MODE): _entity("sensor", "select"),
            vol.Required(CONF_NORMAL, default="Hybrid"): sel.TextSelector(),
            vol.Required(CONF_OUTAGE_DELAY, default=10): _num(0, 600, 1, "s"),
            vol.Required(CONF_RESTORE_DELAY, default=300): _num(0, 3600, 30, "s"),
            vol.Required(CONF_STAGGER, default=300): _num(0, 3600, 30, "s"),
            vol.Optional(CONF_NOTIFY_SERVICES): sel.SelectSelector(
                sel.SelectSelectorConfig(
                    options=_notify_options(hass),
                    multiple=True,
                    custom_value=True,
                    mode=sel.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_NOTIFY_LEVEL, default="warning"): sel.SelectSelector(
                sel.SelectSelectorConfig(
                    options=NOTIFY_LEVELS, mode=sel.SelectSelectorMode.DROPDOWN
                )
            ),
        }
    )


SWITCH_DOMAINS = ("switch", "input_boolean", "select")


def _device_schema(kind: str) -> vol.Schema:
    """Felder in der Reihenfolge, in der man sie sinnvoll ausfüllt."""
    fields: dict = {
        vol.Required("name"): sel.TextSelector(),
        vol.Required("priority", default=50): _num(1, 999),
    }
    if kind == "range":
        fields |= {
            vol.Required("amps_entity"): _entity("number", "input_number", "select"),
            vol.Required("min_a", default=6): _num(1, 63, 1, "A"),
            vol.Required("max_a", default=16): _num(1, 63, 1, "A"),
            vol.Required("step_a", default=1): _num(1, 16, 1, "A"),
            vol.Required("phases", default="3"): sel.SelectSelector(
                sel.SelectSelectorConfig(options=["1", "3"])
            ),
            vol.Optional("power_sensor"): _entity("sensor"),
            vol.Optional("switch_entity"): _entity(*SWITCH_DOMAINS),
            vol.Optional("priority_off"): _num(1, 999),
            vol.Required("min_off_s", default=300): _num(30, 3600, 30, "s"),
            vol.Required("outage_off", default=True): sel.BooleanSelector(),
        }
    elif kind == "switch":
        fields |= {
            vol.Required("switch_entity"): _entity(*SWITCH_DOMAINS),
            vol.Required("nominal_w"): _num(10, 30000, 10, "W"),
            vol.Optional("power_sensor"): _entity("sensor"),
            vol.Required("min_off_s", default=300): _num(30, 3600, 30, "s"),
            vol.Required("outage_off", default=True): sel.BooleanSelector(),
        }
    elif kind == "setpoint":
        fields |= {
            vol.Required("setpoint_entity"): _entity(
                "climate", "number", "input_number"
            ),
            vol.Required("setpoint_outage"): _num(-50, 100, 0.1),
            vol.Optional("power_sensor"): _entity("sensor"),
        }
    else:  # appliance
        fields |= {
            vol.Required("switch_entity"): _entity(*SWITCH_DOMAINS),
            vol.Required("power_sensor"): _entity("sensor"),
            vol.Required("nominal_w"): _num(10, 30000, 10, "W"),
            vol.Required("idle_w", default=5): _num(0, 200, 1, "W"),
            vol.Required("idle_s", default=600): _num(60, 7200, 30, "s"),
        }
    return vol.Schema(fields)


def _options_of(hass, entity: str) -> list[str]:
    state = hass.states.get(entity)
    return list(state.attributes.get("options", [])) if state else []


def _value_selector(hass, entity: str):
    """Auswahlliste mit den Werten, die die Entität wirklich kennt."""
    if entity.split(".")[0] == "select":
        if options := _options_of(hass, entity):
            return sel.SelectSelector(
                sel.SelectSelectorConfig(
                    options=options, mode=sel.SelectSelectorMode.DROPDOWN
                )
            )
        return sel.TextSelector()  # Entität gerade nicht verfügbar: Notlösung
    return sel.SelectSelector(
        sel.SelectSelectorConfig(
            options=[
                {"value": "on", "label": "Einschalten (on)"},
                {"value": "off", "label": "Ausschalten (off)"},
            ],
            mode=sel.SelectSelectorMode.DROPDOWN,
        )
    )


def _values_fields(hass, data: dict) -> dict:
    """Pro gewählter Wechselrichter-Entität ein Feld mit passender Auswahlliste."""
    fields: dict = {}
    for key in SETTINGS:
        if entity := data.get(f"{key}_entity"):
            fields[vol.Required(f"{key}_value")] = _value_selector(hass, entity)
    ac = data.get("ac_charger_entity")
    if ac and ac.split(".")[0] == "select":
        fields[vol.Required("ac_off_value")] = _value_selector(hass, ac)
    return fields


def _options_fields(hass, entity: str) -> dict:
    return {
        vol.Required("off_option"): _value_selector(hass, entity),
        vol.Required("on_option"): _value_selector(hass, entity),
    }


def _guess(hass, entity: str, words: tuple[str, ...]) -> str | None:
    """Passende Option vorschlagen (z. B. dont_charge für AUS)."""
    for option in _options_of(hass, entity):
        if option.lower() in words:
            return option
    return None


class LastmanagerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="Lastmanager", data=user_input)
        return self.async_show_form(step_id="user", data_schema=_main_schema(self.hass))

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            return self.async_update_and_abort(entry, data=user_input)
        current = dict(entry.data)
        if CONF_NOTIFY_SERVICES not in current and current.get("notify_service"):
            current[CONF_NOTIFY_SERVICES] = [current["notify_service"]]
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _main_schema(self.hass), current
            ),
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry):
        return {
            "range": DeviceFlow,
            "switch": DeviceFlow,
            "appliance": DeviceFlow,
            "setpoint": DeviceFlow,
            "battery": BatteryFlow,
        }


BATTERY = vol.Schema(
    {
        vol.Required("name", default="Batterie"): sel.TextSelector(),
        vol.Required("soc_entity"): _entity("sensor", "number"),
        vol.Required("power_sensor"): _entity("sensor"),
        vol.Required("invert_power", default=False): sel.BooleanSelector(),
        vol.Required("current_entity"): _entity("number", "input_number", "select"),
        vol.Required("min_soc", default=30): _num(5, 95, 1, "%"),
        vol.Required("capacity_kwh", default=20): _num(1, 200, 0.1, "kWh"),
        vol.Required("max_power_w", default=6000): _num(500, 30000, 100, "W"),
        vol.Required("max_a", default=100): _num(5, 500, 1, "A"),
        vol.Required("volt", default=51.2): _num(12, 1000, 0.1, "V"),
        vol.Required("step_a", default=5): _num(1, 50, 1, "A"),
        vol.Required("priority", default=25): _num(1, 999),
        vol.Required("priority_charge", default=5): _num(1, 999),
        vol.Required("min_on_s", default=300): _num(60, 3600, 30, "s"),
    }
)

def _inverter_schema() -> vol.Schema:
    """Schritt 2a: nur die Entitäten, in der Reihenfolge, in der sie gesetzt werden."""
    fields: dict = {vol.Optional("ac_charger_entity"): _entity(*SWITCH_DOMAINS)}
    for key in SETTINGS:
        fields[vol.Optional(f"{key}_entity")] = _entity(*SWITCH_DOMAINS)
    return vol.Schema(fields)


def _finish(flow: ConfigSubentryFlow, data: dict) -> SubentryFlowResult:
    if flow.source == "reconfigure":
        return flow.async_update_and_abort(
            flow._get_entry(),
            flow._get_reconfigure_subentry(),
            title=data["name"],
            data=data,
        )
    return flow.async_create_entry(title=data["name"], data=data)


class BatteryFlow(ConfigSubentryFlow):
    """Drei Schritte: Speicher, Entitäten des Wechselrichters, deren Werte."""

    _data: dict

    def _previous(self) -> dict:
        if self.source == "reconfigure":
            return dict(self._get_reconfigure_subentry().data)
        return {}

    def _check(self, data: dict) -> dict:
        cap = min(data["max_a"], data["max_power_w"] / data["volt"])
        return {"base": "step_too_big"} if cap < data["step_a"] else {}

    async def async_step_user(self, user_input=None) -> SubentryFlowResult:
        if any(
            s.subentry_type == "battery" for s in self._get_entry().subentries.values()
        ):
            return self.async_abort(reason="only_one")
        errors = {}
        if user_input is not None and not (errors := self._check(user_input)):
            self._data = dict(user_input)
            return await self.async_step_inverter()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(BATTERY, user_input or {}),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None) -> SubentryFlowResult:
        errors = {}
        if user_input is not None and not (errors := self._check(user_input)):
            self._data = dict(user_input)
            return await self.async_step_inverter()
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                BATTERY, user_input or self._previous()
            ),
            errors=errors,
        )

    async def async_step_inverter(self, user_input=None) -> SubentryFlowResult:
        if user_input is not None:
            self._data.update({k: v for k, v in user_input.items() if v})
            return await self.async_step_values()
        return self.async_show_form(
            step_id="inverter",
            data_schema=self.add_suggested_values_to_schema(
                _inverter_schema(), self._previous()
            ),
        )

    async def async_step_values(self, user_input=None) -> SubentryFlowResult:
        fields = _values_fields(self.hass, self._data)
        if not fields:
            return _finish(self, self._data)
        if user_input is not None:
            return _finish(self, {**self._data, **user_input})
        suggested = {
            k: v for k, v in self._previous().items() if k.endswith("_value") or k == "ac_off_value"
        }
        for key in ("discharge_pv", "discharge_nopv"):
            entity = self._data.get(f"{key}_entity")
            if entity and entity.split(".")[0] != "select":
                suggested.setdefault(f"{key}_value", "on")
        ac = self._data.get("ac_charger_entity")
        if ac and ac.split(".")[0] == "select":
            guess = _guess(self.hass, ac, ("off", "aus", "disabled", "disable"))
            if guess:
                suggested.setdefault("ac_off_value", guess)
        return self.async_show_form(
            step_id="values",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), suggested
            ),
        )


class DeviceFlow(ConfigSubentryFlow):
    """Verbraucher; bei einer Auswahl-Entität folgt ein Schritt mit deren Werten."""

    _data: dict

    def _errors(self, data: dict) -> dict:
        if self._subentry_type == "range" and data["min_a"] > data["max_a"]:
            return {"base": "min_max"}
        return {}

    async def _next(self, data: dict) -> SubentryFlowResult:
        self._data = dict(data)
        entity = data.get("switch_entity")
        if entity and entity.split(".")[0] == "select":
            return await self.async_step_options()
        return _finish(self, self._data)

    async def async_step_user(self, user_input=None) -> SubentryFlowResult:
        errors = {}
        if user_input is not None and not (errors := self._errors(user_input)):
            return await self._next(user_input)
        schema = _device_schema(self._subentry_type)
        if user_input:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(self, user_input=None) -> SubentryFlowResult:
        sub = self._get_reconfigure_subentry()
        errors = {}
        if user_input is not None and not (errors := self._errors(user_input)):
            return await self._next(user_input)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _device_schema(self._subentry_type), user_input or sub.data
            ),
            errors=errors,
        )

    async def async_step_options(self, user_input=None) -> SubentryFlowResult:
        entity = self._data["switch_entity"]
        if user_input is not None:
            return _finish(self, {**self._data, **user_input})
        suggested = {}
        if self.source == "reconfigure":
            suggested = {
                k: v
                for k, v in self._get_reconfigure_subentry().data.items()
                if k in ("off_option", "on_option")
            }
        if guess := _guess(self.hass, entity, ("dont_charge", "off", "aus")):
            suggested.setdefault("off_option", guess)
        if guess := _guess(self.hass, entity, ("neutral", "on", "ein")):
            suggested.setdefault("on_option", guess)
        return self.async_show_form(
            step_id="options",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(_options_fields(self.hass, entity)), suggested
            ),
        )
