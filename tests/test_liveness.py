"""Unit tests for custom_components/masterbuilt/liveness.py (stdlib only: python3 -m unittest)."""

import importlib.util
import sys
import unittest
from pathlib import Path

# Loaded by path: importing the package would pull in Home Assistant.
_SPEC = importlib.util.spec_from_file_location(
    "liveness", Path(__file__).parents[1] / "custom_components/masterbuilt/liveness.py")
lv = importlib.util.module_from_spec(_SPEC)
sys.modules["liveness"] = lv  # dataclasses resolve annotations through it
_SPEC.loader.exec_module(lv)

THING = "0123456789abcdef0123456789abcdef"
GET = f"$aws/things/{THING}/shadow/get/accepted"
DOCS = f"$aws/things/{THING}/shadow/update/documents"
REJECTED = f"$aws/things/{THING}/shadow/get/rejected"
SENT = 1_765_050_000


def shadow_doc(newest_report_age, oldest_report_age=43_000_000):
    """Shape of Smokey's get/accepted, 2026-12-06: per-field stamps, nested in dicts and lists."""
    return {
        "state": {"reported": {"pwrOn": 1, "mainTemp": 221, "probes": [{"temp": 150}], "heat": {"set": 225}}},
        "metadata": {"reported": {
            "pwrOn": {"timestamp": SENT - oldest_report_age},
            "mainTemp": {"timestamp": SENT - newest_report_age},
            "probes": [{"temp": {"timestamp": SENT - newest_report_age - 20}}],
            "heat": {"set": {"timestamp": SENT - 500}},
        }},
        "version": 41, "timestamp": SENT,
    }


class ParseShadowTest(unittest.TestCase):
    def test_report_age_is_the_newest_field_stamp(self):
        s = lv.parse_shadow(GET, shadow_doc(7))
        self.assertEqual(s.thing_name, THING)
        self.assertEqual(s.report_age, 7)
        self.assertEqual(s.reported["mainTemp"], 221)

    def test_update_documents_read_from_current(self):
        doc = {"previous": shadow_doc(900), "current": shadow_doc(1), "timestamp": SENT}
        del doc["current"]["timestamp"]
        self.assertEqual(lv.parse_shadow(DOCS, doc).report_age, 1)

    def test_rejected_has_no_state(self):
        s = lv.parse_shadow(REJECTED, {"code": 404, "message": "No shadow exists", "timestamp": SENT})
        self.assertIsNone(s.reported)

    def test_missing_metadata_gives_no_age(self):
        doc = shadow_doc(1)
        del doc["metadata"]
        self.assertIsNone(lv.parse_shadow(GET, doc).report_age)


class GrillIsFreshTest(unittest.TestCase):
    def test_get_answered_while_grill_is_off_is_stale(self):
        # The 2026-12-04 flapping: this used to mark the grill available.
        s = lv.parse_shadow(GET, shadow_doc(3 * 3600))
        self.assertFalse(lv.grill_is_fresh(s, GET))

    def test_recent_report_is_fresh(self):
        self.assertTrue(lv.grill_is_fresh(lv.parse_shadow(GET, shadow_doc(7)), GET))

    def test_without_metadata_only_a_push_counts(self):
        doc = shadow_doc(1)
        del doc["metadata"]
        self.assertFalse(lv.grill_is_fresh(lv.parse_shadow(GET, doc), GET))
        self.assertTrue(lv.grill_is_fresh(lv.parse_shadow(DOCS, {"current": doc}), DOCS))


def connected(now=0.0):
    h = lv.Health()
    h.connected_at(now)
    return h


class HeartbeatTest(unittest.TestCase):
    def test_grill_off_but_broker_answering_never_reconnects(self):
        h, now = connected(), 0.0
        for _ in range(200):  # 50 min of 15 s heartbeats
            now += 15
            action, _ = lv.heartbeat(h, now)
            self.assertNotEqual(action, "reconnect")
            if action == "probe":
                h.probe_sent = now
                h.message(now + 0.3, THING, None)  # answered, but with stale data
        self.assertFalse(lv.grill_online(h, now))

    def test_unanswered_probe_reconnects(self):
        # 2026-12-04: connected as far as the SDK knew, probes no longer answered.
        h = connected()
        h.message(0.0)
        self.assertEqual(lv.heartbeat(h, lv.PROBE_INTERVAL)[0], "probe")
        h.probe_sent = lv.PROBE_INTERVAL
        self.assertIsNone(lv.heartbeat(h, lv.PROBE_INTERVAL + 15)[0])
        action, reason = lv.heartbeat(h, lv.PROBE_INTERVAL + lv.PROBE_TIMEOUT + 1)
        self.assertEqual(action, "reconnect")
        self.assertIn("unanswered", reason)

    def test_interrupted_and_never_resumed_reconnects(self):
        # The old loop skipped this case forever.
        h = connected()
        h.interrupted_at(100.0)
        self.assertIsNone(lv.heartbeat(h, 100.0 + lv.RESUME_GRACE)[0])
        self.assertEqual(lv.heartbeat(h, 100.0 + lv.RESUME_GRACE + 1)[0], "reconnect")

    def test_repeated_interrupts_keep_the_first_time(self):
        h = connected()
        h.interrupted_at(100.0)
        h.interrupted_at(150.0)
        self.assertEqual(h.disconnected_since, 100.0)

    def test_resume_clears_the_outage(self):
        h = connected()
        h.interrupted_at(100.0)
        h.connected_at(120.0)
        self.assertNotEqual(lv.heartbeat(h, 500.0)[0], "reconnect")

    def test_no_probes_while_the_grill_streams(self):
        h, now = connected(), 0.0
        for _ in range(100):
            now += 6
            h.message(now, THING, 0.5)
            self.assertIsNone(lv.heartbeat(h, now)[0])
        self.assertTrue(lv.grill_online(h, now))

    def test_grill_goes_offline_after_the_staleness_timeout(self):
        h = connected()
        h.message(10.0, THING, 2.0)
        self.assertTrue(lv.grill_online(h, 8.0 + lv.STALENESS_TIMEOUT))
        self.assertFalse(lv.grill_online(h, 9.0 + lv.STALENESS_TIMEOUT))

    def test_an_older_report_never_moves_the_grill_back_in_time(self):
        h = connected()
        h.message(100.0, THING, 1.0)
        h.message(101.0, THING, 300.0)
        self.assertEqual(h.grill_reports[THING], 99.0)


if __name__ == "__main__":
    unittest.main()
