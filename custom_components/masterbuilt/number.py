"""Number platform for Masterbuilt integration — target temperature controls."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SIGNAL_CONNECTION_STATE, SIGNAL_DEVICE_UPDATE, MasterbuiltCoordinator

_LOGGER = logging.getLogger(__name__)

MAX_PROBES = 4


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt number controls."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: MasterbuiltCoordinator = data["coordinator"]

    entities: list[NumberEntity] = []

    for thing_name, device in coordinator.devices.items():
        name = device.get("givenName", "Smoker")
        mac = device["macAddress"]

        # Grill target temperature
        entities.append(
            MasterbuiltTargetTemp(
                coordinator, thing_name, mac, name,
                key="heat_target",
                label="Target Temperature",
                min_value=150,
                max_value=700,
                step=5,
            )
        )

        # Probe targets (1-4)
        for i in range(1, MAX_PROBES + 1):
            entities.append(
                MasterbuiltProbeTarget(
                    coordinator, thing_name, mac, name,
                    probe_num=i,
                )
            )

    async_add_entities(entities)


class MasterbuiltTargetTemp(NumberEntity):
    """Number control for grill target temperature."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:thermometer"

    def __init__(
        self,
        coordinator: MasterbuiltCoordinator,
        thing_name: str,
        mac: str,
        device_name: str,
        key: str,
        label: str,
        min_value: float,
        max_value: float,
        step: float,
    ) -> None:
        """Initialize the number control."""
        self._coordinator = coordinator
        self._thing_name = thing_name
        self._key = key
        self._attr_name = label
        self._attr_unique_id = f"{mac}_{key}_control"
        self._attr_native_min_value = min_value
        self._attr_native_max_value = max_value
        self._attr_native_step = step
        self._heat_key: str | None = None  # Track which heat source is active (t1-t4)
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
        """Extract current target from state."""
        heat = state.get("heat", {})
        for key in ["t2", "t1", "t3", "t4"]:
            source = heat.get(key)
            if isinstance(source, dict) and (source.get("heating") or source.get("trgt")):
                self._heat_key = key
                self._attr_native_value = source.get("trgt")
                # Use device-reported min/max if available
                if source.get("min"):
                    self._attr_native_min_value = source["min"]
                if source.get("max"):
                    self._attr_native_max_value = source["max"]
                break

        if state.get("fah") is False:
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    async def async_set_native_value(self, value: float) -> None:
        """Set target temperature on the grill."""
        heat_key = self._heat_key or "t2"
        await self.hass.async_add_executor_job(
            self._coordinator.set_desired_state,
            self._thing_name,
            {"heat": {heat_key: {"trgt": int(value)}}},
        )


class MasterbuiltProbeTarget(NumberEntity):
    """Number control for probe target temperature."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:thermometer-probe"
    _attr_native_min_value = 100
    _attr_native_max_value = 400
    _attr_native_step = 1

    def __init__(
        self,
        coordinator: MasterbuiltCoordinator,
        thing_name: str,
        mac: str,
        device_name: str,
        probe_num: int,
    ) -> None:
        """Initialize the probe target control."""
        self._coordinator = coordinator
        self._thing_name = thing_name
        self._probe_num = probe_num
        self._attr_name = f"Probe {probe_num} Target"
        self._attr_unique_id = f"{mac}_probe_{probe_num}_target_control"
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
        """Extract probe target from state."""
        probes = state.get("probes", {})
        probe = probes.get(f"p{self._probe_num}")
        if probe is not None:
            self._attr_native_value = probe.get("trgt")
            self._attr_available = True
        else:
            self._attr_native_value = None
            self._attr_available = False

        if state.get("fah") is False:
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    async def async_set_native_value(self, value: float) -> None:
        """Set probe target temperature."""
        await self.hass.async_add_executor_job(
            self._coordinator.set_desired_state,
            self._thing_name,
            {"probes": {f"p{self._probe_num}": {"trgt": int(value)}}},
        )
