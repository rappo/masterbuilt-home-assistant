"""Number platform: grill and probe target temperatures."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MasterbuiltConfigEntry, readings
from .entity import MasterbuiltEntity, temperature_unit

# Ranges in °F, converted when the grill is set to Celsius
GRILL_RANGE_F = (150, 700)
PROBE_RANGE_F = (100, 400)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MasterbuiltConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt target-temperature controls."""
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = []
    for device in coordinator.devices.values():
        entities.append(GrillTarget(coordinator, device))
        entities += [ProbeTarget(coordinator, device, n) for n in range(1, 5)]
    async_add_entities(entities)


class TargetNumber(MasterbuiltEntity, NumberEntity):
    """A target temperature. The shown value always comes from the grill's report."""

    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_mode = NumberMode.BOX
    _range_f: tuple[int, int]

    def _set_unit(self, state: dict[str, Any]) -> None:
        fah = readings.fahrenheit(state)
        self._attr_native_unit_of_measurement = temperature_unit(state)
        self._attr_native_min_value = readings.to_unit(self._range_f[0], fah)
        self._attr_native_max_value = readings.to_unit(self._range_f[1], fah)


class GrillTarget(TargetNumber):
    """Chamber setpoint."""

    _attr_icon = "mdi:thermometer"
    _attr_native_step = 5
    _range_f = GRILL_RANGE_F

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "heat_target_control", "Target Temperature")
        self._heat_key = "t2"

    def _update_from_state(self, state: dict[str, Any]) -> None:
        self._set_unit(state)
        key, source = readings.heat_source(state)
        if key:
            self._heat_key = key
        self._attr_native_value = source.get("trgt")
        # The grill's own limits win where it reports them
        if source.get("min"):
            self._attr_native_min_value = source["min"]
        if source.get("max"):
            self._attr_native_max_value = source["max"]

    async def async_set_native_value(self, value: float) -> None:
        await self._async_write({"heat": {self._heat_key: {"trgt": int(value)}}}, "the grill target")


class ProbeTarget(TargetNumber):
    """One probe's target; unavailable while that probe is unplugged."""

    _attr_icon = "mdi:thermometer-probe"
    _attr_native_step = 1
    _range_f = PROBE_RANGE_F

    def __init__(self, coordinator, device, probe_num: int):
        super().__init__(coordinator, device, f"probe_{probe_num}_target_control", f"Probe {probe_num} Target")
        self._probe_num = probe_num

    def _update_from_state(self, state: dict[str, Any]) -> None:
        self._set_unit(state)
        probe = readings.probe(state, self._probe_num)
        self._attr_available = probe is not None
        self._attr_native_value = probe.get("trgt") if probe else None

    async def async_set_native_value(self, value: float) -> None:
        await self._async_write({"probes": {f"p{self._probe_num}": {"trgt": int(value)}}},
                                f"the probe {self._probe_num} target")
