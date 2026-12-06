#!/usr/bin/env python3
"""
Masterbuilt Gravity Series — PoC v4
Uses the actual app flow: CAS login for user data, then shared Cognito
service account for IoT certificate + MQTT.
"""

import base64
import hashlib
import json
import sys
import time
import uuid
import getpass
import importlib.util
import jwt as pyjwt
from datetime import datetime
from pathlib import Path

import boto3
import requests
from pycognito import Cognito
from dotenv import load_dotenv
import os

load_dotenv()

# =============================================================================
# Constants from APK v1.0.41
# =============================================================================

# The app's constants live in one place: the integration's const.py (loaded by
# path, because importing the package would pull in Home Assistant).
_spec = importlib.util.spec_from_file_location(
    "mb_const", Path(__file__).parent / "custom_components" / "masterbuilt" / "const.py")
_const = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_const)
COGNITO_REGION = _const.COGNITO_REGION
COGNITO_USER_POOL_ID = _const.COGNITO_USER_POOL_ID
COGNITO_APP_CLIENT_ID = _const.COGNITO_APP_CLIENT_ID
COGNITO_APP_CLIENT_SECRET = _const.COGNITO_APP_CLIENT_SECRET
COGNITO_IDENTITY_POOL_ID = _const.COGNITO_IDENTITY_POOL_ID
IOT_SERVICE_USERNAME = _const.IOT_SERVICE_USERNAME
IOT_SERVICE_PASSWORD = _const.IOT_SERVICE_PASSWORD
CAS_CLIENT_CREDS = _const.CAS_CLIENT_CREDS
CAS_API_BASE = _const.CAS_API_BASE
POLICY_API_BASE = _const.POLICY_API_BASE
IOT_ENDPOINT = _const.IOT_ENDPOINT
THING_NAME_SUFFIX = _const.THING_NAME_SUFFIX

CERT_DIR = Path(__file__).parent / "certs"
DEVICE_ID_FILE = CERT_DIR / "device_id.txt"


def mac_to_thing_name(mac: str) -> str:
    """Convert MAC address to IoT thingName.
    
    The app (J1/f.o()) takes the BLE macAddress, strips the first 4 chars,
    lowercases, appends a hardcoded suffix, then MD5-hashes the result.
    
    MAC '4248a1b2c3d4e5f6' → 'a1b2c3d4e5f6.Kavry9-vaqsar-wirtok' → MD5
    """
    intermediate = mac[4:].lower() + THING_NAME_SUFFIX
    return hashlib.md5(intermediate.encode()).hexdigest()


def cas_login(email: str, password: str) -> dict:
    """Authenticate via CAS REST API."""
    print("\n🔐 Step 1: CAS Login...")
    encoded = base64.b64encode(CAS_CLIENT_CREDS.encode()).decode()
    resp = requests.post(
        f"{CAS_API_BASE}/api/v1/auth/login",
        json={"username": email, "password": password},
        headers={"Authorization": f"Basic {encoded}", "Content-Type": "application/json"},
    )
    if resp.status_code != 200:
        print(f"   ❌ Login failed: {resp.status_code} {resp.text[:300]}")
        sys.exit(1)
    data = resp.json()
    claims = pyjwt.decode(data["token"], options={"verify_signature": False})
    print(f"   ✅ Logged in as {claims.get('email')}")
    return {"token": data["token"], "claims": claims}


def get_paired_devices(token: str) -> list:
    """Get paired devices."""
    print("\n📱 Step 2: Fetching devices...")
    resp = requests.get(
        f"{CAS_API_BASE}/api/v1/paired-device",
        headers={"Authorization": f"Bearer {token}"},
    )
    if resp.status_code != 200:
        print(f"   ❌ Failed: {resp.status_code}")
        return []
    devices = resp.json()
    for d in devices:
        print(f"   🔥 {d.get('givenName', '?')} — MAC: {d.get('macAddress', '?')}")
    return devices


def get_iot_credentials() -> dict:
    """Authenticate with shared Cognito service account to get IoT credentials."""
    print("\n🔑 Step 3: Authenticating IoT service account...")
    
    u = Cognito(
        COGNITO_USER_POOL_ID,
        COGNITO_APP_CLIENT_ID,
        client_secret=COGNITO_APP_CLIENT_SECRET,
        username=IOT_SERVICE_USERNAME,
    )
    u.authenticate(password=IOT_SERVICE_PASSWORD)
    print("   ✅ Cognito auth successful (service account)")
    
    # Get Identity Pool credentials
    identity_client = boto3.client("cognito-identity", region_name=COGNITO_REGION)
    provider = f"cognito-idp.{COGNITO_REGION}.amazonaws.com/{COGNITO_USER_POOL_ID}"
    
    identity = identity_client.get_id(
        IdentityPoolId=COGNITO_IDENTITY_POOL_ID,
        Logins={provider: u.id_token},
    )
    identity_id = identity["IdentityId"]
    
    creds = identity_client.get_credentials_for_identity(
        IdentityId=identity_id,
        Logins={provider: u.id_token},
    )["Credentials"]
    
    print("   ✅ AWS credentials obtained (authenticated role)")
    print(f"   Identity: {identity_id}")
    
    return {
        "access_key": creds["AccessKeyId"],
        "secret_key": creds["SecretKey"],
        "session_token": creds["SessionToken"],
        "identity_id": identity_id,
        "id_token": u.id_token,
    }


