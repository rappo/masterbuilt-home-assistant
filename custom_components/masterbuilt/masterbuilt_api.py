"""Masterbuilt cloud client: CAS account API, and IoT certificates for AWS IoT.

Everything here blocks (requests, boto3); Home Assistant calls it in the executor.

Two kinds of failure, kept apart so setup can react correctly:
- MasterbuiltAuthError: the account's email/password were rejected (reauth)
- MasterbuiltConnectionError: a Masterbuilt or AWS service did not answer as
  expected (retry later)
"""

from __future__ import annotations

import base64
import hashlib
import logging
import uuid
from pathlib import Path
from typing import Any

import boto3
import requests
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import storage
from .const import (
    CAS_API_BASE,
    CAS_CLIENT_CREDS,
    COGNITO_APP_CLIENT_ID,
    COGNITO_APP_CLIENT_SECRET,
    COGNITO_IDENTITY_POOL_ID,
    COGNITO_REGION,
    COGNITO_USER_POOL_ID,
    IOT_SERVICE_PASSWORD,
    IOT_SERVICE_USERNAME,
    POLICY_API_BASE,
    THING_NAME_SUFFIX,
)

_LOGGER = logging.getLogger(__name__)

DEVICE_CACHE_TTL = 86400  # s: a fresh cache lets setup skip the CAS login entirely
AMAZON_ROOT_CA = Path(__file__).with_name("AmazonRootCA1.pem")  # SHA-256 8ECD…196E, expires 2038
_TIMEOUT = 15


class MasterbuiltError(Exception):
    """Base error."""


class MasterbuiltAuthError(MasterbuiltError):
    """The Masterbuilt account's credentials were rejected."""


class MasterbuiltConnectionError(MasterbuiltError):
    """A Masterbuilt or AWS service was unreachable or answered unexpectedly."""


def mac_to_thing_name(mac: str) -> str:
    """The grill's AWS IoT thing name, as the app derives it.

    Drop the 2-byte prefix of the CAS macAddress, lowercase, append the app's
    salt, MD5. Not a security use of MD5: it only has to match the app.
    """
    return hashlib.md5((mac[4:].lower() + THING_NAME_SUFFIX).encode(), usedforsecurity=False).hexdigest()


