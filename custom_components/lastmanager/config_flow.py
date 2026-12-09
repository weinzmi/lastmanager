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
    CONF_NOTIFY,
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


MAIN = vol.Schema(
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
        vol.Optional(CONF_NOTIFY): sel.TextSelector(),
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
    else:  # appliance
        fields |= {
            vol.Required("switch_entity"): _entity(*SWITCH_DOMAINS),
            vol.Required("power_sensor"): _entity("sensor"),
            vol.Required("nominal_w"): _num(10, 30000, 10, "W"),
            vol.Required("idle_w", default=5): _num(0, 200, 1, "W"),
            vol.Required("idle_s", default=600): _num(60, 7200, 30, "s"),
        }
    # nur relevant, wenn die Ein/Aus-Entität eine Auswahl (select) ist
    fields[
        vol.Optional("off_option", description={"suggested_value": "dont_charge"})
    ] = sel.TextSelector()
    fields[
        vol.Optional("on_option", description={"suggested_value": "neutral"})
    ] = sel.TextSelector()
    return vol.Schema(fields)


class LastmanagerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="Lastmanager", data=user_input)
        return self.async_show_form(step_id="user", data_schema=MAIN)

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            return self.async_update_and_abort(entry, data=user_input)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(MAIN, entry.data),
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry):
        return {
            "range": DeviceFlow,
            "switch": DeviceFlow,
            "appliance": DeviceFlow,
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

# Vorgabewerte beim Entladen; leer = Einstellung bleibt unverändert
DEFAULT_VALUES = {"discharge_pv": "on", "discharge_nopv": "on"}


def _inverter_schema() -> vol.Schema:
    domains = ("switch", "input_boolean", "select")
    fields: dict = {
        vol.Optional("ac_charger_entity"): _entity(*domains),
        vol.Optional(
            "ac_off_value", description={"suggested_value": "off"}
        ): sel.TextSelector(),
    }
    for key in SETTINGS:
        fields[vol.Optional(f"{key}_entity")] = _entity(*domains)
        fields[
            vol.Optional(
                f"{key}_value",
                description={"suggested_value": DEFAULT_VALUES.get(key, "")},
            )
        ] = sel.TextSelector()
    return vol.Schema(fields)


class BatteryFlow(ConfigSubentryFlow):
    """Zwei Schritte: Speicher, dann Wechselrichter-Einstellungen."""

    _data: dict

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
            self._data = user_input
            return await self.async_step_inverter()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(BATTERY, user_input or {}),
            errors=errors,
        )

    async def async_step_reconfigure(self, user_input=None) -> SubentryFlowResult:
        errors = {}
        if user_input is not None and not (errors := self._check(user_input)):
            self._data = user_input
            return await self.async_step_inverter()
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                BATTERY, user_input or self._get_reconfigure_subentry().data
            ),
            errors=errors,
        )

    async def async_step_inverter(self, user_input=None) -> SubentryFlowResult:
        schema = _inverter_schema()
        if user_input is not None:
            data = {**self._data, **user_input}
            if self.source == "reconfigure":
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    title=data["name"],
                    data=data,
                )
            return self.async_create_entry(title=data["name"], data=data)
        if self.source == "reconfigure":
            schema = self.add_suggested_values_to_schema(
                schema, self._get_reconfigure_subentry().data
            )
        return self.async_show_form(step_id="inverter", data_schema=schema)


class DeviceFlow(ConfigSubentryFlow):
    def _errors(self, data: dict) -> dict:
        if self._subentry_type == "range" and data["min_a"] > data["max_a"]:
            return {"base": "min_max"}
        return {}

    async def async_step_user(self, user_input=None) -> SubentryFlowResult:
        errors = {}
        if user_input is not None and not (errors := self._errors(user_input)):
            return self.async_create_entry(title=user_input["name"], data=user_input)
        schema = _device_schema(self._subentry_type)
        if user_input:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(self, user_input=None) -> SubentryFlowResult:
        sub = self._get_reconfigure_subentry()
        errors = {}
        if user_input is not None and not (errors := self._errors(user_input)):
            return self.async_update_and_abort(
                self._get_entry(), sub, title=user_input["name"], data=user_input
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _device_schema(self._subentry_type), user_input or sub.data
            ),
            errors=errors,
        )
