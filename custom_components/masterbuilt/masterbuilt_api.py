"""Masterbuilt CAS + AWS IoT API client."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any

import boto3
import requests

from .const import (
    CAS_API_BASE,
    CAS_CLIENT_CREDS,
    COGNITO_APP_CLIENT_ID,
    COGNITO_APP_CLIENT_SECRET,
    COGNITO_IDENTITY_POOL_ID,
    COGNITO_REGION,
    COGNITO_USER_POOL_ID,
    IOT_ENDPOINT,
    IOT_SERVICE_PASSWORD,
    IOT_SERVICE_USERNAME,
    POLICY_API_BASE,
    THING_NAME_SUFFIX,
)

_LOGGER = logging.getLogger(__name__)

# Device cache TTL — how long to trust cached device list before re-fetching
_DEVICE_CACHE_TTL = 86400  # 24 hours


def mac_to_thing_name(mac: str) -> str:
    """Convert MAC address to IoT thingName.

    The app strips the first 4 chars, lowercases, appends a suffix, then MD5-hashes.
    """
    intermediate = mac[4:].lower() + THING_NAME_SUFFIX
    return hashlib.md5(intermediate.encode()).hexdigest()


class MasterbuiltAPI:
    """API client for Masterbuilt cloud services."""

    def __init__(self, email: str, password: str, storage_dir: Path | None) -> None:
        """Initialize the API client."""
        self._email = email
        self._password = password
        self._storage_dir = storage_dir
        if storage_dir:
            storage_dir.mkdir(parents=True, exist_ok=True)
        self._cas_token: str | None = None
        self._devices: list[dict] = []

    @property
    def devices(self) -> list[dict]:
        """Return discovered devices."""
        return self._devices

    def authenticate(self) -> bool:
        """Authenticate with CAS API and discover devices."""
        try:
            encoded = base64.b64encode(CAS_CLIENT_CREDS.encode()).decode()
            resp = requests.post(
                f"{CAS_API_BASE}/api/v1/auth/login",
                json={"username": self._email, "password": self._password},
                headers={
                    "Authorization": f"Basic {encoded}",
                    "Content-Type": "application/json",
                },
                timeout=15,
            )
            if resp.status_code != 200:
                _LOGGER.error("CAS login failed: %s", resp.status_code)
                return False

            self._cas_token = resp.json()["token"]
            _LOGGER.info("CAS login successful for %s", self._email)
            return True

        except Exception as err:
            _LOGGER.error("Authentication failed: %s", err)
            return False

    def get_devices(self, use_cache: bool = True) -> list[dict]:
        """Fetch paired devices from CAS API with local caching.

        On HA restart, uses cached device list if available and fresh.
        Falls back to CAS API if cache is stale or missing.
        If CAS is down but cache exists, uses stale cache as fallback.
        """
        # Try cache first
        if use_cache:
            cached = self._load_device_cache()
            if cached is not None:
                self._devices = cached
                _LOGGER.info(
                    "Using cached device list (%d device(s))", len(self._devices)
                )
                return self._devices

        # Fetch from CAS API
        if not self._cas_token:
            # If no token but we have a stale cache, use it
            stale = self._load_device_cache(ignore_ttl=True)
            if stale is not None:
                self._devices = stale
                _LOGGER.warning(
                    "CAS unavailable, using stale cache (%d device(s))",
                    len(self._devices),
                )
                return self._devices
            return []

        try:
            resp = requests.get(
                f"{CAS_API_BASE}/api/v1/paired-device",
                headers={"Authorization": f"Bearer {self._cas_token}"},
                timeout=15,
            )
            if resp.status_code != 200:
                _LOGGER.error("Device fetch failed: %s", resp.status_code)
                # Fall back to stale cache
                stale = self._load_device_cache(ignore_ttl=True)
                if stale is not None:
                    self._devices = stale
                    _LOGGER.warning("Using stale cache after CAS error")
                    return self._devices
                return []

            self._devices = resp.json()
            for d in self._devices:
                d["thing_name"] = mac_to_thing_name(d["macAddress"])
            _LOGGER.info("Found %d device(s) from CAS", len(self._devices))

            # Save to cache
            self._save_device_cache(self._devices)

            return self._devices

        except Exception as err:
            _LOGGER.error("Device fetch error: %s", err)
            # Fall back to stale cache
            stale = self._load_device_cache(ignore_ttl=True)
            if stale is not None:
                self._devices = stale
                _LOGGER.warning("Using stale cache after fetch error")
                return self._devices
            return []

    def _load_device_cache(self, ignore_ttl: bool = False) -> list[dict] | None:
        """Load cached device list from storage."""
        if not self._storage_dir:
            return None

        cache_file = self._storage_dir / "device_cache.json"
        if not cache_file.exists():
            return None

        try:
            data = json.loads(cache_file.read_text())
            cached_at = data.get("cached_at", 0)
            devices = data.get("devices", [])

            if not ignore_ttl:
                age = time.time() - cached_at
                if age > _DEVICE_CACHE_TTL:
                    _LOGGER.debug("Device cache expired (%.0f hours old)", age / 3600)
                    return None

            # Ensure thing_name is populated
            for d in devices:
                if "thing_name" not in d and "macAddress" in d:
                    d["thing_name"] = mac_to_thing_name(d["macAddress"])

            return devices

        except Exception as err:
            _LOGGER.warning("Failed to load device cache: %s", err)
            return None

    def _save_device_cache(self, devices: list[dict]) -> None:
        """Save device list to local cache."""
        if not self._storage_dir:
            return

        cache_file = self._storage_dir / "device_cache.json"
        try:
            data = {
                "cached_at": time.time(),
                "email": self._email,
                "devices": devices,
            }
            cache_file.write_text(json.dumps(data, indent=2))
            _LOGGER.debug("Device cache saved (%d devices)", len(devices))
        except Exception as err:
            _LOGGER.warning("Failed to save device cache: %s", err)

    def _cognito_service_auth(self) -> str | None:
        """Authenticate the IoT service account via Cognito USER_SRP_AUTH.

        Returns the id_token or None on failure.
        Uses pure-Python SRP implementation to avoid native C dependencies.
        """
        try:
            from .cognito_srp import CognitoSRPAuth

            client = boto3.client(
                "cognito-idp",
                region_name=COGNITO_REGION,
                # Use anonymous credentials — InitiateAuth is unauthenticated
                aws_access_key_id="",
                aws_secret_access_key="",
            )

            srp = CognitoSRPAuth(
                username=IOT_SERVICE_USERNAME,
                password=IOT_SERVICE_PASSWORD,
                pool_id=COGNITO_USER_POOL_ID,
                client_id=COGNITO_APP_CLIENT_ID,
                client_secret=COGNITO_APP_CLIENT_SECRET,
                region=COGNITO_REGION,
            )

            result = srp.authenticate(client)
            id_token = result["IdToken"]
            _LOGGER.info("Cognito service account auth successful")
            return id_token

        except Exception as err:
            _LOGGER.error("Cognito service auth failed: %s", err)
            return None

    def provision_certificate(self) -> dict | None:
        """Create IoT certificate and attach policy for all devices.

        Returns dict with key_path, cert_path, device_id or None on failure.
        """
        if not self._storage_dir:
            _LOGGER.error("No storage dir configured")
            return None

        cert_dir = self._storage_dir / "certs"
        cert_dir.mkdir(exist_ok=True)

        key_file = cert_dir / "private.pem"
        cert_file = cert_dir / "certificate.pem"
        meta_file = cert_dir / "metadata.json"
        device_id_file = cert_dir / "device_id.txt"

        # Reuse existing certificate
        if key_file.exists() and cert_file.exists() and meta_file.exists():
            meta = json.loads(meta_file.read_text())
            device_id = (
                device_id_file.read_text().strip()
                if device_id_file.exists()
                else uuid.uuid4().hex[:16]
            )
            _LOGGER.debug("Using cached certificate: %s", meta["certificateId"][:20])
            return {
                "key_path": str(key_file),
                "cert_path": str(cert_file),
                "device_id": device_id,
                **meta,
            }

        try:
            # Authenticate service account via direct boto3
            id_token = self._cognito_service_auth()
            if not id_token:
                return None

            # Get AWS credentials via Identity Pool
            identity_client = boto3.client(
                "cognito-identity", region_name=COGNITO_REGION
            )
            provider = (
                f"cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"
            )
            identity = identity_client.get_id(
                IdentityPoolId=COGNITO_IDENTITY_POOL_ID,
                Logins={provider: id_token},
            )
            creds = identity_client.get_credentials_for_identity(
                IdentityId=identity["IdentityId"],
                Logins={provider: id_token},
            )["Credentials"]

            # Create certificate
            iot = boto3.client(
                "iot",
                region_name=COGNITO_REGION,
                aws_access_key_id=creds["AccessKeyId"],
                aws_secret_access_key=creds["SecretKey"],
                aws_session_token=creds["SessionToken"],
            )
            resp = iot.create_keys_and_certificate(setAsActive=True)

            # Save certificate
            cert_file.write_text(resp["certificatePem"])
            key_file.write_text(resp["keyPair"]["PrivateKey"])
            meta = {
                "certificateId": resp["certificateId"],
                "certificateArn": resp["certificateArn"],
            }
            meta_file.write_text(json.dumps(meta, indent=2))

            device_id = uuid.uuid4().hex[:16]
            device_id_file.write_text(device_id)

            _LOGGER.info("Certificate created: %s", resp["certificateId"][:20])

            # Attach policy for each device
            for device in self._devices:
                self._attach_policy(
                    cert_arn=resp["certificateArn"],
                    thing_name=device["thing_name"],
                    device_id=device_id,
                )

            # Download root CA
            ca_file = cert_dir / "AmazonRootCA1.pem"
            if not ca_file.exists():
                ca_resp = requests.get(
                    "https://www.amazontrust.com/repository/AmazonRootCA1.pem",
                    timeout=10,
                )
                ca_file.write_text(ca_resp.text)

            return {
                "key_path": str(key_file),
                "cert_path": str(cert_file),
                "ca_path": str(ca_file),
                "device_id": device_id,
                **meta,
            }

        except Exception as err:
            _LOGGER.error("Certificate provisioning failed: %s", err)
            return None

    def attach_policy_for_device(self, cert_arn: str, thing_name: str, device_id: str) -> bool:
        """Attach IoT policy for a specific device."""
        return self._attach_policy(cert_arn, thing_name, device_id)

    def _attach_policy(
        self, cert_arn: str, thing_name: str, device_id: str
    ) -> bool:
        """Attach IoT policy via Masterbuilt's Elastic Beanstalk API."""
        try:
            payload = {
                "aws_iot_thing_name": thing_name,
                "aws_iot_certificate_arn": cert_arn,
                "client_device_id": device_id,
            }
            resp = requests.post(
                f"{POLICY_API_BASE}/aws/policy",
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=15,
            )
            if resp.status_code in (200, 201):
                _LOGGER.info("Policy attached for %s", thing_name[:16])
                return True
            _LOGGER.error("Policy attach failed: %s %s", resp.status_code, resp.text[:200])
            return False

        except Exception as err:
            _LOGGER.error("Policy attach error: %s", err)
            return False
