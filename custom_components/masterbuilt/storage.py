"""On-disk state for one config entry: the IoT certificate and the device cache.

No Home Assistant or AWS imports, so it is unit-tested directly.

Layout, one folder per config entry (before 2026-12-06 every entry shared
.storage/masterbuilt/ itself; migrate_legacy moves that over once):

    .storage/masterbuilt/<entry id>/       0700
        device_cache.json
        certs/                              0700
            certificate.pem
            private.pem                     0600
            metadata.json                   {certificateId, certificateArn, policies}
            device_id.txt                   the MQTT client id the policy was issued for
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

DEVICE_CACHE = "device_cache.json"
CERT_DIR = "certs"
KEY_FILE = "private.pem"
CERT_FILE = "certificate.pem"
META_FILE = "metadata.json"
DEVICE_ID_FILE = "device_id.txt"


def secure_dir(path: Path) -> Path:
    """Create path (and parents) and make it owner-only."""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_private(path: Path, text: str) -> None:
    """Write text readable by the owner only, atomically."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(tmp, 0o600)  # O_CREAT's mode does not apply to an existing file
    tmp.replace(path)


def migrate_legacy(root: Path, entry_dir: Path) -> bool:
    """Move the pre-2026-12-06 shared files into the first entry's own folder.

    Returns True if anything moved. Later entries find nothing left and
    provision their own certificate.
    """
    legacy = [root / CERT_DIR, root / DEVICE_CACHE]
    if entry_dir.exists() or not any(p.exists() for p in legacy):
        return False
    secure_dir(entry_dir)
    for path in legacy:
        if path.exists():
            shutil.move(str(path), str(entry_dir / path.name))
    return True


def load_cert(cert_dir: Path) -> dict[str, Any] | None:
    """The stored certificate, or None if any part is missing or unreadable.

    None means "provision a new one": a half-written set is never used, because
    a client id that changed since the policy was issued would be refused.
    """
    key, cert, meta_file, device_id_file = (
        cert_dir / KEY_FILE, cert_dir / CERT_FILE, cert_dir / META_FILE, cert_dir / DEVICE_ID_FILE)
    try:
        meta = json.loads(meta_file.read_text())
        device_id = device_id_file.read_text().strip()
        if not (key.is_file() and cert.is_file() and device_id
                and meta.get("certificateId") and meta.get("certificateArn")):
            return None
    except (OSError, ValueError, AttributeError):
        return None
    if key.stat().st_mode & 0o077:
        key.chmod(0o600)  # files written before 2026-12-06 were 0644
    return {
        "key_path": str(key),
        "cert_path": str(cert),
        "device_id": device_id,
        "certificateId": meta["certificateId"],
        "certificateArn": meta["certificateArn"],
        "policies": meta.get("policies"),
    }


def save_cert(cert_dir: Path, cert_pem: str, key_pem: str, cert_id: str, cert_arn: str,
              device_id: str) -> dict[str, Any]:
    """Store a freshly minted certificate (no policies attached yet)."""
    secure_dir(cert_dir)
    write_private(cert_dir / KEY_FILE, key_pem)
    write_private(cert_dir / CERT_FILE, cert_pem)
    write_private(cert_dir / DEVICE_ID_FILE, device_id)
    write_private(cert_dir / META_FILE, json.dumps(
        {"certificateId": cert_id, "certificateArn": cert_arn, "policies": []}, indent=2))
    loaded = load_cert(cert_dir)
    assert loaded is not None
    return loaded


def missing_policies(cert: dict[str, Any], thing_names: list[str]) -> list[str]:
    """Things whose shadow policy has not been attached to this certificate yet.

    A certificate stored before 2026-12-06 has no record ("policies" is None).
    Those were only ever saved after a setup that went on to connect, so they
    are taken as attached for the devices known now.
    """
    if cert.get("policies") is None:
        return []
    return [t for t in thing_names if t not in cert["policies"]]


def record_policies(cert_dir: Path, cert: dict[str, Any], attached: list[str]) -> dict[str, Any]:
    """Add newly attached things to the certificate's record."""
    meta_file = cert_dir / META_FILE
    meta = json.loads(meta_file.read_text())
    meta["policies"] = sorted(set(meta.get("policies") or []) | set(attached))
    write_private(meta_file, json.dumps(meta, indent=2))
    return {**cert, "policies": meta["policies"]}


def load_device_cache(entry_dir: Path, max_age: float | None, now: float | None = None) -> list[dict] | None:
    """Cached devices, or None if missing, unreadable, or older than max_age seconds."""
    try:
        data = json.loads((entry_dir / DEVICE_CACHE).read_text())
        devices = data["devices"]
        cached_at = float(data.get("cached_at", 0))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(devices, list):
        return None
    if max_age is not None and (now if now is not None else time.time()) - cached_at > max_age:
        return None
    return devices


def save_device_cache(entry_dir: Path, devices: list[dict], now: float | None = None) -> None:
    secure_dir(entry_dir)
    write_private(entry_dir / DEVICE_CACHE, json.dumps(
        {"cached_at": now if now is not None else time.time(), "devices": devices}, indent=2))