def create_iot_certificate(aws_creds: dict) -> dict:
    """Create an IoT certificate using CreateKeysAndCertificate (what the app uses)."""
    print("\n📜 Step 4: Creating IoT certificate...")
    
    CERT_DIR.mkdir(exist_ok=True)
    key_file = CERT_DIR / "private.pem"
    cert_file = CERT_DIR / "certificate.pem"
    meta_file = CERT_DIR / "metadata.json"
    
    if key_file.exists() and cert_file.exists() and meta_file.exists():
        meta = json.loads(meta_file.read_text())
        print(f"   ✅ Using existing certificate: {meta['certificateId'][:20]}...")
        return {"key_path": str(key_file), "cert_path": str(cert_file), **meta}
    
    iot = boto3.client("iot", region_name=COGNITO_REGION,
        aws_access_key_id=aws_creds["access_key"],
        aws_secret_access_key=aws_creds["secret_key"],
        aws_session_token=aws_creds["session_token"])
    
    # App uses CreateKeysAndCertificate (not CSR)
    resp = iot.create_keys_and_certificate(setAsActive=True)
    
    cert_file.write_text(resp["certificatePem"])
    key_file.write_text(resp["keyPair"]["PrivateKey"])
    meta = {"certificateId": resp["certificateId"], "certificateArn": resp["certificateArn"]}
    meta_file.write_text(json.dumps(meta, indent=2))
    
    print(f"   ✅ Certificate created: {resp['certificateId'][:20]}...")
    return {"key_path": str(key_file), "cert_path": str(cert_file), **meta}


def attach_policy(cert_arn: str, thing_name: str) -> str:
    """Attach IoT policy via the Masterbuilt policy API. Returns the device_id used."""
    print("\n📎 Step 5: Attaching IoT policy...")
    
    CERT_DIR.mkdir(exist_ok=True)
    
    # Reuse device_id if we already have one (same cert)
    if DEVICE_ID_FILE.exists():
        device_id = DEVICE_ID_FILE.read_text().strip()
        print(f"   Using existing device_id: {device_id}")
    else:
        device_id = uuid.uuid4().hex[:16]
        DEVICE_ID_FILE.write_text(device_id)
        print(f"   Generated device_id: {device_id}")
    
    # Use the correct @SerializedName field names from the APK
    payload = {
        "aws_iot_thing_name": thing_name,
        "aws_iot_certificate_arn": cert_arn,
        "client_device_id": device_id,
    }
    
    resp = requests.post(
        f"{POLICY_API_BASE}/aws/policy",
        json=payload,
        headers={"Content-Type": "application/json"},
    )
    print(f"   Response: {resp.status_code} {resp.text[:300]}")
    
    return device_id


