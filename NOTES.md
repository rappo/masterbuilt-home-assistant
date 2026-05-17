# Masterbuilt Gravity 800 — Reverse Engineering Notes

## Project Goal
Reverse engineer the Masterbuilt app (`app.masterbuilt` v1.0.41) to build a Home Assistant custom integration for the Gravity 800 smoker/grill.

## APK Source
- Pulled from user's phone via `adb pull`
- APK stored at `./masterbuilt.apk` (48MB)
- Extracted raw contents at `./apk_extracted/`
- Decoded smali at `a local apktool output folder`

## Architecture Overview
```
Phone App
  ├─ CAS REST API (https://cas.masterbuilt.com) — device mgmt, user profile, sessions
  │   └─ Auth: HTTP Basic (OAuth client creds) + Bearer token
  ├─ Cognito User Pool (us-east-2_91Wt2hzCz) — IoT service account auth
  │   └─ Shared service account: <IOT_SERVICE_USERNAME: wrapped in const.py>
  ├─ Cognito Identity Pool — temporary AWS credentials for cert creation
  │   └─ Auth role: Cognito_CertificateCreatorsIdentityPoolAuth_Role
  ├─ Policy API (Elastic Beanstalk) — attach IoT policy to certificate
  │   └─ POST /aws/policy with @SerializedName field names
  └─ AWS IoT MQTT — real-time device shadow (state + control)
      └─ Auth: X.509 certificate (created per-install via CreateKeysAndCertificate)
```

## Complete Auth Flow (as discovered)
```
1. User Login: POST cas.masterbuilt.com/api/v1/auth/login
   - Auth: Basic <base64(clientId:clientSecret)>
   - Body: {username, password}
   - Returns: {token: <CAS JWT>}
   
2. Service Account Cognito Auth:
   - Pool: us-east-2_91Wt2hzCz (from awsconfiguration.json)
   - Username: <IOT_SERVICE_USERNAME: wrapped in const.py> (hardcoded in APK)
   - Password: <IOT_SERVICE_PASSWORD: wrapped in const.py> (hardcoded in APK)
   - Returns: Cognito ID token
   
3. AWS Temp Credentials:
   - Cognito Identity Pool: us-east-2:ff94e741-672e-4b13-86a4-78b9e89614bf
   - Logins: {cognito-idp...us-east-2_91Wt2hzCz: id_token}
   - Returns: AccessKeyId, SecretKey, SessionToken
   
4. Certificate Creation:
   - iot.create_keys_and_certificate(setAsActive=True)
   - Returns: certificatePem, keyPair, certificateArn
   
5. Policy Attachment:
   - POST masterbuiltaws-production...elasticbeanstalk.com/aws/policy
   - Body: {
       aws_iot_thing_name: <thingName (MD5 hash, see below)>,
       aws_iot_certificate_arn: <cert ARN>,
       client_device_id: <random hex, used as MQTT client ID>
     }
   - Returns: 201
   
6. MQTT Connect:
   - Endpoint: a386xm06thrxxr-ats.iot.us-east-2.amazonaws.com
   - Auth: mTLS (certificate from step 4)
   - Client ID: same as client_device_id from step 5
   - ThingName: MD5(MAC[4:].lower() + ".Kavry9-vaqsar-wirtok")
```

### ThingName Derivation (CRITICAL)
The IoT thingName is NOT the raw MAC address. The app (J1/f.o()) transforms it:
```python
import hashlib
intermediate = mac[4:].lower() + ".Kavry9-vaqsar-wirtok"  # strip 4-char prefix, append suffix
thing_name = hashlib.md5(intermediate.encode()).hexdigest()  # MD5 hash

# Example: MAC "4248a1b2c3d4e5f6"
# intermediate = "a1b2c3d4e5f6.Kavry9-vaqsar-wirtok"
# thing_name = "0123456789abcdef0123456789abcdef"
```
Discovered via `adb logcat` — the app logs the actual MQTT topic it subscribes to.
The suffix ".Kavry9-vaqsar-wirtok" is hardcoded in the APK (J1/f.smali).

