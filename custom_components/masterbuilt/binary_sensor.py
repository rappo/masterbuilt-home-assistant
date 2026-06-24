"""Binary sensor platform for Masterbuilt integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SIGNAL_CONNECTION_STATE, SIGNAL_DEVICE_UPDATE, MasterbuiltCoordinator

_LOGGER = logging.getLogger(__name__)

BINARY_SENSORS = [
    {"key": "pwrOn", "label": "Power", "device_class": BinarySensorDeviceClass.POWER, "icon": "mdi:power"},
    {"key": "engaged", "label": "Cooking", "device_class": BinarySensorDeviceClass.RUNNING, "icon": "mdi:fire"},
    {"key": "heating", "label": "Heating", "device_class": BinarySensorDeviceClass.HEAT, "icon": "mdi:fire-circle"},
    {"key": "doorOpn", "label": "Door", "device_class": BinarySensorDeviceClass.DOOR, "icon": None},
    {"key": "lidOpn", "label": "Lid", "device_class": BinarySensorDeviceClass.OPENING, "icon": None},
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt binary sensors."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: MasterbuiltCoordinator = data["coordinator"]

    entities: list[BinarySensorEntity] = []

    for thing_name, device in coordinator.devices.items():
        name = device.get("givenName", "Smoker")
        mac = device["macAddress"]

        for sensor_def in BINARY_SENSORS:
            entities.append(
                MasterbuiltBinarySensor(
                    coordinator, thing_name, mac, name,
                    key=sensor_def["key"],
                    label=sensor_def["label"],
                    device_class=sensor_def["device_class"],
                    icon=sensor_def.get("icon"),
                )
            )

    async_add_entities(entities)


class MasterbuiltBinarySensor(BinarySensorEntity):
    """Binary sensor for Masterbuilt grill."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: MasterbuiltCoordinator,
        thing_name: str,
        mac: str,
        device_name: str,
        key: str,
        label: str,
        device_class: BinarySensorDeviceClass,
        icon: str | None = None,
    ) -> None:
        """Initialize the binary sensor."""
        self._coordinator = coordinator
        self._thing_name = thing_name
        self._key = key
        self._attr_name = label
        self._attr_unique_id = f"{mac}_{key}"
        self._attr_device_class = device_class
        if icon:
            self._attr_icon = icon
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, mac)},
            name=device_name,
            manufacturer="Masterbuilt",
            model="Gravity Series",
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to dispatcher signals."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_DEVICE_UPDATE}_{self._thing_name}",
                self._handle_update,
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CONNECTION_STATE,
                self._handle_connection_state,
            )
        )
        # Set initial availability based on connection state
        if not self._coordinator.entities_available:
            self._attr_available = False
        state = self._coordinator.device_state.get(self._thing_name, {})
        if state and self._coordinator.entities_available:
            self._update_from_state(state)

    @callback
    def _handle_connection_state(self, available: bool) -> None:
        """Handle MQTT connection state change."""
        if not available:
            self._attr_available = False
            self.async_write_ha_state()

    @callback
    def _handle_update(self, state: dict[str, Any]) -> None:
        """Handle state update."""
        self._attr_available = True
        self._update_from_state(state)
        self.async_write_ha_state()

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract binary value from state."""
        if self._key == "heating":
            # Check if any heat source is actively heating
            heat = state.get("heat", {})
            self._attr_is_on = any(
                isinstance(v, dict) and v.get("heating", False)
                for v in heat.values()
            )
            self._attr_available = True
        elif self._key in state:
            self._attr_is_on = bool(state[self._key])
            self._attr_available = True
        else:
            # Field not reported by this grill model
            self._attr_is_on = None
            self._attr_available = False
