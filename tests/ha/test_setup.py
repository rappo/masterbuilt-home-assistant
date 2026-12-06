"""Setup, entities and writes, with the cloud and MQTT replaced by mocks."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.masterbuilt.const import DOMAIN
from custom_components.masterbuilt.masterbuilt_api import MasterbuiltAuthError, MasterbuiltConnectionError

API = "custom_components.masterbuilt.MasterbuiltAPI"
COORD = "custom_components.masterbuilt.MasterbuiltCoordinator"
DEVICE = {"macAddress": "4248a1b2c3d4e5f6", "thing_name": "t1", "givenName": "Smokey", "model": "C:G:P26:1:D"}
CERT = {"key_path": "k", "cert_path": "c", "ca_path": "ca", "device_id": "d"}
REPORTED = {
    "pwrOn": True, "engaged": True, "fah": True, "mainTemp": 221, "doorOpn": False,
    "heat": {"t2": {"trgt": 225, "heating": True, "intensity": 40}},
    "probes": {"p1": {"temp": 199, "trgt": 203}},
    "errors": [0, 0, 0, 4, 0], "vers": "3.0.01", "RSSI": -60,
}


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="cook@example.com",
                            data={"email": "cook@example.com", "password": "pw"})
    entry.add_to_hass(hass)
    return entry


async def setup(hass, entry, devices=None, cert=None, get_devices_error=None):
    with patch(f"{API}.get_devices", return_value=devices or [DEVICE], side_effect=get_devices_error), \
         patch(f"{API}.ensure_certificate", return_value=cert or CERT), \
         patch(f"{COORD}.async_connect", AsyncMock(return_value=True)), \
         patch(f"{COORD}.async_disconnect", AsyncMock()):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def report(hass, entry, reported=REPORTED, desired=None):
    coordinator = entry.runtime_data
    coordinator.desired_state["t1"] = desired or {}
    coordinator.device_state["t1"] = reported
    coordinator._entities_available = True
    async_dispatcher_send(hass, coordinator.signal_update("t1"), reported)
    await hass.async_block_till_done()


async def test_unreachable_cloud_is_retried_not_fatal(hass, entry):
    await setup(hass, entry, get_devices_error=MasterbuiltConnectionError("down"))
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_rejected_password_starts_reauth(hass, entry):
    await setup(hass, entry, get_devices_error=MasterbuiltAuthError("no"))
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(f["context"]["source"] == "reauth" for f in hass.config_entries.flow.async_progress())


async def test_device_names_its_model(hass, entry):
    await setup(hass, entry)
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (device.manufacturer, device.model, device.model_id) == ("Masterbuilt", "Gravity Series 800", "C:G:P26:1:D")


async def test_entities_follow_the_report(hass, entry):
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.smokey_chamber_temperature").state == "unavailable"

    await report(hass, entry)
    temp = hass.states.get("sensor.smokey_chamber_temperature")
    assert (temp.state, temp.attributes["unit_of_measurement"]) == ("221", "°F")
    assert hass.states.get("binary_sensor.smokey_at_temperature").state == "on"          # 225 - 5
    assert hass.states.get("binary_sensor.smokey_probe_1_at_temperature").state == "on"  # 203 - 5
    assert hass.states.get("binary_sensor.smokey_probe_2_at_temperature").state == "unavailable"
    assert hass.states.get("sensor.smokey_error").state == "Err 4: Charcoal failed to ignite"
    assert hass.states.get("binary_sensor.smokey_problem").state == "on"
    assert hass.states.get("switch.smokey_power").state == "on"


async def test_celsius_grill_switches_units_both_ways(hass, entry):
    await setup(hass, entry)
    await report(hass, entry, {**REPORTED, "fah": False, "mainTemp": 105, "heat": {"t2": {"trgt": 107}}})
    # HA shows °F here (US units), so check what the entity itself reports
    temp = hass.states.get("sensor.smokey_chamber_temperature")
    assert float(temp.state) == pytest.approx(221, abs=1)                        # 105 °C
    number = hass.data["number"].get_entity("number.smokey_target_temperature")
    assert (number.native_unit_of_measurement, number.native_max_value) == ("°C", 371)
    await report(hass, entry)
    assert (number.native_unit_of_measurement, number.native_max_value) == ("°F", 700)
    assert hass.states.get("sensor.smokey_chamber_temperature").state == "221"


async def test_overrides_and_lid_are_off_by_default(hass, entry):
    await setup(hass, entry)
    registry = er.async_get(hass)
    for entity_id in ("switch.smokey_door_sensor_override", "switch.smokey_lid_sensor_override",
                      "binary_sensor.smokey_lid", "sensor.smokey_wifi_signal"):
        assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION, entity_id


async def test_failed_write_raises_and_state_stays_with_the_grill(hass, entry):
    await setup(hass, entry)
    await report(hass, entry)
    with patch.object(entry.runtime_data, "set_desired_state", return_value=False), \
            pytest.raises(HomeAssistantError):
        await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.smokey_power"}, blocking=True)
    assert hass.states.get("switch.smokey_power").state == "on"


async def test_write_sends_the_desired_change(hass, entry):
    await setup(hass, entry)
    await report(hass, entry)
    with patch.object(entry.runtime_data, "set_desired_state", return_value=True) as write:
        await hass.services.async_call("number", "set_value",
                                       {"entity_id": "number.smokey_target_temperature", "value": 250}, blocking=True)
    write.assert_called_once_with("t1", {"heat": {"t2": {"trgt": 250}}})


async def test_two_accounts_do_not_share_availability(hass, entry):
    await setup(hass, entry)
    other = MockConfigEntry(domain=DOMAIN, unique_id="b@example.com", data={"email": "b@example.com", "password": "pw"})
    other.add_to_hass(hass)
    await setup(hass, other, devices=[{"macAddress": "4248ffffffffffff", "thing_name": "t2", "givenName": "Other"}])
    await report(hass, entry)
    async_dispatcher_send(hass, other.runtime_data.signal_connection, False)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.smokey_chamber_temperature").state == "221"
