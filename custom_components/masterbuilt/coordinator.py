"""Masterbuilt MQTT coordinator — manages connection and shadow state."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

import requests
from awscrt import mqtt
from awsiot import mqtt_connection_builder

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DOMAIN, IOT_ENDPOINT

_LOGGER = logging.getLogger(__name__)

SIGNAL_DEVICE_UPDATE = f"{DOMAIN}_device_update"
SIGNAL_CONNECTION_STATE = f"{DOMAIN}_connection_state"

# Reconnection settings
_RECONNECT_BASE_DELAY = 5       # seconds
_RECONNECT_MAX_DELAY = 300      # 5 minutes
_STALENESS_TIMEOUT = 120        # 2 minutes without a message = stale
_HEARTBEAT_INTERVAL = 30        # check every 30 seconds


class MasterbuiltCoordinator:
    """Manages MQTT connection and device shadow state for all grills."""

    def __init__(
        self,
        hass: HomeAssistant,
        cert_info: dict,
        devices: list[dict],
    ) -> None:
        """Initialize the coordinator."""
        self.hass = hass
        self._cert_info = cert_info
        self._devices = {d["thing_name"]: d for d in devices}
        self._connection: mqtt.Connection | None = None
        self._connected = False
        self._shutting_down = False
        self._reconnect_task: asyncio.Task | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._last_message_time: float = 0.0
        self._entities_available = False

        # Shadow state per device: {thing_name: {reported state dict}}
        self.device_state: dict[str, dict[str, Any]] = {
            d["thing_name"]: {} for d in devices
        }

    @property
    def connected(self) -> bool:
        """Return whether MQTT is connected."""
        return self._connected

    @property
    def entities_available(self) -> bool:
        """Return whether entities should report as available.

        True only when connected AND we've received at least one message recently.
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
            if result:
                self._set_entities_available(True)
        except Exception as err:
            _LOGGER.error("MQTT connect failed: %s", err)
            result = False

        # Always start the heartbeat monitor
        self._start_heartbeat()

        if not result:
            # Start reconnecting in the background
            _LOGGER.info("Will retry MQTT connection in background...")
            self._start_reconnect_loop()

        return result

    def _build_connection(self) -> mqtt.Connection:
        """Build the MQTT connection object."""
        cert_dir = Path(self._cert_info["cert_path"]).parent
        ca_file = cert_dir / "AmazonRootCA1.pem"
        if not ca_file.exists():
            resp = requests.get(
                "https://www.amazontrust.com/repository/AmazonRootCA1.pem",
                timeout=10,
            )
            ca_file.write_text(resp.text)

        device_id = self._cert_info["device_id"]

        return mqtt_connection_builder.mtls_from_path(
            endpoint=IOT_ENDPOINT,
            cert_filepath=self._cert_info["cert_path"],
            pri_key_filepath=self._cert_info["key_path"],
            ca_filepath=str(ca_file),
            client_id=device_id,
            clean_session=True,
            keep_alive_secs=30,
        )

    def _connect(self) -> bool:
        """Connect to MQTT (runs in executor)."""
        self._connection = self._build_connection()

        # Set up lifecycle callbacks
        self._connection.on_connection_interrupted = self._on_connection_interrupted
        self._connection.on_connection_resumed = self._on_connection_resumed

        self._connection.connect().result(timeout=15)
        self._connected = True
        self._last_message_time = time.monotonic()
        device_id = self._cert_info["device_id"]
        _LOGGER.info("MQTT connected as %s", device_id)

        time.sleep(1)

        # Subscribe to shadow topics for each device
        for thing_name in self._devices:
            self._subscribe_device(thing_name)

        # Request initial shadow for each device
        for thing_name in self._devices:
            self._request_shadow(thing_name)

        return True

    def _disconnect_existing(self) -> None:
        """Disconnect existing MQTT connection if any (runs in executor)."""
        if self._connection:
            try:
                self._connection.disconnect().result(timeout=5)
            except Exception:
                pass
            self._connection = None
            self._connected = False

    def _on_connection_interrupted(self, connection, error, **kwargs) -> None:
        """Handle MQTT connection loss."""
        was_connected = self._connected
        self._connected = False
        if self._shutting_down:
            return
        _LOGGER.warning("MQTT connection interrupted: %s", error)

        if was_connected:
            # Mark entities unavailable immediately
            self.hass.loop.call_soon_threadsafe(
                self._set_entities_available, False
            )

    def _on_connection_resumed(self, connection, return_code, session_present, **kwargs) -> None:
        """Handle MQTT connection restored."""
        self._connected = True
        self._last_message_time = time.monotonic()
        _LOGGER.info("MQTT connection resumed (session_present=%s)", session_present)

        if not session_present:
            # Clean session — need to re-subscribe to all topics
            _LOGGER.info("Re-subscribing to shadow topics after reconnect...")
            for thing_name in self._devices:
                try:
                    self._subscribe_device(thing_name)
                    self._request_shadow(thing_name)
                except Exception as err:
                    _LOGGER.error("Re-subscribe failed for %s: %s", thing_name[:16], err)

    def _subscribe_device(self, thing_name: str) -> None:
        """Subscribe to shadow topics for a device."""
        topics = [
            f"$aws/things/{thing_name}/shadow/get/accepted",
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

    def _request_shadow(self, thing_name: str) -> None:
        """Request current shadow state for a device."""
        f, _ = self._connection.publish(
            topic=f"$aws/things/{thing_name}/shadow/get",
            payload="{}",
            qos=mqtt.QoS.AT_LEAST_ONCE,
        )
        f.result(timeout=10)

    def _on_shadow_message(self, topic: str, payload: bytes, **kwargs) -> None:
        """Handle incoming shadow messages."""
        try:
            data = json.loads(payload)

            # Extract thing_name from topic
            # Format: $aws/things/{thingName}/shadow/...
            parts = topic.split("/")
            thing_name = parts[2]

            # Handle different topic payload formats:
            # get/accepted: {"state": {"reported": {...}}}
            # update/documents: {"current": {"state": {"reported": {...}}}}
            if "current" in data:
                # update/documents format
                reported = data["current"].get("state", {}).get("reported", {})
            else:
                # get/accepted format
                state = data.get("state", data)
                reported = state.get("reported", state)

            if not isinstance(reported, dict) or "code" in reported:
                return

            # Update timestamps
            self._last_message_time = time.monotonic()

            # Update stored state
            self.device_state[thing_name] = reported

            # Mark entities available now that we have fresh data
            if not self._entities_available:
                self.hass.loop.call_soon_threadsafe(
                    self._set_entities_available, True
                )

            # Dispatch update to HA (thread-safe)
            self.hass.loop.call_soon_threadsafe(
                async_dispatcher_send,
                self.hass,
                f"{SIGNAL_DEVICE_UPDATE}_{thing_name}",
                reported,
            )

        except Exception as err:
            _LOGGER.error("Shadow message error: %s", err)

    def _set_entities_available(self, available: bool) -> None:
        """Update entity availability and dispatch signal."""
        if self._entities_available == available:
            return
        self._entities_available = available
        _LOGGER.info(
            "Entity availability changed: %s",
            "available" if available else "unavailable",
        )
        async_dispatcher_send(
            self.hass,
            SIGNAL_CONNECTION_STATE,
            available,
        )

    def set_desired_state(self, thing_name: str, desired: dict[str, Any]) -> bool:
        """Publish desired state to control the grill."""
        if not self._connected or not self._connection:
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
        """Periodically check if we're still receiving MQTT messages.

        Two distinct cases:
        1. Connected to broker but grill is off (no shadow updates) — just mark
           entities unavailable. The subscription is still active, so when the
           grill comes back, we'll get the update instantly. No reconnect needed.
        2. Broker connection is dead — mark unavailable AND trigger reconnect.
        """
        while not self._shutting_down:
            await asyncio.sleep(_HEARTBEAT_INTERVAL)

            if self._shutting_down:
                break

            if not self._entities_available and self._connected:
                # Already marked unavailable but broker is connected —
                # periodically re-request shadows in case we missed an update
                try:
                    for thing_name in self._devices:
                        await self.hass.async_add_executor_job(
                            self._request_shadow, thing_name
                        )
                except Exception:
                    pass
                continue

            if not self._entities_available:
                # Already unavailable and disconnected — reconnect loop handles it
                continue

            # Check if data is stale
            if self._last_message_time > 0:
                age = time.monotonic() - self._last_message_time
                if age > _STALENESS_TIMEOUT:
                    if self._connected:
                        # Broker connection alive, grill just isn't sending data
                        _LOGGER.info(
                            "No shadow updates for %.0fs — grill appears offline. "
                            "Marking entities unavailable (broker connection OK).",
                            age,
                        )
                        self._set_entities_available(False)
                        # No reconnect — subscription is active, we'll get
                        # updates as soon as the grill powers back on
                    else:
                        # Broker connection itself is dead
                        _LOGGER.warning(
                            "No MQTT messages for %.0fs and connection is down — "
                            "triggering reconnect.",
                            age,
                        )
                        self._set_entities_available(False)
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
                    _LOGGER.info("MQTT reconnected on attempt %d", attempt)
                    self._set_entities_available(True)
                    return  # Success — exit the loop
            except Exception as err:
                _LOGGER.debug("Reconnect attempt %d failed: %s", attempt, err)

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

        if self._connection and self._connected:
            try:
                await self.hass.async_add_executor_job(
                    lambda: self._connection.disconnect().result(timeout=5)
                )
            except Exception:
                pass
            self._connected = False
            _LOGGER.info("MQTT disconnected")
