"""Home Assistant tests (pytest + pytest-homeassistant-custom-component).

Run from the repo root: pytest tests/ha. The stdlib unit tests next door
(python3 -m unittest discover -s tests) need no Home Assistant install.
"""

import pytest
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ from this repo."""
    yield


@pytest.fixture(autouse=True)
def us_units(hass):
    """Display units as a US install does, so states read in the grill's own °F
    (the test default is metric, where HA converts every °F state to °C)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
