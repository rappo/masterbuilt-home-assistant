# Masterbuilt Gravity Series — Cloud Integration

Reverse-engineered cloud protocol for the Masterbuilt Gravity Series smoker/grill.
Goal: Build a Home Assistant custom integration for real-time monitoring and control.

## Status

**✅ Full bidirectional control achieved** — live telemetry + remote control working.

### What works
- CAS API authentication (OAuth client credentials + user login)
- Paired device discovery (list grills, get MAC addresses)
- IoT certificate provisioning (via shared Cognito service account)
- IoT policy attachment (via Masterbuilt's Elastic Beanstalk API)
- MQTT connection (certificate-based mutual TLS)
- **Live telemetry** — temps, probes, heat, door/lid status every ~5s
- **Remote control** — set probe targets, grill temperature via shadow desired state

### ThingName Formula
```python
import hashlib
thing_name = hashlib.md5((mac[4:].lower() + ".Kavry9-vaqsar-wirtok").encode()).hexdigest()
```

### Architecture

```
User                  CAS API                  AWS IoT Core
 │                     │                         │
 │─ login ────────────▶│                         │
 │◀── JWT token ───────│                         │
 │─ get devices ──────▶│                         │
 │◀── [{mac, name}] ──│                         │
 │                     │                         │
 │      Cognito (service account)                │
 │─────── SRP auth ──────────────▶               │
 │◀────── id_token ──────────────│               │
 │─── get AWS creds (Identity Pool) ────▶        │
 │◀──── temp credentials ───────────────│        │
 │─── create certificate (IoT API) ────▶│        │
 │◀──── cert + key ────────────────────│        │
 │                                               │
 │      Policy API (Elastic Beanstalk)           │
 │─── attach policy ─────────────────────▶       │
 │◀──── 201 OK ──────────────────────────│       │
 │                                               │
 │─── MQTT connect (mTLS) ─────────────▶│        │
 │─── subscribe shadow topics ─────────▶│        │
 │◀──── device state (temp, probes) ───│        │
```

## Setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
./venv/bin/python poc.py
```

You'll be prompted for your Masterbuilt app email and password. The script will:
1. Authenticate with Masterbuilt's CAS API
2. List your paired devices
3. Provision an IoT certificate (cached in `./certs/`)
4. Connect to AWS IoT MQTT and read the device shadow

## Files

| File | Description |
|------|-------------|
| `poc.py` | Main proof-of-concept script |
| `NOTES.md` | Detailed reverse engineering notes |
| `requirements.txt` | Python dependencies |
| `certs/` | Generated IoT certificates (gitignored) |

## Next Steps

- [ ] Validate live shadow data (temperature, probes, heat)
- [ ] Test sending desired state (set temperature)
- [ ] Build Home Assistant custom component (`custom_components/masterbuilt`)
- [ ] Add BLE support as local fallback

## Credits

Protocol reverse-engineered from the Masterbuilt Android app (v1.0.41) via
static analysis of the decompiled APK.