## Extracted Credentials (Universal — same for all app installs)

### CAS API OAuth Client Credentials
```
Raw: <CAS_CLIENT_CREDS: wrapped in const.py>
Client ID: XB7RVSq2IfoBO7894f6Vb4OVxlml0PIQBx~e
Client Secret: aMMIKdZV7UPboDjBus1pf4aOkQZT08miQ5PH85gwW0XjDwML
Usage: Authorization: Basic <base64(raw)>
```

### IoT Service Account (hardcoded in APK g.smali line 247/251)
```
Username: <IOT_SERVICE_USERNAME: wrapped in const.py>
Password: <IOT_SERVICE_PASSWORD: wrapped in const.py>
Pool: us-east-2_91Wt2hzCz
```
Used by ALL app installs to create IoT certificates. Not a user account.

### AWS Cognito Configuration
```json
{
  "CredentialsProvider": {
    "CognitoIdentity": {
      "PoolId": "us-east-2:ff94e741-672e-4b13-86a4-78b9e89614bf",
      "Region": "us-east-2"
    }
  },
  "CognitoUserPool": {
    "PoolId": "us-east-2_91Wt2hzCz",
    "AppClientId": "1s3lnige0e77ojajdfn9pnsso4",
    "AppClientSecret": "<COGNITO_APP_CLIENT_SECRET: wrapped in const.py>",
    "Region": "us-east-2"
  }
}
```

### AWS IoT MQTT Endpoint
```
a386xm06thrxxr-ats.iot.us-east-2.amazonaws.com
```
Can be discovered dynamically via `iot:DescribeEndpoint` (if IAM policy allows).

## REST API Endpoints (base: https://cas.masterbuilt.com)

| Method | Endpoint | Auth | Purpose |
|--------|----------|------|---------|
| POST | `/api/v1/auth/login` | Basic | Login (returns tokens) |
| POST | `/api/v1/auth/refresh` | Basic | Refresh token |
| POST | `/api/v1/auth/password-reset` | Basic | Password reset |
| GET | `/api/v1/user/me` | Bearer | User profile |
| GET | `/api/v1/paired-device` | Bearer | List paired devices |
| GET | `/api/v1/paired-device/{macAddress}` | Bearer | Device details |
| GET | `/api/v1/paired-device/{macAddress}/sessions/{id}` | Bearer | Cooking session |
| GET | `/api/v1/paired-device/{macAddress}/sessions/last` | Bearer | Last session |
| PUT | `/api/v1/paired-device/position` | Bearer | Reorder devices |
| POST | `/api/v1/push-notification-token/{deviceId}` | Bearer | Register push token |
| GET | `/api/v1/recipe` | Bearer | List recipes |
| GET | `/api/v1/recipe/{recipeId}` | Bearer | Get recipe |

Policy API: `http://masterbuiltaws-production.6k9fbw6cvt.us-west-2.elasticbeanstalk.com/`

### Policy API (Elastic Beanstalk)
Endpoint: `POST /aws/policy`

**CRITICAL**: The JSON field names use `@SerializedName` annotations that differ from the Kotlin field names:
| Kotlin field | JSON key (wire format) | Value |
|---|---|---|
| `thingName` | `aws_iot_thing_name` | ThingName (MD5 hash — see derivation above) |
| `certificateArn` | `aws_iot_certificate_arn` | Full ARN from cert creation |
| `deviceId` | `client_device_id` | Random hex string (simulates Android device ID) |

## Auth Flow Discovery

### What we learned:
1. **CAS API login uses HTTP Basic auth** — not direct Cognito SRP from the client
2. The Basic auth header encodes the OAuth client ID:secret
3. POST `/api/v1/auth/login` with `{"username": "...", "password": "..."}` body
4. Response likely contains a JWT/bearer token AND possibly Cognito tokens
5. The `login` field in UserDTO is separate from `email` — Cognito username may differ from email
6. First attempt with direct Cognito SRP using email failed: "User does not exist"

