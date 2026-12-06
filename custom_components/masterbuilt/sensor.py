"""Sensor platform: temperatures, heat, errors, and the inferred fire and cook state."""

from __future__ import annotations

import time
from collections import deque
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MasterbuiltConfigEntry, readings
from .entity import MasterbuiltEntity, temperature_unit

PROBES = range(1, 5)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MasterbuiltConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt sensors."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for device in coordinator.devices.values():
        entities += [
            TemperatureSensor(coordinator, device, "mainTemp", "Chamber Temperature",
                              lambda s: s.get("mainTemp")),
            TemperatureSensor(coordinator, device, "heat_target", "Heat Target",
                              readings.heat_target, setpoint=True),
            HeatIntensitySensor(coordinator, device),
        ]
        for n in PROBES:
            entities += [
                TemperatureSensor(coordinator, device, f"probe_{n}_temp", f"Probe {n}",
                                  lambda s, n=n: (readings.probe(s, n) or {}).get("temp"), probe=n),
                TemperatureSensor(coordinator, device, f"probe_{n}_target", f"Probe {n} Target",
                                  lambda s, n=n: (readings.probe(s, n) or {}).get("trgt"), probe=n, setpoint=True),
            ]
        entities += [
            SignalSensor(coordinator, device),
            FirmwareSensor(coordinator, device),
            ErrorSensor(coordinator, device),
            FireHealthSensor(coordinator, device),
            *(CookSessionSensor(coordinator, device, n) for n in PROBES),
        ]
    async_add_entities(entities)


class MasterbuiltSensor(MasterbuiltEntity, SensorEntity):
    """A Masterbuilt sensor."""


class TemperatureSensor(MasterbuiltSensor):
    """A temperature, in the unit the grill displays.

    Setpoints get no state class, so Home Assistant keeps no long-term
    statistics for numbers someone typed in. A probe sensor is unavailable
    while that probe is unplugged.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE

    def __init__(self, coordinator, device, key, name, value_fn, probe: int | None = None, setpoint: bool = False):
        super().__init__(coordinator, device, key, name)
        self._value_fn = value_fn
        self._probe = probe
        self._attr_state_class = None if setpoint else SensorStateClass.MEASUREMENT

    def _update_from_state(self, state: dict[str, Any]) -> None:
        self._attr_native_unit_of_measurement = temperature_unit(state)
        self._attr_native_value = self._value_fn(state)
        if self._probe is not None:
            self._attr_available = readings.probe(state, self._probe) is not None


class HeatIntensitySensor(MasterbuiltSensor):
    """Fan output of the active heat source, as the grill reports it."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:fan"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "heat_intensity", "Heat Intensity")

    def _update_from_state(self, state: dict[str, Any]) -> None:
        self._attr_native_value = readings.heat_source(state)[1].get("intensity")


class SignalSensor(MasterbuiltSensor):
    """Wi-Fi signal strength. Off by default: it changes constantly and fills the recorder."""

    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "rssi", "WiFi Signal")

    def _update_from_state(self, state: dict[str, Any]) -> None:
        self._attr_native_value = state.get("RSSI")


class FirmwareSensor(MasterbuiltSensor):
    """Controller firmware version."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:chip"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "firmware", "Firmware")

    def _update_from_state(self, state: dict[str, Any]) -> None:
        self._attr_native_value = state.get("vers")


class ErrorSensor(MasterbuiltSensor):
    """The controller's active error codes as text ("OK" or "Err 4: Charcoal failed to ignite")."""

    _attr_icon = "mdi:alert-circle-outline"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "errors", "Error")

    def _update_from_state(self, state: dict[str, Any]) -> None:
        codes = readings.active_errors(state)
        self._attr_native_value = readings.describe_errors(codes)
        self._attr_extra_state_attributes = {"codes": codes, "raw": state.get("errors")}