class MasterbuiltAPI:
    """One Masterbuilt account."""

    def __init__(self, email: str, password: str, entry_dir: Path | None) -> None:
        self._email = email
        self._password = password
        self._entry_dir = entry_dir
        self._cas_token: str | None = None

    # --- CAS: account and devices ---

    def login(self) -> None:
        """Sign in to CAS. Raises MasterbuiltAuthError or MasterbuiltConnectionError."""
        try:
            resp = requests.post(
                f"{CAS_API_BASE}/api/v1/auth/login",
                json={"username": self._email, "password": self._password},
                headers={"Authorization": "Basic " + base64.b64encode(CAS_CLIENT_CREDS.encode()).decode()},
                timeout=_TIMEOUT,
            )
        except requests.RequestException as err:
            raise MasterbuiltConnectionError(f"CAS login: {err}") from err
        if resp.status_code in (400, 401, 403):
            raise MasterbuiltAuthError(f"CAS login rejected ({resp.status_code})")
        if resp.status_code != 200:
            raise MasterbuiltConnectionError(f"CAS login: HTTP {resp.status_code}")
        try:
            self._cas_token = resp.json()["token"]
        except (ValueError, KeyError) as err:
            raise MasterbuiltConnectionError("CAS login: no token in the response") from err
        _LOGGER.debug("CAS login OK")

    def fetch_devices(self) -> list[dict[str, Any]]:
        """The account's paired grills from CAS, each with its thing_name. Logs in if needed."""
        if self._cas_token is None:
            self.login()
        try:
            resp = requests.get(
                f"{CAS_API_BASE}/api/v1/paired-device",
                headers={"Authorization": f"Bearer {self._cas_token}"},
                timeout=_TIMEOUT,
            )
            resp.raise_for_status()
            devices = resp.json()
        except (requests.RequestException, ValueError) as err:
            raise MasterbuiltConnectionError(f"CAS device list: {err}") from err
        if not isinstance(devices, list):
            raise MasterbuiltConnectionError("CAS device list: unexpected response")
        for device in devices:
            device["thing_name"] = mac_to_thing_name(device["macAddress"])
        return devices

    def get_devices(self) -> list[dict[str, Any]]:
        """Devices for setup: a fresh cache without any network, else CAS.

        If CAS is unreachable, a cache of any age is used instead; a rejected
        password is never papered over.
        """
        if self._entry_dir is not None:
            cached = storage.load_device_cache(self._entry_dir, DEVICE_CACHE_TTL)
            if cached is not None:
                _LOGGER.debug("Using cached device list (%d device(s))", len(cached))
                return cached
        try:
            devices = self.fetch_devices()
        except MasterbuiltConnectionError:
            stale = storage.load_device_cache(self._entry_dir, None) if self._entry_dir else None
            if stale is None:
                raise
            _LOGGER.warning("Masterbuilt unreachable; using the cached device list")
            return stale
        if self._entry_dir is not None:
            storage.save_device_cache(self._entry_dir, devices)
        _LOGGER.info("Found %d device(s)", len(devices))
        return devices

    # --- AWS IoT: the certificate the coordinator connects with ---

    def ensure_certificate(self, devices: list[dict[str, Any]]) -> dict[str, Any]:
        """Load or mint this entry's certificate and make sure every device's policy is attached.

        Returns {key_path, cert_path, ca_path, device_id, certificateId, ...}.
        Raises MasterbuiltConnectionError when the certificate cannot be minted
        or no device ended up with a policy (it could not connect at all).
        """
        if self._entry_dir is None:
            raise MasterbuiltError("no storage folder for this entry")
        cert_dir = self._entry_dir / storage.CERT_DIR
        cert = storage.load_cert(cert_dir)
        if cert is None:
            cert = self._mint_certificate(cert_dir)

        things = [d["thing_name"] for d in devices]
        attached = [t for t in storage.missing_policies(cert, things)
                    if self._attach_policy(cert["certificateArn"], t, cert["device_id"])]
        if attached:
            cert = storage.record_policies(cert_dir, cert, attached)
        still_missing = storage.missing_policies(cert, things)
        if still_missing and len(still_missing) == len(things):
            raise MasterbuiltConnectionError("could not attach the IoT policy for any device")
        if still_missing:
            _LOGGER.warning("No IoT policy yet for %d device(s); retrying at the next setup", len(still_missing))
        return {**cert, "ca_path": str(AMAZON_ROOT_CA)}

    def _mint_certificate(self, cert_dir: Path) -> dict[str, Any]:
        """Create a certificate as the app does: shared Cognito identity -> AWS IoT."""
        unsigned = Config(signature_version=UNSIGNED)  # these calls are anonymous; never use host AWS credentials
        try:
            from .cognito_srp import CognitoSRPAuth

            idp = boto3.client("cognito-idp", region_name=COGNITO_REGION, config=unsigned)
            id_token = CognitoSRPAuth(
                username=IOT_SERVICE_USERNAME,
                password=IOT_SERVICE_PASSWORD,
                pool_id=COGNITO_USER_POOL_ID,
                client_id=COGNITO_APP_CLIENT_ID,
                client_secret=COGNITO_APP_CLIENT_SECRET,
                region=COGNITO_REGION,
            ).authenticate(idp)["IdToken"]

            identity = boto3.client("cognito-identity", region_name=COGNITO_REGION, config=unsigned)
            logins = {f"cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}": id_token}
            identity_id = identity.get_id(IdentityPoolId=COGNITO_IDENTITY_POOL_ID, Logins=logins)["IdentityId"]
            creds = identity.get_credentials_for_identity(IdentityId=identity_id, Logins=logins)["Credentials"]

            iot = boto3.client(
                "iot",
                region_name=COGNITO_REGION,
                aws_access_key_id=creds["AccessKeyId"],
                aws_secret_access_key=creds["SecretKey"],
                aws_session_token=creds["SessionToken"],
            )
            resp = iot.create_keys_and_certificate(setAsActive=True)
        except (BotoCoreError, ClientError, KeyError, ValueError) as err:
            raise MasterbuiltConnectionError(f"minting the IoT certificate: {err}") from err

        _LOGGER.info("IoT certificate created")
        return storage.save_cert(
            cert_dir,
            cert_pem=resp["certificatePem"],
            key_pem=resp["keyPair"]["PrivateKey"],
            cert_id=resp["certificateId"],
            cert_arn=resp["certificateArn"],
            device_id=uuid.uuid4().hex[:16],
        )

    def _attach_policy(self, cert_arn: str, thing_name: str, device_id: str) -> bool:
        """Ask Masterbuilt's policy API to bind the certificate to one grill's shadow."""
        try:
            resp = requests.post(
                f"{POLICY_API_BASE}/aws/policy",
                json={
                    "aws_iot_thing_name": thing_name,
                    "aws_iot_certificate_arn": cert_arn,
                    "client_device_id": device_id,
                },
                timeout=_TIMEOUT,
            )
        except requests.RequestException as err:
            _LOGGER.warning("IoT policy request failed: %s", err)
            return False
        if resp.status_code in (200, 201):
            _LOGGER.info("IoT policy attached")
            return True
        _LOGGER.warning("IoT policy request refused: HTTP %s", resp.status_code)
        return False
