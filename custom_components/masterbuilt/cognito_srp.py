"""AWS Cognito SRP authentication — pure Python implementation.

Implements the Secure Remote Password (SRP) protocol for AWS Cognito
USER_SRP_AUTH flow without requiring pycognito or warrant dependencies.

Based on the AWS Cognito SRP specification:
https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-authentication-flow.html
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from datetime import datetime, timezone

# RFC 5054 SRP parameters (3072-bit group)
_N_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD1"
    "29024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245"
    "E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3D"
    "C2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D"
    "670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9"
    "DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AAAC42DAD33170D04507A33A85521ABDF1CBA64"
    "ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6B"
    "F12FFA06D98A0864D87602733EC86A64521F2B18177B200CB"
    "BE117577A615D6C770988C0BAD946E208E24FA074E5AB3143"
    "DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF"
)
_N = int(_N_HEX, 16)
_G = 2
_INFO_BITS = bytearray("Caldera Derived Key", "utf-8")


def _hash_sha256(buf: bytes) -> bytes:
    """SHA-256 hash."""
    return hashlib.sha256(buf).digest()


def _hex_hash(hex_str: str) -> str:
    """Hash a hex string."""
    return hashlib.sha256(bytes.fromhex(hex_str)).hexdigest()


def _hex_to_long(hex_str: str) -> int:
    return int(hex_str, 16)


def _long_to_hex(n: int) -> str:
    return format(n, "x")


def _pad_hex(long_int: int) -> str:
    """Pad hex to even length, prepend 00 if high bit set."""
    hash_str = _long_to_hex(long_int)
    if len(hash_str) % 2 == 1:
        hash_str = "0" + hash_str
    elif hash_str[0] in "89abcdef":
        hash_str = "00" + hash_str
    return hash_str


def _compute_hkdf(ikm: bytes, salt: bytes) -> bytes:
    """HKDF extract and expand."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    info_bits_update = _INFO_BITS + bytearray(chr(1), "utf-8")
    return hmac.new(prk, info_bits_update, hashlib.sha256).digest()[:16]


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def cognito_timestamp(now: datetime) -> str:
    """Cognito's TIMESTAMP, e.g. "Sun Dec 6 19:03:17 UTC 2026": English names, day not zero-padded.

    Built by hand: strftime's %a/%b follow the process locale and %-d is not portable.
    """
    now = now.astimezone(timezone.utc)
    return f"{_DAYS[now.weekday()]} {_MONTHS[now.month - 1]} {now.day} {now:%H:%M:%S} UTC {now.year}"


def _calculate_u(big_a: int, big_b: int) -> int:
    """Calculate u = H(A | B)."""
    u_hex = _hex_hash(_pad_hex(big_a) + _pad_hex(big_b))
    return _hex_to_long(u_hex)


def _compute_secret_hash(username: str, client_id: str, client_secret: str) -> str:
    """Compute Cognito SECRET_HASH."""
    message = username + client_id
    dig = hmac.new(
        client_secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(dig).decode("utf-8")


class CognitoSRPAuth:
    """AWS Cognito SRP authentication handler."""

    def __init__(
        self,
        username: str,
        password: str,
        pool_id: str,
        client_id: str,
        client_secret: str | None = None,
        region: str = "us-east-2",
    ) -> None:
        """Initialize SRP auth."""
        self._username = username
        self._password = password
        self._pool_id = pool_id
        self._pool_name = pool_id.split("_", 1)[1]
        self._client_id = client_id
        self._client_secret = client_secret
        self._region = region

        # Generate random private key
        self._small_a = _hex_to_long(os.urandom(128).hex())
        # Compute public key A = g^a mod N
        self._big_a = pow(_G, self._small_a, _N)

    def get_auth_params(self) -> dict[str, str]:
        """Get InitiateAuth parameters."""
        params: dict[str, str] = {
            "USERNAME": self._username,
            "SRP_A": _long_to_hex(self._big_a),
        }
        if self._client_secret:
            params["SECRET_HASH"] = _compute_secret_hash(
                self._username, self._client_id, self._client_secret
            )
        return params

    def process_challenge(self, challenge_params: dict[str, str]) -> dict[str, str]:
        """Process PASSWORD_VERIFIER challenge and return response."""
        user_id = challenge_params["USER_ID_FOR_SRP"]
        salt_hex = challenge_params["SALT"]
        srp_b_hex = challenge_params["SRP_B"]
        secret_block_b64 = challenge_params["SECRET_BLOCK"]

        big_b = _hex_to_long(srp_b_hex)
        if big_b % _N == 0:
            raise ValueError("SRP: server sent an invalid B value")
        salt = _hex_to_long(salt_hex)

        # Compute u
        u_value = _calculate_u(self._big_a, big_b)
        if u_value == 0:
            raise ValueError("u cannot be zero")

        # Compute x = H(salt | H(poolname | userid | ":" | password))
        user_pass = f"{self._pool_name}{user_id}:{self._password}"
        user_pass_hash = _hash_sha256(user_pass.encode("utf-8"))
        x_hex = _hex_hash(_pad_hex(salt) + user_pass_hash.hex())
        x_value = _hex_to_long(x_hex)

        # Compute k = H(N | g)
        k_hex = _hex_hash(_pad_hex(_N) + _pad_hex(_G))
        k_value = _hex_to_long(k_hex)

        # Compute S = (B - k * g^x)^(a + u*x) mod N
        g_mod_pow_xn = pow(_G, x_value, _N)
        int_val = (big_b - k_value * g_mod_pow_xn) % _N
        s_value = pow(int_val, self._small_a + u_value * x_value, _N)

        # Derive key via HKDF
        hkdf = _compute_hkdf(
            bytes.fromhex(_pad_hex(s_value)),
            bytes.fromhex(_pad_hex(u_value)),
        )

        # Compute signature
        timestamp = cognito_timestamp(datetime.now(timezone.utc))

        secret_block = base64.b64decode(secret_block_b64)

        msg = bytearray(self._pool_name, "utf-8")
        msg.extend(bytearray(user_id, "utf-8"))
        msg.extend(secret_block)
        msg.extend(bytearray(timestamp, "utf-8"))

        signature = hmac.new(hkdf, msg, hashlib.sha256).digest()

        response: dict[str, str] = {
            "TIMESTAMP": timestamp,
            "USERNAME": user_id,
            "PASSWORD_CLAIM_SECRET_BLOCK": secret_block_b64,
            "PASSWORD_CLAIM_SIGNATURE": base64.b64encode(signature).decode("utf-8"),
        }
        if self._client_secret:
            response["SECRET_HASH"] = _compute_secret_hash(
                user_id, self._client_id, self._client_secret
            )
        return response

    def authenticate(self, boto3_client) -> dict:
        """Perform full SRP authentication flow.

        Returns the AuthenticationResult dict with IdToken, AccessToken, etc.
        """
        # Step 1: InitiateAuth
        resp = boto3_client.initiate_auth(
            ClientId=self._client_id,
            AuthFlow="USER_SRP_AUTH",
            AuthParameters=self.get_auth_params(),
        )

        if resp.get("ChallengeName") != "PASSWORD_VERIFIER":
            raise ValueError(f"Unexpected challenge: {resp.get('ChallengeName')}")

        # Step 2: Respond to challenge
        challenge_response = self.process_challenge(resp["ChallengeParameters"])

        resp2 = boto3_client.respond_to_auth_challenge(
            ClientId=self._client_id,
            ChallengeName="PASSWORD_VERIFIER",
            ChallengeResponses=challenge_response,
        )

        return resp2["AuthenticationResult"]
