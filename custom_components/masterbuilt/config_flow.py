"""Config flow for Masterbuilt integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import CONF_EMAIL, CONF_PASSWORD, DOMAIN

_LOGGER = logging.getLogger(__name__)


class MasterbuiltConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Masterbuilt."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            email = user_input[CONF_EMAIL]
            password = user_input[CONF_PASSWORD]

            # Check if already configured
            await self.async_set_unique_id(email.lower())
            self._abort_if_unique_id_configured()

            # Validate credentials (deferred import — deps may not be installed yet)
            from .masterbuilt_api import MasterbuiltAPI  # noqa: E402

            api = MasterbuiltAPI(email, password, storage_dir=None)
            try:
                auth_ok = await self.hass.async_add_executor_job(api.authenticate)
                if auth_ok:
                    devices = await self.hass.async_add_executor_job(api.get_devices)
                    device_count = len(devices) if devices else 0
                    return self.async_create_entry(
                        title=f"Masterbuilt ({device_count} device{'s' if device_count != 1 else ''})",
                        data=user_input,
                    )
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected error during config flow")
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )
