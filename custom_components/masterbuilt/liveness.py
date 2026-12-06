"""Connection and grill liveness for the Masterbuilt coordinator. No Home Assistant imports.

Two questions, answered separately:

- Is the grill on? Only the grill's own reports say so. Every shadow document
  (get/accepted and update/documents) carries `metadata.reported` timestamps;
  the newest one is when the grill last reported. A get/accepted answered while
  the grill is off still returns its last reported state, so the document
  arriving proves nothing about the grill.
- Is the broker connection alive? Any shadow response proves it. While the grill
  is on, its updates arrive every few seconds; while it is off, the heartbeat
  sends a shadow/get probe and expects an answer.

Before 2026-12-06 one timer answered both. A get/accepted with stale data marked
the grill available, so with the grill off its entities flapped between
off and unavailable every 3 min. On 2026-12-04 at 07:00 ET the probes stopped
being answered: the connection had died without an interrupt callback, nothing
reconnected, and HA missed the grill for 55 h until the integration was reloaded.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

STALENESS_TIMEOUT = 120   # s since the grill's newest report: it is off
PROBE_INTERVAL = 60       # s without any shadow message before sending a shadow/get
PROBE_TIMEOUT = 45        # s a probe may go unanswered before the connection counts as dead
RESUME_GRACE = 60         # s the SDK gets to resume an interrupted connection itself


@dataclass
class Shadow:
    """One parsed shadow message."""

    thing_name: str
    reported: dict[str, Any] | None   # None: an error document (get/rejected) or no state
    report_age: float | None          # s between the grill's newest report and the document
    desired: dict[str, Any] | None = None  # what was last asked of the grill (overrides live here)


def _timestamps(node: Any):
    if isinstance(node, dict):
        if set(node) == {"timestamp"} and isinstance(node["timestamp"], (int, float)):
            yield node["timestamp"]
            return
        for value in node.values():
            yield from _timestamps(value)
    elif isinstance(node, list):
        for value in node:
            yield from _timestamps(value)


def parse_shadow(topic: str, doc: dict[str, Any]) -> Shadow:
    """`$aws/things/{thing}/shadow/...` + its JSON document -> Shadow.

    get/accepted: {"state": {"reported": ...}, "metadata": {"reported": ...}, "timestamp": ...}
    update/documents: {"current": {"state": ..., "metadata": ...}, "previous": ..., "timestamp": ...}
    get/rejected: {"code": 404, "message": ...}
    (shapes seen from Smokey's shadow, 2026-12-06)
    """
    thing_name = topic.split("/")[2]
    body = doc.get("current", doc)
    state = body.get("state") or {}
    reported = state.get("reported")
    desired = state.get("desired") if isinstance(state.get("desired"), dict) else {}
    if not isinstance(reported, dict) or "code" in doc:
        return Shadow(thing_name, None, None)
    stamps = list(_timestamps((body.get("metadata") or {}).get("reported")))
    sent = doc.get("timestamp")
    age = max(0.0, sent - max(stamps)) if stamps and isinstance(sent, (int, float)) else None
    return Shadow(thing_name, reported, age, desired)


def grill_is_fresh(shadow: Shadow, topic: str) -> bool:
    """Whether this message shows the grill reporting now.

    Without metadata, a pushed update/documents still came from the grill; a
    get/accepted may be the last state from days ago, so it does not count.
    """
    if shadow.reported is None:
        return False
    if shadow.report_age is None:
        return topic.endswith("/update/documents")
    return shadow.report_age <= STALENESS_TIMEOUT


@dataclass
class Health:
    """What the coordinator knows, in time.monotonic() seconds."""

    connected: bool = False
    disconnected_since: float | None = None
    last_message: float | None = None           # any shadow response from the broker
    probe_sent: float | None = None             # a shadow/get not yet answered
    grill_reports: dict[str, float] = field(default_factory=dict)  # thing -> newest report

    def message(self, now: float, thing_name: str | None = None, report_age: float | None = None) -> None:
        """A shadow message arrived; with report_age, the grill reported report_age s before it."""
        self.last_message = now
        self.probe_sent = None
        if thing_name is not None and report_age is not None:
            seen = now - report_age
            self.grill_reports[thing_name] = max(seen, self.grill_reports.get(thing_name, seen))

    def connected_at(self, now: float) -> None:
        self.connected, self.disconnected_since, self.probe_sent = True, None, None

    def interrupted_at(self, now: float) -> None:
        if self.connected or self.disconnected_since is None:
            self.disconnected_since = now
        self.connected = False


def grill_online(health: Health, now: float) -> bool:
    return any(now - seen <= STALENESS_TIMEOUT for seen in health.grill_reports.values())


def heartbeat(health: Health, now: float) -> tuple[str | None, str]:
    """-> (action, reason). action is None, "probe" or "reconnect"."""
    if not health.connected:
        since = health.disconnected_since if health.disconnected_since is not None else now
        if now - since > RESUME_GRACE:
            return "reconnect", f"disconnected for {now - since:.0f}s and not resumed"
        return None, "waiting for the SDK to resume"
    if health.probe_sent is not None:
        if now - health.probe_sent > PROBE_TIMEOUT:
            return "reconnect", f"shadow/get unanswered for {now - health.probe_sent:.0f}s"
        return None, "probe outstanding"
    quiet = now - health.last_message if health.last_message is not None else None
    if quiet is None or quiet >= PROBE_INTERVAL:
        return "probe", "no shadow message " + (f"for {quiet:.0f}s" if quiet is not None else "yet")
    return None, "messages flowing"