### Key files in decoded smali:
- `com/mb/data/datasources/storage/remote/cas/a.smali` — HTTP interceptor with Basic auth
- `com/mb/data/datasources/storage/remote/cas/models/auth/AuthCredentialsDTO.smali` — username/password DTO
- `com/mb/data/datasources/storage/remote/cas/models/auth/UserDTO.smali` — user model (login, email, firstName, etc.)
- `com/mb/data/datasources/aws/connection/b.smali` — MQTT connection manager (IoT endpoint, cert mgmt)
- `com/mb/data/datasources/aws/state/DeviceAWSShadowDTO.smali` — device shadow model

## Device Shadow Data Model (AWS IoT)

### Topics (confirmed via live testing)
- Get shadow: `$aws/things/{thingName}/shadow/get` → response on `get/accepted`
- Subscribe updates: `$aws/things/{thingName}/shadow/update/accepted`
- Subscribe live docs: `$aws/things/{thingName}/shadow/update/documents`
- Set desired state: Publish to `$aws/things/{thingName}/shadow/update`
- thingName = MD5(MAC[4:].lower() + ".Kavry9-vaqsar-wirtok")

### Writing State (Control)
Publish to `$aws/things/{thingName}/shadow/update` with desired state:
```json
{"state": {"desired": {"probes": {"p1": {"trgt": 203}}}}}  // Set probe target
{"state": {"desired": {"heat": {"t2": {"trgt": 250}}}}}     // Set grill temp
```
The grill picks up the delta, applies it, and reports back the new state.
Shadow clears `desired` once the grill's `reported` matches.

### DeviceAWSShadowDTO
| Field | Type | Description |
|-------|------|-------------|
| model | String | Device model |
| vers | String | Firmware version |
| update | Integer | Update flag |
| trigger | Integer | Trigger state |
| mac | String | MAC address |
| pwrOn | Boolean | Power on/off |
| fah | Boolean | Fahrenheit mode |
| engaged | Boolean | Actively cooking |
| doorOpn | Boolean | Door open |
| mainTemp | Double | Main chamber temp |
| ssid | String | WiFi SSID |
| RSSI | Integer | WiFi signal |
| heat | Map<String, HeatSourceDTO> | Heat sources |
| probes | Map<String, MeatProbeDTO> | Probe readings |
| errors | List | Error codes |
| timers | Map<String, TimerDTO> | Timers |
| lidOpn | Boolean | Lid open |
| notifications | NotificationsDTO | Alert thresholds |
| accs | AccessoryDTO | Accessory state |

### HeatSourceDTO
| Field | Type | Description |
|-------|------|-------------|
| trgt | Double | Target temp |
| min | Double | Min range |
| max | Double | Max range |
| intensity | Double | Fan intensity |
| heating | Boolean | Heating active |

### MeatProbeDTO
| Field | Type | Description |
|-------|------|-------------|
| temp | Double | Current temp |
| trgt | Double | Target temp |

### TimerDTO
| Field | Type | Description |
|-------|------|-------------|
| current | Integer | Elapsed seconds |
| trgt | Integer | Target seconds |
| paused | Boolean | Paused |

### NotificationsDTO
| Field | Type | Description |
|-------|------|-------------|
| high_temp | Integer | High temp alert |
| low_temp | Integer | Low temp alert |

### AccessoryDTO
| Field | Type | Description |
|-------|------|-------------|
| mode | Integer | Accessory mode |

## BLE (Alternative — local, monitor only)
| Item | Value |
|------|-------|
| Service UUID | `426f7567-6854-6563-2d57-65694c69fff0` |
| Characteristic UUID | `426f7567-6854-6563-2d57-65694c69fff4` |
| Temp parsing | `uint16 = (byte[3] << 8) \| byte[4]` |
| Limit | 1 BLE connection at a time |

