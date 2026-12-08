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
    }
)

SWITCH_DOMAINS = ("switch", "input_boolean", "select")


def _device_schema(kind: str) -> vol.Schema:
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
            vol.Optional("switch_entity"): _entity(*SWITCH_DOMAINS),
            vol.Optional("priority_off"): _num(1, 999),
            vol.Optional("power_sensor"): _entity("sensor"),
        }
    else:
        power = vol.Required if kind == "appliance" else vol.Optional
        fields |= {
            vol.Required("switch_entity"): _entity(*SWITCH_DOMAINS),
            vol.Required("nominal_w"): _num(10, 30000, 10, "W"),
            power("power_sensor"): _entity("sensor"),
        }
    if kind == "appliance":
        fields |= {
            vol.Required("idle_w", default=5): _num(0, 200, 1, "W"),
            vol.Required("idle_s", default=600): _num(60, 7200, 30, "s"),
        }
    else:
        fields[vol.Required("min_off_s", default=300)] = _num(30, 3600, 30, "s")
    # nur relevant, wenn zum Schalten eine select-Entität gewählt wird
    fields[vol.Required("off_option", default="Off")] = sel.TextSelector()
    fields[vol.Required("on_option", default="Neutral")] = sel.TextSelector()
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
        }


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
