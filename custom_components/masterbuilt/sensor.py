"""Sensor platform for Masterbuilt integration."""

from __future__ import annotations

import logging
import time
from collections import deque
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
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import readings
from .const import DOMAIN
from .coordinator import SIGNAL_CONNECTION_STATE, SIGNAL_DEVICE_UPDATE, MasterbuiltCoordinator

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
                key="mainTemp", label="Chamber Temperature",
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

        # Controller error codes, decoded
        entities.append(MasterbuiltErrorSensor(coordinator, thing_name, mac, name))

        # Fuel status (inferred from intensity + temp patterns)
        entities.append(
            MasterbuiltFireHealthSensor(coordinator, thing_name, mac, name)
        )

        # Cook session tracker per probe
        for i in range(1, MAX_PROBES + 1):
            entities.append(
                MasterbuiltCookSessionSensor(
                    coordinator, thing_name, mac, name, probe_num=i,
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
        # Set initial state from coordinator cache
        state = self._coordinator.device_state.get(self._thing_name, {})
        if state and self._coordinator.entities_available:
            self._update_from_state(state)

    @callback
    def _handle_connection_state(self, available: bool) -> None:
        """Handle MQTT connection state change."""
        if not available:
            self._attr_available = False
            self.async_write_ha_state()
        # When available=True, we wait for actual data via _handle_update

    @callback
    def _handle_update(self, state: dict[str, Any]) -> None:
        """Handle state update from coordinator."""
        # Mark available — we have fresh data. Subclass _update_from_state
        # may override this (e.g., probe sensors when probe is unplugged).
        self._attr_available = True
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

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, thing_name, mac, device_name, key, label, icon=None):
        """Initialize."""
        super().__init__(coordinator, thing_name, mac, device_name, key, label)
        if icon:
            self._attr_icon = icon

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Extract diagnostic value from state."""
        if self._key == "firmware":
            self._attr_native_value = state.get("vers")


class MasterbuiltErrorSensor(MasterbuiltSensorBase):
    """The controller's active error codes as text ("OK" or "Err 4: Charcoal failed to ignite")."""

    _attr_icon = "mdi:alert-circle-outline"

    def __init__(self, coordinator, thing_name, mac, device_name):
        """Initialize."""
        super().__init__(coordinator, thing_name, mac, device_name, "errors", "Error")

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Decode the errors slots."""
        codes = readings.active_errors(state)
        self._attr_native_value = readings.describe_errors(codes)
        self._attr_extra_state_attributes = {"codes": codes, "raw": state.get("errors")}


class MasterbuiltFireHealthSensor(MasterbuiltSensorBase):
    """Inferred fire health based on fan intensity vs temperature performance.

    Detects combustion problems: low fuel, fire out, ash buildup, wet wood,
    airflow blockage — anything causing the fire to underperform.

    Logic:
    - Healthy: temp is meeting/exceeding target
    - Struggling: high fan intensity but temp below target
    - Failing: max fan AND temp dropping significantly
    - Idle: grill is off or not engaged
    """

    _attr_icon = "mdi:fire-alert"

    # Rolling window of (timestamp, intensity, temp_delta) samples
    _WINDOW_SIZE = 30  # ~2.5 min at 5s intervals

    def __init__(self, coordinator, thing_name, mac, device_name):
        """Initialize."""
        super().__init__(
            coordinator, thing_name, mac, device_name,
            "fire_health", "Fire Health",
        )
        self._history: deque[tuple[float, int, float]] = deque(maxlen=self._WINDOW_SIZE)
        self._attr_native_value = "Unknown"
        self._max_seen_intensity = 10  # dynamically learned

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Compute fire health from intensity and temp trends."""
        if not state.get("pwrOn") or not state.get("engaged"):
            self._attr_native_value = "Idle"
            self._attr_icon = "mdi:fire-off"
            self._history.clear()
            return

        # Get active heat source
        heat = state.get("heat", {})
        active = None
        for key in ["t2", "t1", "t3", "t4"]:
            source = heat.get(key)
            if isinstance(source, dict) and (source.get("heating") or source.get("trgt")):
                active = source
                break

        if not active:
            self._attr_native_value = "Idle"
            return

        intensity = active.get("intensity", 0)
        target = active.get("trgt", 0)
        main_temp = state.get("mainTemp", 0)

        # Learn the max intensity dynamically
        if intensity > self._max_seen_intensity:
            self._max_seen_intensity = intensity

        temp_delta = main_temp - target  # positive = above target, negative = below

        self._history.append((time.time(), intensity, temp_delta))

        # Need at least 10 samples (~50s) for meaningful analysis
        if len(self._history) < 10:
            self._attr_native_value = "Healthy"
            self._attr_icon = "mdi:fire"
            return

        # Analyze recent window
        recent = list(self._history)
        avg_intensity = sum(s[1] for s in recent) / len(recent)
        avg_delta = sum(s[2] for s in recent) / len(recent)
        # Check if temp is trending down
        first_half_delta = sum(s[2] for s in recent[:len(recent)//2]) / (len(recent)//2)
        second_half_delta = sum(s[2] for s in recent[len(recent)//2:]) / (len(recent) - len(recent)//2)
        temp_trend = second_half_delta - first_half_delta  # negative = getting worse

        max_ref = max(self._max_seen_intensity, 10)
        high_intensity = avg_intensity >= max_ref * 0.7
        max_fan = avg_intensity >= max_ref * 0.9

        if max_fan and avg_delta < -30 and temp_trend < -5:
            self._attr_native_value = "Failing"
            self._attr_icon = "mdi:fire-alert"
        elif high_intensity and avg_delta < -15 and temp_trend < 0:
            self._attr_native_value = "Struggling"
            self._attr_icon = "mdi:fire-alert"
        elif high_intensity and avg_delta < -5:
            self._attr_native_value = "Check Fire"
            self._attr_icon = "mdi:fire"
        else:
            self._attr_native_value = "Healthy"
            self._attr_icon = "mdi:fire"

        self._attr_extra_state_attributes = {
            "avg_intensity": round(avg_intensity, 1),
            "temp_vs_target": round(avg_delta, 1),
            "temp_trend": round(temp_trend, 1),
            "max_intensity_seen": self._max_seen_intensity,
        }


class MasterbuiltCookSessionSensor(MasterbuiltSensorBase):
    """Cook session tracker — monitors probe progress with stall detection.

    States:
    - Idle: probe not connected or no target set
    - Cooking: temp is rising normally
    - Stalling: temp hasn't changed more than 2°F in 10+ min
    - Approaching: within 10°F of target
    - Done: target reached
    - Concern: chamber temp dropped significantly (possible fire out)
    """

    _STALL_WINDOW = 120  # 10 min at 5s intervals
    _STALL_THRESHOLD = 2.0  # °F change threshold for stall detection

    def __init__(self, coordinator, thing_name, mac, device_name, probe_num: int):
        """Initialize."""
        super().__init__(
            coordinator, thing_name, mac, device_name,
            f"cook_session_{probe_num}", f"Probe {probe_num} Session",
        )
        self._probe_num = probe_num
        self._temp_history: deque[tuple[float, float]] = deque(maxlen=self._STALL_WINDOW)
        self._attr_native_value = "Idle"
        self._attr_icon = "mdi:grill-outline"
        self._peak_temp: float = 0
        self._session_start: float | None = None

    def _update_from_state(self, state: dict[str, Any]) -> None:
        """Track cook progress."""
        probes = state.get("probes", {})
        probe = probes.get(f"p{self._probe_num}") if probes else None

        if probe is None:
            self._attr_native_value = "Idle"
            self._attr_icon = "mdi:grill-outline"
            self._attr_available = False
            self._temp_history.clear()
            self._peak_temp = 0
            self._session_start = None
            return

        self._attr_available = True
        temp = probe.get("temp", 0)
        target = probe.get("trgt", 0)
        main_temp = state.get("mainTemp", 0)

        # Track session start
        if self._session_start is None and target > 0:
            self._session_start = time.time()

        now = time.time()
        self._temp_history.append((now, temp))
        self._peak_temp = max(self._peak_temp, temp)

        # Get active heat source for chamber analysis
        heat_target = 0
        heat = state.get("heat", {})
        for key in ["t2", "t1", "t3", "t4"]:
            source = heat.get(key)
            if isinstance(source, dict) and source.get("trgt"):
                heat_target = source["trgt"]
                break

        # Determine state
        if target <= 0:
            status = "Idle"
            icon = "mdi:grill-outline"
        elif temp >= target:
            status = "Done"
            icon = "mdi:check-circle"
        elif heat_target > 0 and main_temp < heat_target - 40:
            # Chamber temp way below target — fire concern
            status = "Concern"
            icon = "mdi:alert-circle"
        elif target - temp <= 10:
            status = "Approaching"
            icon = "mdi:target"
        elif self._is_stalling():
            status = "Stalling"
            icon = "mdi:pause-circle"
        else:
            status = "Cooking"
            icon = "mdi:grill"

        self._attr_native_value = status
        self._attr_icon = icon

        # Useful attributes for automations
        attrs = {
            "probe_temp": temp,
            "probe_target": target,
            "degrees_remaining": max(0, target - temp),
            "peak_temp": self._peak_temp,
        }
        if self._session_start:
            elapsed = now - self._session_start
            attrs["session_minutes"] = round(elapsed / 60, 1)
            if target > temp and elapsed > 60:
                # Estimate time remaining based on recent rate
                rate = self._recent_rate()
                if rate and rate > 0:
                    remaining_deg = target - temp
                    attrs["est_minutes_remaining"] = round(remaining_deg / rate, 0)

        self._attr_extra_state_attributes = attrs

    def _is_stalling(self) -> bool:
        """Detect if the probe temp has stalled."""
        if len(self._temp_history) < 60:  # need ~5 min of data
            return False

        recent = list(self._temp_history)
        # Check last 5 minutes of readings
        five_min_ago = time.time() - 300
        window = [t for ts, t in recent if ts >= five_min_ago]
        if len(window) < 20:
            return False

        temp_range = max(window) - min(window)
        return temp_range <= self._STALL_THRESHOLD

    def _recent_rate(self) -> float | None:
        """Calculate recent temperature change rate in °F/min."""
        if len(self._temp_history) < 20:
            return None

        recent = list(self._temp_history)
        # Use last ~5 minutes
        five_min_ago = time.time() - 300
        window = [(ts, t) for ts, t in recent if ts >= five_min_ago]
        if len(window) < 10:
            return None

        time_span = (window[-1][0] - window[0][0]) / 60  # minutes
        temp_span = window[-1][1] - window[0][1]

        return temp_span / time_span if time_span > 0 else None