## Progress Log

### 2026-05-17
- Pulled APK from phone via adb
- Extracted and decoded APK (apk-mitm for smali, unzip for raw)
- apk-mitm rebuild failed (apktool too old for SDK 36 `intentMatchingFlags` attribute)
- Static analysis via `strings` on dex files + smali grep found ALL credentials and endpoints
- Discovered CAS API uses Basic auth (not direct Cognito from client)
- First Cognito SRP auth attempt failed — "User does not exist" — because CAS manages users in a DIFFERENT pool (us-east-2_6giGBjgqg) than awsconfiguration.json references
- CAS JWT `iss` field reveals server-side pool: us-east-2_6giGBjgqg
- Discovered hardcoded IoT service account in g.smali (<IOT_SERVICE_USERNAME: wrapped in const.py> / <IOT_SERVICE_PASSWORD: wrapped in const.py>)
- Service account authenticates with Cognito User Pool us-east-2_91Wt2hzCz ✅
- Identity Pool grants authenticated role: Cognito_CertificateCreatorsIdentityPoolAuth_Role
- CreateKeysAndCertificate succeeds with authenticated credentials ✅
- Policy API field names discovered via @SerializedName annotations in AttachPolicyRequestDTO.smali ✅
- Policy attachment succeeds (HTTP 201) ✅
- MQTT connection established with certificate-based mTLS ✅
- client_id = client_device_id from policy API call
- Shadow 404: thingName was wrong (raw MAC doesn't match IoT Thing registry)
- Discovered J1/f.o() transform: MAC[4:].lower() + ".Kavry9-vaqsar-wirtok"
- Used `adb logcat` to capture actual MQTT topic from the running app
- **thingName = MD5 hash of the intermediate string** ✅
- **Live shadow data received** — full grill telemetry streaming every ~5s ✅
- **Write control confirmed** — set probe target temp from 200→203°F ✅
- Full bidirectional control achieved: read temps, probes, door/lid + set targets

### Confirmed Shadow Data (from live grill)
```json
{
  "model": "C:G:P26:1:D",
  "vers": "3.0.01",
  "mac": "a1b2c3d4e5f6",
  "pwrOn": true,
  "fah": true,
  "engaged": true,
  "doorOpn": false,
  "mainTemp": 224,
  "heat": {
    "t2": {"heating": true, "intensity": 4, "trgt": 225, "max": 700, "min": 150},
    "t1": {"heating": false},
    "t3": {"heating": false},
    "t4": {"heating": false}
  },
  "probes": {
    "p1": {"temp": 111, "trgt": 203},
    "p2": null, "p3": null, "p4": null
  },
  "errors": [0, 0, 0, 0, 0],
  "timers": null,
  "ssid": "my-wifi",
  "RSSI": -42
}
```

### Key Clarifications

**Probe Mapping**: `mainTemp` is the grill/chamber temperature (separate sensor). 
`probes.p1`–`p4` are the 4 meat probe ports. With only 1 probe plugged in,
only `p1` has data; the rest are `null`. The grill has 4 probe ports + the
built-in chamber temp sensor.

**`update` / `trigger` fields**: These are firmware update flags:
- `update: 0` = no update available, `1` = update available
- `trigger: 1` = start firmware update (write via desired state)
- The app's "auto-update" toggle is an app-side preference stored locally
  (`updateFirmwareSessionCheck`), not a shadow field. Cannot be controlled via IoT.

**Door/Lid Override**: The door (`doorOpn`) and lid (`lidOpn`) sensors are known
failure points. Since these are shadow fields, we can write:
```json
{"state": {"desired": {"doorOpn": false}}}
```
This tells the controller the door is closed, bypassing a faulty sensor.
Set to `null` to clear the override and return to normal sensor behavior.
HA integration exposes this as a switch under device config.
