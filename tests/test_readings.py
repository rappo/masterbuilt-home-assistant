"""Unit tests for custom_components/masterbuilt/readings.py (stdlib only)."""

import importlib.util
import sys
import unittest
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "readings", Path(__file__).parents[1] / "custom_components/masterbuilt/readings.py")
rd = importlib.util.module_from_spec(_SPEC)
sys.modules["readings"] = rd
_SPEC.loader.exec_module(rd)


def shadow(**over):
    """A reported shadow shaped like Smokey's (Gravity 800) mid-cook, 2026-12-06."""
    base = {
        "pwrOn": True, "fah": True, "mainTemp": 221,
        "heat": {"t2": {"trgt": 225, "heating": True, "intensity": 40}},
        "probes": {"p1": {"temp": 150, "trgt": 203}, "p2": {"temp": 199, "trgt": 203}},
        "errors": [0, 0, 0, 0, 0],
    }
    base.update(over)
    return base


class AtTemperatureTest(unittest.TestCase):
    def test_grill_within_the_app_margin_is_at_temperature(self):
        self.assertTrue(rd.grill_at_temperature(shadow(mainTemp=220)))   # 225 - 5
        self.assertFalse(rd.grill_at_temperature(shadow(mainTemp=219)))

    def test_celsius_grill_uses_the_celsius_margin(self):
        s = shadow(fah=False, mainTemp=104, heat={"t2": {"trgt": 107}})
        self.assertTrue(rd.grill_at_temperature(s))                     # 107 - 3
        self.assertFalse(rd.grill_at_temperature({**s, "mainTemp": 103}))

    def test_grill_off_is_never_at_temperature(self):
        self.assertFalse(rd.grill_at_temperature(shadow(pwrOn=False, mainTemp=300)))

    def test_no_setpoint_is_not_at_temperature(self):
        self.assertFalse(rd.grill_at_temperature(shadow(heat={"t2": {"trgt": 0}})))

    def test_other_heat_sources_count_when_t2_has_no_target(self):
        self.assertEqual(rd.heat_target({"heat": {"t2": {"trgt": 0}, "t1": {"trgt": 400}}}), 400)

    def test_probe_at_temperature_uses_the_same_margin(self):
        self.assertFalse(rd.probe_at_temperature(shadow(), 1))
        self.assertTrue(rd.probe_at_temperature(shadow(), 2))           # 203 - 5 = 198

    def test_unplugged_probe_is_unknown_not_false(self):
        self.assertIsNone(rd.probe_at_temperature(shadow(), 3))

    def test_probe_without_target_is_false(self):
        self.assertFalse(rd.probe_at_temperature(shadow(probes={"p1": {"temp": 180, "trgt": 0}}), 1))


class ErrorsTest(unittest.TestCase):
    def test_slot_values_are_the_codes(self):
        # Both seen in this grill's history: Err 4 (7 times), Err 2 (once).
        self.assertEqual(rd.active_errors(shadow(errors=[0, 0, 0, 4, 0])), [4])
        self.assertEqual(rd.active_errors(shadow(errors=[0, 2, 0, 0, 0])), [2])

    def test_no_errors_reads_ok(self):
        self.assertEqual(rd.describe_errors(rd.active_errors(shadow())), "OK")

    def test_every_documented_code_has_a_meaning(self):
        for code in range(1, 6):
            self.assertNotIn("unknown", rd.describe_errors([code]))

    def test_known_and_unknown_codes_are_both_shown(self):
        self.assertEqual(rd.describe_errors([4, 9]),
                         "Err 4: Charcoal failed to ignite; Err 9: unknown code")

    def test_missing_or_malformed_errors_are_ok(self):
        self.assertEqual(rd.active_errors({}), [])
        self.assertEqual(rd.active_errors({"errors": None}), [])
        self.assertEqual(rd.active_errors({"errors": "4"}), [])


if __name__ == "__main__":
    unittest.main()
