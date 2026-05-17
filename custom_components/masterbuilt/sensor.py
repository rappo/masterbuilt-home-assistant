"""Sensor platform for Masterbuilt integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import SIGNAL_DEVICE_UPDATE, MasterbuiltCoordinator

_LOGGER = logging.getLogger(__name__)

# Max probes the grill supports
MAX_PROBES = 4


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt sensors."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: MasterbuiltCoordinator = data["coordinator"]

    entities: list[SensorEntity] = []

    for thing_name, device in coordinator.devices.items():
        name = device.get("givenName", "Smoker")
        mac = device["macAddress"]

        # Chamber temperature
        entities.append(
            MasterbuiltTemperatureSensor(
                coordinator, thing_name, mac, name,
                key="mainTemp", label="Temperature",
            )
        )

        # Heat target
        entities.append(
            MasterbuiltTemperatureSensor(
                coordinator, thing_name, mac, name,
                key="heat_target", label="Heat Target",
            )
        )

        # Heat intensity
        entities.append(
            MasterbuiltGenericSensor(
                coordinator, thing_name, mac, name,
                key="heat_intensity", label="Heat Intensity",
                icon="mdi:fan",
            )
        )

        # Probe temperatures (1-4)
        for i in range(1, MAX_PROBES + 1):
            entities.append(
                MasterbuiltTemperatureSensor(
                    coordinator, thing_name, mac, name,
                    key=f"probe_{i}_temp", label=f"Probe {i}",
                )
            )
            entities.append(
                MasterbuiltTemperatureSensor(
                    coordinator, thing_name, mac, name,
                    key=f"probe_{i}_target", label=f"Probe {i} Target",
                )
            )

        # WiFi signal
        entities.append(
            MasterbuiltSignalSensor(coordinator, thing_name, mac, name)
        )

        # Firmware
        entities.append(
            MasterbuiltDiagnosticSensor(
                coordinator, thing_name, mac, name,
                key="firmware", label="Firmware",
                icon="mdi:chip",
            )
        )

    async_add_entities(entities)


class MasterbuiltSensorBase(SensorEntity):
    """Base class for Masterbuilt sensors."""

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
    ) -> None:
        """Initialize the sensor."""
        self._coordinator = coordinator
        self._thing_name = thing_name
        self._key = key
        self._attr_name = label
        self._attr_unique_id = f"{mac}_{key}"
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
        # Set initial state from coordinator cache
        state = self._coordinator.device_state.get(self._thing_name, {})
        if state:
            self._update_from_state(state)

    @callback
    def _handle_update(self, state: dict[str, Any]) -> None:
        """Handle state update from coordinator."""
        self._update_from_state(state)
        self.async_write_ha_state()

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract value from shadow state. Override in subclasses."""
        raise NotImplementedError

    def _get_probe(self, state: dict, probe_num: int) -> dict | None:
        """Get probe data, handling None values."""
        probes = state.get("probes", {})
        return probes.get(f"p{probe_num}") if probes else None

    def _get_active_heat(self, state: dict) -> dict | None:
        """Get the active heat source (the one that's heating or has a target)."""
        heat = state.get("heat", {})
        for key in ["t2", "t1", "t3", "t4"]:
            source = heat.get(key)
            if isinstance(source, dict) and (source.get("heating") or source.get("trgt")):
                return source
        return None


class MasterbuiltTemperatureSensor(MasterbuiltSensorBase):
    """Temperature sensor (chamber, probe, or target)."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract temperature from state."""
        key = self._key

        if key == "mainTemp":
            self._attr_native_value = state.get("mainTemp")

        elif key == "heat_target":
            heat = self._get_active_heat(state)
            self._attr_native_value = heat.get("trgt") if heat else None

        elif key.startswith("probe_") and key.endswith("_temp"):
            num = int(key.split("_")[1])
            probe = self._get_probe(state, num)
            self._attr_native_value = probe.get("temp") if probe else None
            # Mark unavailable if probe not connected
            self._attr_available = probe is not None

        elif key.startswith("probe_") and key.endswith("_target"):
            num = int(key.split("_")[1])
            probe = self._get_probe(state, num)
            self._attr_native_value = probe.get("trgt") if probe else None
            self._attr_available = probe is not None

        # Respect unit setting from grill
        if state.get("fah") is False:
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS


class MasterbuiltGenericSensor(MasterbuiltSensorBase):
    """Generic numeric sensor."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, thing_name, mac, device_name, key, label, icon=None):
        """Initialize."""
        super().__init__(coordinator, thing_name, mac, device_name, key, label)
        if icon:
            self._attr_icon = icon

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract value from state."""
        if self._key == "heat_intensity":
            heat = self._get_active_heat(state)
            self._attr_native_value = heat.get("intensity") if heat else None


class MasterbuiltSignalSensor(MasterbuiltSensorBase):
    """WiFi signal strength sensor."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, thing_name, mac, device_name):
        """Initialize."""
        super().__init__(coordinator, thing_name, mac, device_name, "rssi", "WiFi Signal")
        self._attr_icon = "mdi:wifi"

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract RSSI from state."""
        self._attr_native_value = state.get("RSSI")


class MasterbuiltDiagnosticSensor(MasterbuiltSensorBase):
    """Diagnostic sensor (firmware, model, etc)."""

    _attr_entity_category = "diagnostic"

    def __init__(self, coordinator, thing_name, mac, device_name, key, label, icon=None):
        """Initialize."""
        super().__init__(coordinator, thing_name, mac, device_name, key, label)
        if icon:
            self._attr_icon = icon

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract diagnostic value from state."""
        if self._key == "firmware":
            self._attr_native_value = state.get("vers")
