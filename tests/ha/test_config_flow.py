"""Config flow: sign-in outcomes and re-authentication."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.masterbuilt.const import DOMAIN
from custom_components.masterbuilt.masterbuilt_api import MasterbuiltAuthError, MasterbuiltConnectionError

FETCH = "custom_components.masterbuilt.config_flow.MasterbuiltAPI.fetch_devices"
USER = {"email": "Cook@Example.com", "password": "pw"}
DEVICE = {"macAddress": "4248a1b2c3d4e5f6", "thing_name": "t1", "givenName": "Grill"}


async def start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})


async def test_sign_in_creates_an_entry_per_account(hass):
    result = await start(hass)
    with patch(FETCH, return_value=[DEVICE]), patch(
            "custom_components.masterbuilt.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Masterbuilt (1 device)"
    assert result["result"].unique_id == "cook@example.com"


async def test_errors_are_told_apart(hass):
    cases = ((MasterbuiltAuthError("no"), "invalid_auth"),
             (MasterbuiltConnectionError("down"), "cannot_connect"),
             (RuntimeError("boom"), "unknown"))
    for i, (exc, key) in enumerate(cases):
        result = await start(hass)
        with patch(FETCH, side_effect=exc):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {**USER, "email": f"cook{i}@example.com"})
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": key}


async def test_account_without_grills_aborts(hass):
    result = await start(hass)
    with patch(FETCH, return_value=[]):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices"


async def test_reauth_stores_the_new_password(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="cook@example.com", data=dict(USER))
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with patch(FETCH, return_value=[DEVICE]), patch(
            "custom_components.masterbuilt.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "new"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"
