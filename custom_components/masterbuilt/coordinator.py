"""Masterbuilt MQTT coordinator — manages connection and shadow state."""

from __future__ import annotations

import json
import logging
import threading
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

# Reconnection settings
_RECONNECT_MIN_DELAY = 5      # seconds
_RECONNECT_MAX_DELAY = 300    # 5 minutes
_RECONNECT_MAX_ATTEMPTS = 0   # 0 = infinite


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
        self._reconnect_thread: threading.Thread | None = None

        # Shadow state per device: {thing_name: {reported state dict}}
        self.device_state: dict[str, dict[str, Any]] = {
            d["thing_name"]: {} for d in devices
        }

    @property
    def connected(self) -> bool:
        """Return whether MQTT is connected."""
        return self._connected

    @property
    def devices(self) -> dict[str, dict]:
        """Return device info dict keyed by thing_name."""
        return self._devices

    async def async_connect(self) -> bool:
        """Connect to MQTT broker and subscribe to shadow topics."""
        try:
            result = await self.hass.async_add_executor_job(self._connect)
            return result
        except Exception as err:
            _LOGGER.error("MQTT connect failed: %s", err)
            return False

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

    def _on_connection_interrupted(self, connection, error, **kwargs) -> None:
        """Handle MQTT connection loss."""
        self._connected = False
        if self._shutting_down:
            return
        _LOGGER.warning("MQTT connection interrupted: %s. Will reconnect...", error)
        # awsiotsdk handles reconnection automatically via the SDK's
        # built-in reconnect logic. We just need to re-subscribe on resume.

    def _on_connection_resumed(self, connection, return_code, session_present, **kwargs) -> None:
        """Handle MQTT connection restored."""
        self._connected = True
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

            # Update stored state
            self.device_state[thing_name] = reported

            # Dispatch update to HA (thread-safe)
            self.hass.loop.call_soon_threadsafe(
                async_dispatcher_send,
                self.hass,
                f"{SIGNAL_DEVICE_UPDATE}_{thing_name}",
                reported,
            )

        except Exception as err:
            _LOGGER.error("Shadow message error: %s", err)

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

    async def async_disconnect(self) -> None:
        """Disconnect from MQTT."""
        self._shutting_down = True
        if self._connection and self._connected:
            try:
                await self.hass.async_add_executor_job(
                    lambda: self._connection.disconnect().result(timeout=5)
                )
            except Exception:
                pass
            self._connected = False
            _LOGGER.info("MQTT disconnected")
