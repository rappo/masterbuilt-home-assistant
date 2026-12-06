"""Unit tests for const.py's wrapped values and cognito_srp.py's timestamp."""

import ast
import unittest
from datetime import datetime, timedelta, timezone

from _load import PACKAGE, load

const = load("const")
srp = load("cognito_srp")

WRAPPED = ("COGNITO_APP_CLIENT_SECRET", "IOT_SERVICE_USERNAME", "IOT_SERVICE_PASSWORD", "CAS_CLIENT_CREDS")


class ConstTest(unittest.TestCase):
    def test_app_secrets_are_wrapped_in_the_source(self):
        tree = ast.parse((PACKAGE / "const.py").read_text())
        calls = {node.targets[0].id: node.value for node in tree.body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
        for name in WRAPPED:
            with self.subTest(name=name):
                value = calls[name]
                self.assertIsInstance(value, ast.Call)
                self.assertEqual(value.func.id, "_unwrap")

    def test_wrapped_values_decode(self):
        for name in WRAPPED:
            with self.subTest(name=name):
                self.assertTrue(getattr(const, name).isprintable())
                self.assertGreater(len(getattr(const, name)), 8)

    def test_unwrap_round_trip(self):
        self.assertEqual(const._unwrap("abc".encode()[::-1].hex()), "abc")


class ModelInfoTest(unittest.TestCase):
    def test_known_codes_name_the_grill(self):
        self.assertEqual(const.model_info("C:G:P26:1:D"), ("Masterbuilt", "Gravity Series 800"))
        self.assertEqual(const.model_info("C:G:018:1:D"), ("Kamado Joe", "Konnected Joe"))

    def test_unknown_or_missing_code_still_gives_a_name(self):
        self.assertEqual(const.model_info("X:Y:1:1:D"), ("Masterbuilt", "X:Y:1:1:D"))
        self.assertEqual(const.model_info(None), ("Masterbuilt", "Unknown model"))


class CognitoTimestampTest(unittest.TestCase):
    def test_format_cognito_expects(self):
        when = datetime(2026, 12, 6, 19, 3, 17, tzinfo=timezone.utc)
        self.assertEqual(srp.cognito_timestamp(when), "Sun Dec 6 19:03:17 UTC 2026")

    def test_day_is_not_zero_padded_and_time_is(self):
        when = datetime(2026, 1, 1, 4, 5, 6, tzinfo=timezone.utc)
        self.assertEqual(srp.cognito_timestamp(when), "Thu Jan 1 04:05:06 UTC 2026")

    def test_other_time_zones_are_converted_to_utc(self):
        eastern = timezone(timedelta(hours=-5))
        when = datetime(2026, 12, 6, 23, 30, 0, tzinfo=eastern)
        self.assertEqual(srp.cognito_timestamp(when), "Mon Dec 7 04:30:00 UTC 2026")


if __name__ == "__main__":
    unittest.main()
