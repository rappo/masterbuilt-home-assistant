"""Binary sensor platform: power, fire, doors, at-temperature, and problems."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MasterbuiltConfigEntry, readings
from .entity import MasterbuiltEntity

ValueFn = Callable[[dict[str, Any]], bool | None]


def _field(key: str) -> ValueFn:
    """A reported boolean; None (unavailable) when this grill does not report it."""
    return lambda state: bool(state[key]) if key in state else None


def _heating(state: dict[str, Any]) -> bool:
    return any(isinstance(v, dict) and v.get("heating") for v in (state.get("heat") or {}).values())


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MasterbuiltConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt binary sensors."""
    coordinator = entry.runtime_data
    entities: list[MasterbuiltBinarySensor] = []
    for device in coordinator.devices.values():
        entities += [
            MasterbuiltBinarySensor(coordinator, device, "pwrOn", "Power", _field("pwrOn"),
                                    BinarySensorDeviceClass.POWER, "mdi:power"),
            MasterbuiltBinarySensor(coordinator, device, "engaged", "Cooking", _field("engaged"),
                                    BinarySensorDeviceClass.RUNNING, "mdi:fire"),
            MasterbuiltBinarySensor(coordinator, device, "heating", "Heating", _heating,
                                    BinarySensorDeviceClass.HEAT, "mdi:fire-circle"),
            MasterbuiltBinarySensor(coordinator, device, "doorOpn", "Door", _field("doorOpn"),
                                    BinarySensorDeviceClass.DOOR),
            # Off by default: the Gravity 800 never reports a lid (none in 35,157 readings)
            MasterbuiltBinarySensor(coordinator, device, "lidOpn", "Lid", _field("lidOpn"),
                                    BinarySensorDeviceClass.OPENING, enabled_default=False),
            MasterbuiltBinarySensor(coordinator, device, "at_temperature", "At Temperature",
                                    readings.grill_at_temperature, icon="mdi:thermometer-check"),
            *(MasterbuiltBinarySensor(coordinator, device, f"probe_{n}_at_temperature",
                                      f"Probe {n} At Temperature",
                                      lambda s, n=n: readings.probe_at_temperature(s, n),
                                      icon="mdi:thermometer-check")
              for n in range(1, 5)),
            MasterbuiltBinarySensor(coordinator, device, "problem", "Problem",
                                    lambda s: bool(readings.active_errors(s)), BinarySensorDeviceClass.PROBLEM),
        ]
    async_add_entities(entities)


class MasterbuiltBinarySensor(MasterbuiltEntity, BinarySensorEntity):
    """A binary sensor computed from the shadow; value_fn returning None makes it unavailable."""

    def __init__(
        self,
        coordinator,
        device: dict[str, Any],
        key: str,
        name: str,
        value_fn: ValueFn,
        device_class: BinarySensorDeviceClass | None = None,
        icon: str | None = None,
        enabled_default: bool = True,
    ) -> None:
        super().__init__(coordinator, device, key, name)
        self._value_fn = value_fn
        self._attr_device_class = device_class
        self._attr_icon = icon
        self._attr_entity_registry_enabled_default = enabled_default

    def _update_from_state(self, state: dict[str, Any]) -> None:
        value = self._value_fn(state)
        self._attr_is_on = value
        self._attr_available = value is not None
