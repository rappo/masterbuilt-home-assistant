"""Switch platform for Masterbuilt integration — power control and sensor overrides."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SIGNAL_CONNECTION_STATE, SIGNAL_DEVICE_UPDATE, MasterbuiltCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt switches."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: MasterbuiltCoordinator = data["coordinator"]

    entities: list[SwitchEntity] = []

    for thing_name, device in coordinator.devices.items():
        name = device.get("givenName", "Smoker")
        mac = device["macAddress"]

        # Power on/off — matches the Android app's power toggle
        entities.append(
            MasterbuiltPowerSwitch(
                coordinator, thing_name, mac, name,
            )
        )

        # Door sensor override — lets you tell the controller the door is closed
        # even when the physical sensor reports open (useful for failed sensors)
        entities.append(
            MasterbuiltSensorOverride(
                coordinator, thing_name, mac, name,
                shadow_key="doorOpn",
                label="Door Sensor Override",
                icon="mdi:door-closed-lock",
            )
        )

        # Lid sensor override
        entities.append(
            MasterbuiltSensorOverride(
                coordinator, thing_name, mac, name,
                shadow_key="lidOpn",
                label="Lid Sensor Override",
                icon="mdi:lock-outline",
            )
        )

    async_add_entities(entities)


class MasterbuiltPowerSwitch(SwitchEntity):
    """Switch to turn the smoker on or off.

    Writes {pwrOn: true/false} to the AWS IoT desired shadow state,
    matching the power control in the Masterbuilt Android app.
    Tracks current power state from the reported shadow.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:power"

    def __init__(
        self,
        coordinator: MasterbuiltCoordinator,
        thing_name: str,
        mac: str,
        device_name: str,
    ) -> None:
        """Initialize the power switch."""
        self._coordinator = coordinator
        self._thing_name = thing_name
        self._attr_name = "Power"
        self._attr_unique_id = f"{mac}_power_switch"
        self._attr_is_on = False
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
        # Initialize from current state if available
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
        """Handle state update from shadow."""
        self._attr_available = True
        self._update_from_state(state)
        self.async_write_ha_state()

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract power state from reported shadow."""
        if "pwrOn" in state:
            self._attr_is_on = bool(state["pwrOn"])

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the smoker on."""
        await self.hass.async_add_executor_job(
            self._coordinator.set_desired_state,
            self._thing_name,
            {"pwrOn": True},
        )
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the smoker off."""
        await self.hass.async_add_executor_job(
            self._coordinator.set_desired_state,
            self._thing_name,
            {"pwrOn": False},
        )
        self._attr_is_on = False
        self.async_write_ha_state()


class MasterbuiltSensorOverride(SwitchEntity):
    """Switch to override door/lid sensor — forces 'closed' state.

    When ON: sends desired state {doorOpn: false} to tell the controller
    the sensor should be treated as closed, bypassing a faulty sensor.
    When OFF: clears the override (normal sensor behavior).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: MasterbuiltCoordinator,
        thing_name: str,
        mac: str,
        device_name: str,
        shadow_key: str,
        label: str,
        icon: str,
    ) -> None:
        """Initialize the override switch."""
        self._coordinator = coordinator
        self._thing_name = thing_name
        self._shadow_key = shadow_key
        self._attr_name = label
        self._attr_unique_id = f"{mac}_{shadow_key}_override"
        self._attr_icon = icon
        self._attr_is_on = False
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
        if not self._coordinator.entities_available:
            self._attr_available = False

    @callback
    def _handle_connection_state(self, available: bool) -> None:
        """Handle MQTT connection state change."""
        if not available:
            self._attr_available = False
            self.async_write_ha_state()

    @callback
    def _handle_update(self, state: dict[str, Any]) -> None:
        """Track whether the sensor is currently reporting open."""
        self._attr_available = True
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable override — tell controller sensor is closed."""
        await self.hass.async_add_executor_job(
            self._coordinator.set_desired_state,
            self._thing_name,
            {self._shadow_key: False},
        )
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable override — return to normal sensor behavior.

        We set desired to null to clear the override, letting the
        physical sensor take over again.
        """
        await self.hass.async_add_executor_job(
            self._coordinator.set_desired_state,
            self._thing_name,
            {self._shadow_key: None},
        )
        self._attr_is_on = False
        self.async_write_ha_state()
