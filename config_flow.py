"""Config flow for the Perific integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .coordinator import Device
from .hub import CannotConnect, Hub, InvalidAuth

from .const import API_URL, DOMAIN, LEGACY_SUB_TYPES

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


STEP_REAUTH_DATA_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): str})


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Log in once; raises InvalidAuth or CannotConnect."""
    hub = Hub(API_URL, async_get_clientsession(hass))
    await hub.async_login(data[CONF_USERNAME], data[CONF_PASSWORD])
    return {"title": f"Perific Cloud ({data[CONF_USERNAME]})"}


def account_id(username: str) -> str:
    """Unique id of a Perific account: the normalised username."""
    return username.strip().lower()


async def _login_errors(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, str]:
    """Try the login; the form errors to show, or {} when it worked."""
    try:
        await validate_input(hass, data)
    except CannotConnect:
        return {"base": "cannot_connect"}
    except InvalidAuth:
        return {"base": "invalid_auth"}
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Unexpected exception")
        return {"base": "unknown"}
    return {}


class ConfigFlow(ConfigFlow, domain=DOMAIN):  # type: ignore[no-redef]  # name is required by HA
    """Handle a config flow for Perific."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return PerificOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = {**user_input, CONF_USERNAME: user_input[CONF_USERNAME].strip()}
            await self.async_set_unique_id(account_id(user_input[CONF_USERNAME]))
            self._abort_if_unique_id_configured()
            errors = await _login_errors(self.hass, user_input)
            if not errors:
                return self.async_create_entry(
                    title=f"Perific Cloud ({user_input[CONF_USERNAME]})", data=user_input
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Perific rejected the stored password: ask for a new one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            errors = await _login_errors(self.hass, data)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_DATA_SCHEMA,
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the password, or how the account is written (same account)."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input = {**user_input, CONF_USERNAME: user_input[CONF_USERNAME].strip()}
            await self.async_set_unique_id(account_id(user_input[CONF_USERNAME]))
            # Another account belongs in its own entry, with its own history.
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            errors = await _login_errors(self.hass, user_input)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    title=f"Perific Cloud ({user_input[CONF_USERNAME]})",
                    data=user_input,
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, {CONF_USERNAME: entry.data[CONF_USERNAME]}
            ),
            errors=errors,
        )


class PerificOptionsFlow(OptionsFlow):
    """Calibration of first-generation (current-sensor) devices.

    Their energy is estimated from current x voltage, which reads high; a
    per-device scale and offset bring it in line with the real meter:
    calibrated kWh per hour = max(0, scale x estimate - offset).
    """

    def __init__(self) -> None:
        self._device_id: str | None = None

    def _devices(self) -> list[Device]:
        """First-generation devices whose energy is estimated from current.

        Optical-sensor devices are left out: their energy is the meter's own.
        """
        coordinator = getattr(self.config_entry, "runtime_data", None)
        return [
            d for d in (getattr(coordinator, "devices", None) or [])
            if getattr(d, "item_sub_type", None) in LEGACY_SUB_TYPES
            and d.item_sub_type != "OpticalSensor"
        ]

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if getattr(getattr(self.config_entry, "runtime_data", None), "devices", None) is None:
            return self.async_abort(reason="not_loaded")
        devices = self._devices()
        if not devices:
            return self.async_abort(reason="no_calibration")
        if len(devices) == 1:
            self._device_id = str(devices[0].id)
            return await self.async_step_calibrate()
        if user_input is not None:
            self._device_id = user_input["device"]
            return await self.async_step_calibrate()
        options = [SelectOptionDict(value=str(d.id), label=d.name) for d in devices]
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {vol.Required("device"): SelectSelector(SelectSelectorConfig(options=options))}
            ),
        )

    async def async_step_calibrate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        calibration = dict(self.config_entry.options.get("calibration") or {})
        if user_input is not None:
            calibration[self._device_id] = {
                "scale": user_input["scale"],
                "offset": user_input["offset"],
            }
            return self.async_create_entry(
                data={**self.config_entry.options, "calibration": calibration}
            )
        device = next((d for d in self._devices() if str(d.id) == self._device_id), None)
        if device is None:
            return self.async_abort(reason="not_loaded")
        current = calibration.get(self._device_id) or {}
        return self.async_show_form(
            step_id="calibrate",
            data_schema=vol.Schema(
                {
                    vol.Required("scale", default=current.get("scale", 1.0)): vol.All(
                        vol.Coerce(float), vol.Range(min=0.1, max=3.0)
                    ),
                    vol.Required("offset", default=current.get("offset", 0.0)): vol.All(
                        vol.Coerce(float), vol.Range(min=0.0, max=10.0)
                    ),
                }
            ),
            description_placeholders={"device": device.name},
        )
