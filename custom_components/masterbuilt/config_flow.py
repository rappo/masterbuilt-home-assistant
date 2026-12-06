"""Config flow: sign in with the Masterbuilt app account, and reauth when the password changes."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import CONF_EMAIL, CONF_PASSWORD, DOMAIN
from .masterbuilt_api import MasterbuiltAPI, MasterbuiltAuthError, MasterbuiltConnectionError

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema({vol.Required(CONF_EMAIL): str, vol.Required(CONF_PASSWORD): str})
REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): str})


class MasterbuiltConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Masterbuilt."""

    VERSION = 1

    async def _validate(self, email: str, password: str) -> tuple[list[dict[str, Any]] | None, str | None]:
        """(devices, None) when the account works, else (None, error key)."""
        api = MasterbuiltAPI(email, password, entry_dir=None)
        try:
            return await self.hass.async_add_executor_job(api.fetch_devices), None
        except MasterbuiltAuthError:
            return None, "invalid_auth"
        except MasterbuiltConnectionError:
            return None, "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error validating the Masterbuilt account")
            return None, "unknown"

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Sign in."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_EMAIL].lower())
            self._abort_if_unique_id_configured()
            devices, error = await self._validate(user_input[CONF_EMAIL], user_input[CONF_PASSWORD])
            if error:
                errors["base"] = error
            elif not devices:
                return self.async_abort(reason="no_devices")
            else:
                count = len(devices)
                return self.async_create_entry(
                    title=f"Masterbuilt ({count} device{'s' if count != 1 else ''})", data=user_input)
        return self.async_show_form(step_id="user", data_schema=USER_SCHEMA, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Masterbuilt rejected the stored password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the new password and reload the entry with it."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            _, error = await self._validate(entry.data[CONF_EMAIL], user_input[CONF_PASSWORD])
            if error:
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )
