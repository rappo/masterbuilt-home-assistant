"""Switch platform: grill power, and the door/lid sensor overrides."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MasterbuiltConfigEntry
from .entity import MasterbuiltEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MasterbuiltConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Masterbuilt switches."""
    coordinator = entry.runtime_data
    entities: list[SwitchEntity] = []
    for device in coordinator.devices.values():
        entities += [
            PowerSwitch(coordinator, device),
            SensorOverride(coordinator, device, "doorOpn", "Door Sensor Override", "mdi:door-closed-lock"),
            SensorOverride(coordinator, device, "lidOpn", "Lid Sensor Override", "mdi:lock-outline"),
        ]
    async_add_entities(entities)


class PowerSwitch(MasterbuiltEntity, SwitchEntity):
    """Turns the grill on or off, like the app's power button.

    The state always comes from the grill's report, never from the request:
    if the request cannot be sent, the switch says so instead of pretending.
    """

    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:power"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "power_switch", "Power")

    def _update_from_state(self, state: dict[str, Any]) -> None:
        self._attr_is_on = bool(state.get("pwrOn"))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_write({"pwrOn": True}, "power")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_write({"pwrOn": False}, "power")


class SensorOverride(MasterbuiltEntity, SwitchEntity):
    """Tells the controller a door or lid sensor reads closed, for a sensor that has failed.

    The door and lid switches are a safety interlock on a charcoal grill, so
    this is off by default (enable it under the entity's settings) and its
    state is read back from the shadow: on while the desired state holds the
    override, even across restarts. Turning it off clears the override.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, device, shadow_key: str, name: str, icon: str):
        super().__init__(coordinator, device, f"{shadow_key}_override", name)
        self._shadow_key = shadow_key
        self._attr_icon = icon

    def _update_from_state(self, state: dict[str, Any]) -> None:
        desired = self._coordinator.desired_state.get(self._thing_name, {})
        self._attr_is_on = desired.get(self._shadow_key) is False

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_write({self._shadow_key: False}, "the sensor override")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_write({self._shadow_key: None}, "the sensor override")
