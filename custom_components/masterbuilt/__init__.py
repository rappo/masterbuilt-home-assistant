"""Masterbuilt Gravity Series integration for Home Assistant."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_EMAIL, CONF_PASSWORD, DOMAIN, PLATFORMS
from .coordinator import MasterbuiltCoordinator
from .masterbuilt_api import MasterbuiltAPI

_LOGGER = logging.getLogger(__name__)

type MasterbuiltConfigEntry = ConfigEntry


async def async_setup_entry(hass: HomeAssistant, entry: MasterbuiltConfigEntry) -> bool:
    """Set up Masterbuilt from a config entry."""
    email = entry.data[CONF_EMAIL]
    password = entry.data[CONF_PASSWORD]
    storage_dir = Path(hass.config.path(f".storage/{DOMAIN}"))

    api = MasterbuiltAPI(email, password, storage_dir)

    # Authenticate and discover devices
    auth_ok = await hass.async_add_executor_job(api.authenticate)
    if not auth_ok:
        _LOGGER.error("Failed to authenticate with Masterbuilt")
        return False

    devices = await hass.async_add_executor_job(api.get_devices)
    if not devices:
        _LOGGER.error("No devices found")
        return False

    # Provision IoT certificate
    cert_info = await hass.async_add_executor_job(api.provision_certificate)
    if not cert_info:
        _LOGGER.error("Failed to provision IoT certificate")
        return False

    # Create coordinator and connect
    coordinator = MasterbuiltCoordinator(hass, cert_info, devices)
    connected = await coordinator.async_connect()
    if not connected:
        _LOGGER.error("Failed to connect to MQTT")
        return False

    # Store for platforms to access
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {
        "coordinator": coordinator,
        "api": api,
    }

    # Set up entity platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: MasterbuiltConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        coordinator: MasterbuiltCoordinator = data["coordinator"]
        await coordinator.async_disconnect()

    return unload_ok