def connect_and_read_shadow(cert_info: dict, thing_name: str, client_id: str):
    """Connect via MQTT certificate auth and read device shadow."""
    print("\n📡 Step 6: Connecting MQTT...")
    print(f"   Endpoint: {IOT_ENDPOINT}")
    print(f"   ThingName: {thing_name}")
    print(f"   ClientId: {client_id}")
    
    from awscrt import mqtt
    from awsiot import mqtt_connection_builder
    
    ca_file = CERT_DIR / "AmazonRootCA1.pem"
    if not ca_file.exists():
        ca_file.write_text(requests.get("https://www.amazontrust.com/repository/AmazonRootCA1.pem").text)
    
    connection = mqtt_connection_builder.mtls_from_path(
        endpoint=IOT_ENDPOINT,
        cert_filepath=cert_info["cert_path"],
        pri_key_filepath=cert_info["key_path"],
        ca_filepath=str(ca_file),
        client_id=client_id,
        clean_session=True,
        keep_alive_secs=30,
    )
    
    connect_future = connection.connect()
    connect_future.result(timeout=15)
    print("   ✅ MQTT Connected!")
    time.sleep(1)  # Let clean_session complete
    
    received = []
    
    def on_message(topic, payload, **kwargs):
        data = json.loads(payload)
        received.append(data)
        if "code" in data and data["code"] == 404:
            print("   ⚠️  Shadow not found (thing may not exist)")
        else:
            print("   📨 Shadow received!")
    
    # Subscribe
    shadow_get = f"$aws/things/{thing_name}/shadow/get/accepted"
    shadow_updates = f"$aws/things/{thing_name}/shadow/update/accepted"
    shadow_get_rejected = f"$aws/things/{thing_name}/shadow/get/rejected"
    
    for topic in [shadow_get, shadow_updates, shadow_get_rejected]:
        sub_future, _ = connection.subscribe(topic=topic, qos=mqtt.QoS.AT_LEAST_ONCE, callback=on_message)
        sub_future.result(timeout=10)
    
    print("   Requesting shadow...")
    pub_future, _ = connection.publish(
        topic=f"$aws/things/{thing_name}/shadow/get",
        payload="{}",
        qos=mqtt.QoS.AT_LEAST_ONCE,
    )
    pub_future.result(timeout=10)
    
    time.sleep(3)
    
    if received:
        format_shadow(received[0])
        
        print("\n🔴 Watching live updates (Ctrl+C to stop)...")
        try:
            while True:
                time.sleep(1)
                for shadow in received[1:]:
                    ts = datetime.now().strftime("%H:%M:%S")
                    print(f"\n--- Update {ts} ---")
                    format_shadow(shadow)
                received = received[:1]
        except KeyboardInterrupt:
            print("\n👋 Done.")
    else:
        print("   ⚠️  No shadow response. Policy may not cover this thing.")
    
    connection.disconnect().result(timeout=5)


def format_shadow(shadow: dict):
    """Pretty-print grill state."""
    state = shadow.get("state", shadow)
    reported = state.get("reported", state)
    
    fah = reported.get("fah", True)
    u = "°F" if fah else "°C"
    
    print(f"\n   {'='*55}")
    print(f"   Model: {reported.get('model', '?')} | FW: {reported.get('vers', '?')}")
    print(f"   Power: {'ON' if reported.get('pwrOn') else 'OFF'} | Engaged: {'YES' if reported.get('engaged') else 'NO'}")
    
    t = reported.get("mainTemp")
    if t is not None:
        print(f"   🌡️  Main Temp: {t}{u}")
    
    for k, s in reported.get("heat", {}).items():
        if isinstance(s, dict):
            print(f"   🔥 Heat[{k}]: Target={s.get('trgt','?')}{u} Intensity={s.get('intensity','?')} Heating={s.get('heating')}")
    
    for k, p in reported.get("probes", {}).items():
        if isinstance(p, dict):
            print(f"   🥩 Probe[{k}]: {p.get('temp','?')}{u} → Target: {p.get('trgt','?')}{u}")
    
    d = reported.get("doorOpn")
    l = reported.get("lidOpn")
    if d is not None or l is not None:
        print(f"   🚪 Door: {'OPEN' if d else 'closed'} | Lid: {'OPEN' if l else 'closed'}")
    
    ssid = reported.get("ssid")
    if ssid:
        print(f"   📶 WiFi: {ssid} (RSSI: {reported.get('RSSI')})")
    print(f"   {'='*55}")
    
    print(f"\n   Raw JSON:\n{json.dumps(reported, indent=2)[:3000]}")


def main():
    print("=" * 60)
    print("🔥 Masterbuilt Gravity Series — PoC v4")
    print("=" * 60)
    
    email = os.getenv("MASTERBUILT_EMAIL") or input("\nMasterbuilt email: ").strip()
    password = os.getenv("MASTERBUILT_PASSWORD") or getpass.getpass("Masterbuilt password: ")
    
    # 1) CAS login
    auth = cas_login(email, password)
    
    # 2) Get devices
    devices = get_paired_devices(auth["token"])
    if not devices:
        sys.exit(1)
    
    # 3) IoT service account auth
    aws_creds = get_iot_credentials()
    
    # 4) Create certificate
    cert_info = create_iot_certificate(aws_creds)
    
    # 5) Attach policy for the device
    mac = devices[0]["macAddress"]
    device_name = devices[0].get("givenName", "unknown")
    thing_name = mac_to_thing_name(mac)
    print(f"\n   Using device: {device_name} (MAC: {mac})")
    print(f"   ThingName: {thing_name}")
    
    # Attach IoT policy — thingName must match what we subscribe to
    device_id = attach_policy(
        cert_arn=cert_info["certificateArn"],
        thing_name=thing_name,
    )
    
    # 6) Connect and read shadow
    try:
        connect_and_read_shadow(cert_info, thing_name, client_id=device_id)
    except Exception as e:
        print(f"   ❌ Failed: {e}")
    
    print("\n✅ Done!")


if __name__ == "__main__":
    main()
