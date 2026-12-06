"""Masterbuilt MQTT coordinator — manages connection and shadow state."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from awscrt import mqtt
from awsiot import mqtt_connection_builder

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import liveness
from .const import DOMAIN, IOT_ENDPOINT

_LOGGER = logging.getLogger(__name__)

# Reconnection settings; the liveness timeouts live in liveness.py
_RECONNECT_BASE_DELAY = 5       # seconds
_RECONNECT_MAX_DELAY = 300      # 5 minutes
_HEARTBEAT_INTERVAL = 15        # seconds


class MasterbuiltCoordinator:
    """Manages MQTT connection and device shadow state for all grills."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        cert_info: dict,
        devices: list[dict],
    ) -> None:
        """Initialize the coordinator."""
        self.hass = hass
        # Signals are per config entry: one account's grill going quiet must
        # never touch another account's entities.
        self.signal_connection = f"{DOMAIN}_{entry_id}_connection"
        self._cert_info = cert_info
        self._devices = {d["thing_name"]: d for d in devices}
        self._connection: mqtt.Connection | None = None
        self._health = liveness.Health()
        self._shutting_down = False
        self._reconnect_task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._entities_available = False

        # Shadow state per device: {thing_name: {reported state dict}}
        self.device_state: dict[str, dict[str, Any]] = {
            d["thing_name"]: {} for d in devices
        }
        # Desired state per device: what was last asked of the grill
        self.desired_state: dict[str, dict[str, Any]] = {
            d["thing_name"]: {} for d in devices
        }

    def signal_update(self, thing_name: str) -> str:
        """Dispatcher signal carrying one grill's fresh reported state."""
        return f"{self.signal_connection}_{thing_name}"

    @property
    def connected(self) -> bool:
        """Return whether MQTT is connected."""
        return self._health.connected

    @property
    def entities_available(self) -> bool:
        """Return whether entities should report as available.

        True while the grill itself has reported within liveness.STALENESS_TIMEOUT.
        """
        return self._entities_available

    @property
    def devices(self) -> dict[str, dict]:
        """Return device info dict keyed by thing_name."""
        return self._devices

    async def async_connect(self) -> bool:
        """Connect to MQTT broker and subscribe to shadow topics.

        Returns True if connected, False if connection failed.
        Either way, starts background tasks to maintain the connection.
        """
        try:
            result = await self.hass.async_add_executor_job(self._connect)
        except Exception as err:
            _LOGGER.error("MQTT connect failed: %s", err)
            result = False

        # Always start the heartbeat monitor
        self._start_heartbeat()

        if not result:
            self._health.interrupted_at(time.monotonic())
            # Start reconnecting in the background
            _LOGGER.info("Will retry MQTT connection in background...")
            self._start_reconnect_loop()

        return result

    def _build_connection(self) -> mqtt.Connection:
        """Build the MQTT connection object."""
        device_id = self._cert_info["device_id"]

        return mqtt_connection_builder.mtls_from_path(
            endpoint=IOT_ENDPOINT,
            cert_filepath=self._cert_info["cert_path"],
            pri_key_filepath=self._cert_info["key_path"],
            ca_filepath=self._cert_info["ca_path"],
            client_id=device_id,
            clean_session=True,
            keep_alive_secs=30,
        )

    def _connect(self) -> bool:
        """Connect to MQTT (runs in executor)."""
        connection = self._build_connection()

        # Set up lifecycle callbacks
        connection.on_connection_interrupted = self._on_connection_interrupted
        connection.on_connection_resumed = self._on_connection_resumed

        connection.connect().result(timeout=15)
        self._connection = connection
        self._health.connected_at(time.monotonic())
        device_id = self._cert_info["device_id"]
        _LOGGER.info("MQTT connected as %s", device_id)

        time.sleep(1)

        # Subscribe to shadow topics for each device
        for thing_name in self._devices:
            self._subscribe_device(thing_name)

        # Request initial shadow for each device; its answer is the first proof of life
        self._probe()

        return True

    def _disconnect_existing(self) -> None:
        """Disconnect existing MQTT connection if any (runs in executor)."""
        connection, self._connection = self._connection, None
        self._health.interrupted_at(time.monotonic())
        if connection:
            try:
                connection.disconnect().result(timeout=5)
            except Exception as err:
                _LOGGER.debug("Disconnecting the old connection failed: %s", err)

    def _on_connection_interrupted(self, connection, error, **kwargs) -> None:
        """Handle MQTT connection loss (the SDK then tries to resume it)."""
        if connection is not self._connection or self._shutting_down:
            return  # a connection the reconnect loop already replaced
        self._health.interrupted_at(time.monotonic())
        _LOGGER.warning("MQTT connection interrupted: %s", error)

    def _on_connection_resumed(self, connection, return_code, session_present, **kwargs) -> None:
        """Handle MQTT connection restored."""
        if connection is not self._connection or self._shutting_down:
            return
        self._health.connected_at(time.monotonic())
        _LOGGER.info("MQTT connection resumed (session_present=%s)", session_present)

        if not session_present:
            # Clean session — need to re-subscribe to all topics
            _LOGGER.info("Re-subscribing to shadow topics after reconnect...")
            for thing_name in self._devices:
                try:
                    self._subscribe_device(thing_name)
                except Exception as err:
                    _LOGGER.error("Re-subscribe failed for %s: %s", thing_name[:16], err)
        self._probe()

    def _subscribe_device(self, thing_name: str) -> None:
        """Subscribe to shadow topics for a device."""
        topics = [
            f"$aws/things/{thing_name}/shadow/get/accepted",
            f"$aws/things/{thing_name}/shadow/get/rejected",
            f"$aws/things/{thing_name}/shadow/update/documents",
        ]

        for topic in topics:
            f, _ = self._connection.subscribe(
                topic=topic,
                qos=mqtt.QoS.AT_LEAST_ONCE,
                callback=self._on_shadow_message,
            )
            f.result(timeout=10)
            _LOGGER.debug("Subscribed: %s", topic)

    def _probe(self) -> None:
        """Request every device's shadow (runs in executor).

        The answer is how the heartbeat knows the broker connection is alive;
        a publish that fails or goes unanswered leads to a reconnect.
        """
        self._health.probe_sent = time.monotonic()
        for thing_name in self._devices:
            f, _ = self._connection.publish(
                topic=f"$aws/things/{thing_name}/shadow/get",
                payload="{}",
                qos=mqtt.QoS.AT_LEAST_ONCE,
            )
            f.result(timeout=10)

    def _on_shadow_message(self, topic: str, payload: bytes, **kwargs) -> None:
        """Handle incoming shadow messages (runs on an SDK thread)."""
        try:
            shadow = liveness.parse_shadow(topic, json.loads(payload))
        except Exception as err:
            _LOGGER.error("Shadow message error on %s: %s", topic, err)
            return
        self.hass.loop.call_soon_threadsafe(self._handle_shadow, topic, shadow)

    @callback
    def _handle_shadow(self, topic: str, shadow: liveness.Shadow) -> None:
        """Record the message, then publish the state only if the grill reported it recently."""
        now = time.monotonic()
        fresh = liveness.grill_is_fresh(shadow, topic)
        # A fresh push without metadata is the grill reporting right now
        age = (shadow.report_age or 0.0) if fresh else None
        self._health.message(now, shadow.thing_name, age)
        if shadow.reported is None:
            _LOGGER.debug("Shadow response without state on %s", topic)
            return
        self.device_state[shadow.thing_name] = shadow.reported
        if shadow.desired is not None:
            self.desired_state[shadow.thing_name] = shadow.desired
        if not fresh:
            _LOGGER.debug(
                "Shadow for %s is %ss old; grill is off",
                shadow.thing_name[:16],
                "?" if shadow.report_age is None else f"{shadow.report_age:.0f}",
            )
            return
        self._set_entities_available(True)
        async_dispatcher_send(self.hass, self.signal_update(shadow.thing_name), shadow.reported)

    def _set_entities_available(self, available: bool) -> None:
        """Update entity availability and dispatch signal."""
        if self._entities_available == available:
            return
        self._entities_available = available
        _LOGGER.info(
            "Entity availability changed: %s",
            "available" if available else "unavailable",
        )
        async_dispatcher_send(self.hass, self.signal_connection, available)

    def set_desired_state(self, thing_name: str, desired: dict[str, Any]) -> bool:
        """Publish desired state to control the grill."""
        if not self._health.connected or not self._connection:
            _LOGGER.error("Cannot set state: not connected")
            return False

        payload = json.dumps({"state": {"desired": desired}})

        try:
            f, _ = self._connection.publish(
                topic=f"$aws/things/{thing_name}/shadow/update",
                payload=payload,
                qos=mqtt.QoS.AT_LEAST_ONCE,
            )
            f.result(timeout=10)
            _LOGGER.info("Desired state set for %s: %s", thing_name[:16], payload[:100])
            return True
        except Exception as err:
            _LOGGER.error("Failed to set desired state: %s", err)
            return False

    # --- Background tasks ---

    def _start_heartbeat(self) -> None:
        """Start the heartbeat monitor that detects stale connections."""
        if self._heartbeat_task and not self._heartbeat_task.done():
            return
        self._heartbeat_task = self.hass.async_create_background_task(
            self._heartbeat_loop(),
            f"{DOMAIN}_heartbeat",
        )

    async def _heartbeat_loop(self) -> None:
        """Keep entity availability and the broker connection honest.

        Availability follows the grill's own reports (liveness.grill_online).
        The connection is checked separately: a shadow/get probe whenever no
        message has arrived for a while, and a reconnect when a probe goes
        unanswered, a publish fails, or an interrupted connection never resumes.
        One failed iteration is logged and the loop carries on: a heartbeat that
        died quietly is how this went 55 h without noticing (2026-12-04).
        """
        while not self._shutting_down:
            await asyncio.sleep(_HEARTBEAT_INTERVAL)
            if self._shutting_down:
                break
            try:
                await self._heartbeat_once()
            except Exception:
                _LOGGER.exception("Heartbeat check failed")

    async def _heartbeat_once(self) -> None:
        now = time.monotonic()
        self._set_entities_available(liveness.grill_online(self._health, now))
        if self._reconnect_task and not self._reconnect_task.done():
            return
        action, reason = liveness.heartbeat(self._health, now)
        if action == "probe":
            _LOGGER.debug("Probing the broker: %s", reason)
            try:
                await self.hass.async_add_executor_job(self._probe)
            except Exception as err:
                _LOGGER.warning("Shadow probe failed (%s); reconnecting", err)
                self._start_reconnect_loop()
        elif action == "reconnect":
            _LOGGER.warning("MQTT connection looks dead (%s); reconnecting", reason)
            self._start_reconnect_loop()

    def _start_reconnect_loop(self) -> None:
        """Start the reconnection background task if not already running."""
        if self._reconnect_task and not self._reconnect_task.done():
            return
        self._reconnect_task = self.hass.async_create_background_task(
            self._reconnect_loop(),
            f"{DOMAIN}_reconnect",
        )

    async def _reconnect_loop(self) -> None:
        """Repeatedly attempt to reconnect with exponential backoff."""
        delay = _RECONNECT_BASE_DELAY
        attempt = 0

        while not self._shutting_down:
            attempt += 1
            _LOGGER.info(
                "MQTT reconnect attempt %d (waiting %.0fs)...", attempt, delay
            )
            await asyncio.sleep(delay)

            if self._shutting_down:
                break

            try:
                # Tear down old connection and build a fresh one
                await self.hass.async_add_executor_job(self._disconnect_existing)
                success = await self.hass.async_add_executor_job(self._connect)
                if success:
                    # Availability follows once the grill's own reports arrive
                    _LOGGER.info("MQTT reconnected on attempt %d", attempt)
                    return  # Success — exit the loop
            except Exception as err:
                _LOGGER.warning("Reconnect attempt %d failed: %s", attempt, err)

            # Exponential backoff with cap
            delay = min(delay * 2, _RECONNECT_MAX_DELAY)

    async def async_disconnect(self) -> None:
        """Disconnect from MQTT."""
        self._shutting_down = True

        # Cancel background tasks
        for task in (self._heartbeat_task, self._reconnect_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self._connection:
            await self.hass.async_add_executor_job(self._disconnect_existing)
            _LOGGER.info("MQTT disconnected")
