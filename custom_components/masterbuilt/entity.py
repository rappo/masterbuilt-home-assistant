"""Base entity: device info, coordinator signals, availability, and shadow writes."""

from __future__ import annotations

from typing import Any

from homeassistant.const import UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from . import readings
from .const import DOMAIN, model_info
from .coordinator import MasterbuiltCoordinator


class MasterbuiltEntity(Entity):
    """An entity fed by one grill's shadow.

    Available while the grill itself reports (the coordinator decides that);
    subclasses read values in _update_from_state and may mark themselves
    unavailable there, e.g. an unplugged probe.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: MasterbuiltCoordinator, device: dict[str, Any], unique_key: str, name: str) -> None:
        self._coordinator = coordinator
        self._thing_name: str = device["thing_name"]
        self._attr_name = name
        # unique_key keeps the IDs earlier versions created, so entity IDs and history survive upgrades
        self._attr_unique_id = f"{device['macAddress']}_{unique_key}"
        manufacturer, model = model_info(device.get("model"))
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device["macAddress"])},
            name=device.get("givenName") or "Masterbuilt grill",
            manufacturer=manufacturer,
            model=model,
            model_id=device.get("model"),
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self._coordinator.signal_update(self._thing_name), self._handle_update))
        self.async_on_remove(async_dispatcher_connect(
            self.hass, self._coordinator.signal_connection, self._handle_connection))
        state = self._coordinator.device_state.get(self._thing_name)
        if self._coordinator.entities_available and state:
            self._apply(state)
        else:
            self._attr_available = False

    @callback
    def _handle_connection(self, available: bool) -> None:
        # Becoming available waits for the grill's next report (_handle_update)
        if not available:
            self._attr_available = False
            self.async_write_ha_state()

    @callback
    def _handle_update(self, state: dict[str, Any]) -> None:
        self._apply(state)
        self.async_write_ha_state()

    def _apply(self, state: dict[str, Any]) -> None:
        self._attr_available = True
        self._update_from_state(state)

    def _update_from_state(self, state: dict[str, Any]) -> None:
        raise NotImplementedError

    async def _async_write(self, desired: dict[str, Any], what: str) -> None:
        """Ask the grill for a change; raise so the UI shows it when it cannot be sent."""
        ok = await self.hass.async_add_executor_job(
            self._coordinator.set_desired_state, self._thing_name, desired)
        if not ok:
            raise HomeAssistantError(f"Could not reach the grill; {what} was not changed")


def temperature_unit(state: dict[str, Any]) -> str:
    """The unit the grill displays, both ways (it reports fah=false for Celsius)."""
    return UnitOfTemperature.FAHRENHEIT if readings.fahrenheit(state) else UnitOfTemperature.CELSIUS