class FireHealthSensor(MasterbuiltSensor):
    """How well the fire keeps up, from fan intensity against temperature.

    Catches low fuel, a dying fire, ash buildup, wet wood or blocked airflow:
    anything that makes the fan work hard while the chamber falls behind.

    - Healthy: at or above target, or the fan is not working hard
    - Check Fire: fan high, chamber a little below target
    - Struggling: fan high, chamber well below target and falling
    - Failing: fan at maximum, chamber far below target and falling fast
    - Idle: grill off, or no heat source active
    Thresholds are in °F and scaled for a grill set to Celsius.
    """

    _attr_icon = "mdi:fire-alert"
    _WINDOW_SIZE = 30  # samples, ~2.5 min at the grill's ~5 s reports

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "fire_health", "Fire Health")
        self._history: deque[tuple[float, int, float]] = deque(maxlen=self._WINDOW_SIZE)
        self._attr_native_value = "Unknown"
        self._max_seen_intensity = 10  # learned: the grill's own maximum

    def _idle(self) -> None:
        self._attr_native_value = "Idle"
        self._attr_icon = "mdi:fire-off"
        self._attr_extra_state_attributes = {}
        self._history.clear()

    def _update_from_state(self, state: dict[str, Any]) -> None:
        _, active = readings.heat_source(state)
        if not state.get("pwrOn") or not state.get("engaged") or not active:
            self._idle()
            return

        intensity = active.get("intensity") or 0
        target = active.get("trgt") or 0
        self._max_seen_intensity = max(self._max_seen_intensity, intensity)
        self._history.append((time.time(), intensity, (state.get("mainTemp") or 0) - target))

        if len(self._history) < 10:  # ~50 s before a verdict means anything
            self._attr_native_value = "Healthy"
            self._attr_icon = "mdi:fire"
            return

        recent = list(self._history)
        half = len(recent) // 2
        avg_intensity = sum(s[1] for s in recent) / len(recent)
        avg_delta = sum(s[2] for s in recent) / len(recent)
        temp_trend = (sum(s[2] for s in recent[half:]) / (len(recent) - half)
                      - sum(s[2] for s in recent[:half]) / half)  # negative: falling further behind

        fah = readings.fahrenheit(state)
        high_intensity = avg_intensity >= self._max_seen_intensity * 0.7
        max_fan = avg_intensity >= self._max_seen_intensity * 0.9

        if max_fan and avg_delta < readings.degrees(-30, fah) and temp_trend < readings.degrees(-5, fah):
            self._attr_native_value, self._attr_icon = "Failing", "mdi:fire-alert"
        elif high_intensity and avg_delta < readings.degrees(-15, fah) and temp_trend < 0:
            self._attr_native_value, self._attr_icon = "Struggling", "mdi:fire-alert"
        elif high_intensity and avg_delta < readings.degrees(-5, fah):
            self._attr_native_value, self._attr_icon = "Check Fire", "mdi:fire"
        else:
            self._attr_native_value, self._attr_icon = "Healthy", "mdi:fire"

        self._attr_extra_state_attributes = {
            "avg_intensity": round(avg_intensity, 1),
            "temp_vs_target": round(avg_delta, 1),
            "temp_trend": round(temp_trend, 1),
            "max_intensity_seen": self._max_seen_intensity,
        }


class CookSessionSensor(MasterbuiltSensor):
    """One probe's cook, as a state machine with stall detection.

    - Idle: no target set (unavailable while the probe is unplugged)
    - Cooking: rising normally
    - Stalling: moved no more than 2 °F over the last 5 min
    - Approaching: within 10 °F of target
    - Done: target reached
    - Concern: chamber 40 °F or more below its setpoint (fire may be going out)
    Thresholds are in °F and scaled for a grill set to Celsius.
    """

    _HISTORY = 120  # samples, ~10 min at ~5 s
    _STALL_SPAN = 300  # s
    _STALL_RANGE_F = 2.0

    def __init__(self, coordinator, device, probe_num: int):
        super().__init__(coordinator, device, f"cook_session_{probe_num}", f"Probe {probe_num} Session")
        self._probe_num = probe_num
        self._temp_history: deque[tuple[float, float]] = deque(maxlen=self._HISTORY)
        self._attr_native_value = "Idle"
        self._attr_icon = "mdi:grill-outline"
        self._peak_temp: float = 0
        self._session_start: float | None = None

    def _reset(self) -> None:
        self._temp_history.clear()
        self._peak_temp = 0
        self._session_start = None

    def _update_from_state(self, state: dict[str, Any]) -> None:
        probe = readings.probe(state, self._probe_num)
        if probe is None:
            self._attr_native_value, self._attr_icon = "Idle", "mdi:grill-outline"
            self._attr_available = False
            self._reset()
            return

        temp = probe.get("temp") or 0
        target = probe.get("trgt") or 0
        fah = readings.fahrenheit(state)
        now = time.time()
        if self._session_start is None and target > 0:
            self._session_start = now
        self._temp_history.append((now, temp))
        self._peak_temp = max(self._peak_temp, temp)
        heat_target = readings.heat_target(state) or 0

        if target <= 0:
            status, icon = "Idle", "mdi:grill-outline"
        elif temp >= target:
            status, icon = "Done", "mdi:check-circle"
        elif heat_target > 0 and (state.get("mainTemp") or 0) < heat_target - readings.degrees(40, fah):
            status, icon = "Concern", "mdi:alert-circle"
        elif target - temp <= readings.degrees(10, fah):
            status, icon = "Approaching", "mdi:target"
        elif self._is_stalling(readings.degrees(self._STALL_RANGE_F, fah)):
            status, icon = "Stalling", "mdi:pause-circle"
        else:
            status, icon = "Cooking", "mdi:grill"
        self._attr_native_value, self._attr_icon = status, icon

        attrs: dict[str, Any] = {
            "probe_temp": temp,
            "probe_target": target,
            "degrees_remaining": max(0, target - temp),
            "peak_temp": self._peak_temp,
        }
        if self._session_start:
            elapsed = now - self._session_start
            attrs["session_minutes"] = round(elapsed / 60, 1)
            rate = self._recent_rate() if target > temp and elapsed > 60 else None
            if rate and rate > 0:
                attrs["est_minutes_remaining"] = round((target - temp) / rate)
        self._attr_extra_state_attributes = attrs

    def _window(self) -> list[tuple[float, float]]:
        cutoff = time.time() - self._STALL_SPAN
        return [(ts, t) for ts, t in self._temp_history if ts >= cutoff]

    def _is_stalling(self, max_range: float) -> bool:
        window = [t for _, t in self._window()]
        return len(window) >= 20 and max(window) - min(window) <= max_range

    def _recent_rate(self) -> float | None:
        """Degrees per minute over the last 5 min."""
        window = self._window()
        if len(window) < 10:
            return None
        minutes = (window[-1][0] - window[0][0]) / 60
        return (window[-1][1] - window[0][1]) / minutes if minutes > 0 else None
