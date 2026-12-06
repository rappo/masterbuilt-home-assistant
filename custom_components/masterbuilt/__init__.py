"""Masterbuilt (Gravity Series and other Wi-Fi grills) integration for Home Assistant."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from . import storage
from .const import CONF_EMAIL, CONF_PASSWORD, DOMAIN, PLATFORMS
from .coordinator import MasterbuiltCoordinator
from .masterbuilt_api import MasterbuiltAPI, MasterbuiltAuthError, MasterbuiltError

_LOGGER = logging.getLogger(__name__)

type MasterbuiltConfigEntry = ConfigEntry[MasterbuiltCoordinator]


def _prepare_entry_dir(root: Path, entry_dir: Path) -> None:
    """Give the entry its own folder, taking over the pre-2026-12-06 shared files once."""
    if storage.migrate_legacy(root, entry_dir):
        _LOGGER.info("Moved the stored certificate into this entry's own folder")
    storage.secure_dir(entry_dir)


async def async_setup_entry(hass: HomeAssistant, entry: MasterbuiltConfigEntry) -> bool:
    """Set up Masterbuilt from a config entry.

    A rejected password starts Home Assistant's reauth flow; anything else that
    fails (cloud unreachable, policy not attached) is retried by Home Assistant
    with backoff instead of leaving the integration dead until a manual reload.
    """
    root = Path(hass.config.path(".storage", DOMAIN))
    entry_dir = root / entry.entry_id
    await hass.async_add_executor_job(_prepare_entry_dir, root, entry_dir)

    api = MasterbuiltAPI(entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD], entry_dir)
    try:
        devices = await hass.async_add_executor_job(api.get_devices)
        if not devices:
            raise ConfigEntryNotReady("No grills are paired to this Masterbuilt account")
        cert_info = await hass.async_add_executor_job(api.ensure_certificate, devices)
    except MasterbuiltAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except MasterbuiltError as err:
        raise ConfigEntryNotReady(str(err)) from err

    # Connecting never fails setup: an unreachable broker is retried in the background
    coordinator = MasterbuiltCoordinator(hass, entry.entry_id, cert_info, devices)
    await coordinator.async_connect()
    entry.runtime_data = coordinator
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await coordinator.async_disconnect()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MasterbuiltConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_disconnect()
    return unload_ok
