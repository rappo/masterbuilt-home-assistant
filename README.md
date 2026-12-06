# Masterbuilt Gravity Series — Home Assistant Integration

Custom Home Assistant integration for the **Masterbuilt Gravity Series** smokers/grills with WiFi connectivity. Provides real-time telemetry, remote temperature control, cook session tracking, and fire health monitoring via AWS IoT Core.

> **This is an unofficial, reverse-engineered integration.** It is not affiliated with or endorsed by Masterbuilt.

## Features

### Sensors
| Entity | Description |
|--------|-------------|
| **Chamber Temperature** | Real-time grill chamber temperature (~5s updates) |
| **Heat Target** | Current target temperature set on the grill |
| **Heat Intensity** | Fan speed / fire intensity level |
| **Probe 1–4** | Meat probe temperatures (dynamic — unavailable when probe not connected) |
| **Probe 1–4 Target** | Target temperatures per probe |
| **Fire Health** | Inferred fire/combustion status: Healthy, Check Fire, Struggling, Failing, Idle |
| **Probe 1–4 Session** | Cook session tracker: Idle, Cooking, Stalling, Approaching, Done, Concern |
| **Error** | Active controller codes decoded: `OK`, or e.g. `Err 4: Charcoal failed to ignite` (attributes: `codes`, `raw`) |
| **WiFi Signal** | RSSI signal strength (diagnostic, disabled by default) |
| **Firmware** | Current firmware version (diagnostic) |

### Controls
| Entity | Description |
|--------|-------------|
| **Target Temperature** | Set grill target temp (150–700°F, step 5) |
| **Probe 1–4 Target** | Set individual probe target temps (100–400°F) |

### Binary Sensors
| Entity | Description |
|--------|-------------|
| **Power** | Grill on/off |
| **Cooking** | Active cook session |
| **Heating** | Fire actively heating |
| **Door** | Door open/closed |
| **Lid** | Lid open/closed. Off by default: not all models report it (the Gravity 800 does not) |
| **At Temperature** | Chamber within 5°F (3°C) of its setpoint while powered — the margin the app notifies at |
| **Probe 1–4 At Temperature** | Probe within the same margin of its target (unavailable when unplugged, off without a target) |
| **Problem** | On while any controller error is active (see **Error**) |

### Switches
| Entity | Description |
|--------|-------------|
| **Power** | Turn the smoker on or off — matches Android app power control |
| **Door Sensor Override** | Tell the controller the hopper door reads closed, for a failed sensor. **Bypasses a safety interlock**, so off by default; its state is read back from the shadow |
| **Lid Sensor Override** | The same for the lid (off by default) |

### Error codes
The shadow's `errors` field has five slots; slot N holds N while the panel shows **Err N**:

| Code | Meaning |
|------|---------|
| Err 1 | Grill temperature probe not connected |
| Err 2 | Meat probe malfunction |
| Err 3 | Grill overheated |
| Err 4 | Charcoal failed to ignite (still under 150°F 10 min after power-on) |
| Err 5 | Meat probe above 300°F |

Meanings from Masterbuilt's Gravity troubleshooting table; Err 4 and Err 2 have both been seen on a Gravity 800. Any other code shows as `Err N: unknown code`.

### Smart Sensors

#### Fire Health (`sensor.<name>_fire_health`)
Infers fire/combustion health from the relationship between fan intensity and chamber temperature. No hardware sensor needed — pure software analysis.

| State | Meaning |
|-------|---------|
| **Healthy** | Temp at/near target, fan is managing fine |
| **Check Fire** | Fan running high, temp slightly below target |
| **Struggling** | Fan at 70%+, temp 15°F+ below target, trending down |
| **Failing** | Fan at 90%+, temp 30°F+ below target, dropping fast |
| **Idle** | Grill off or not cooking |

Attributes: `avg_intensity`, `temp_vs_target`, `temp_trend`, `max_intensity_seen`

Detects: low fuel, fire out, ash buildup, wet wood, airflow blockage.

#### Cook Session (`sensor.<name>_probe_N_session`)
Tracks each probe's cook progress with stall detection and ETA estimation.

| State | Meaning |
|-------|---------|
| **Idle** | Probe not connected or no target set |
| **Cooking** | Temp rising normally |
| **Stalling** | Temp hasn't moved >2°F in 5+ minutes (the brisket stall) |
| **Approaching** | Within 10°F of target |
| **Done** | Target reached |
| **Concern** | Chamber temp 40°F+ below its target — possible fire problem |

Attributes: `probe_temp`, `probe_target`, `degrees_remaining`, `peak_temp`, `session_minutes`, `est_minutes_remaining`

## Supported Hardware

### Tested Models
| Model | Code | Firmware | Status |
|-------|------|----------|--------|
| **Gravity Series 800** | `C:G:P26:1:D` | 3.0.01 | ✅ Fully tested |

### Expected Compatible
Any Masterbuilt Gravity Series grill with WiFi and the Masterbuilt app should work. The integration uses the same cloud API and AWS IoT infrastructure as the official app.

Known Gravity Series models:
- Gravity Series 560
- Gravity Series 800
- Gravity Series 1050
- Gravity Series Digital Charcoal Grill + Smoker

### Known Limitations
- **Lid sensor**: Not all models report `lidOpn` in the IoT shadow. The Gravity 800 does not — it only reports `doorOpn`.
- **Firmware updates**: The shadow exposes `update` and `trigger` fields for OTA firmware updates. These are intentionally not exposed in the UI for safety.
- **Temperature units**: The integration reads the grill's unit preference (`fah` field) and reports accordingly.

## Installation

### Prerequisites
- Home Assistant 2024.12 or newer
- A Masterbuilt account with at least one grill paired in the Masterbuilt app

### HACS (custom repository)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/rappo/masterbuilt` as an **Integration**.
2. Install **Masterbuilt Gravity Series**, then restart Home Assistant.

### Manual Installation

1. Copy the whole `custom_components/masterbuilt` folder (including `translations/` and `AmazonRootCA1.pem`) into `<config>/custom_components/`.
2. Restart Home Assistant.

3. Go to **Settings → Integrations → Add Integration → Masterbuilt Gravity Series**.

4. Enter your Masterbuilt account email and password.

5. The integration will:
   - Authenticate with the Masterbuilt CAS API
   - Discover your paired grills
   - Provision an IoT certificate (stored once per account, owner-only, under `.storage/masterbuilt/<entry id>/`)
   - Connect to AWS IoT Core via MQTT
   - Create entities for all discovered grills

## Architecture

```
┌──────────────┐     ┌─────────────┐     ┌──────────────────┐
│  Masterbuilt │────▶│  CAS API    │     │  Cognito         │
│  App / HA    │     │  (login +   │     │  (service acct   │
│              │     │   devices)  │     │   for IoT certs) │
└──────┬───────┘     └─────────────┘     └────────┬─────────┘
       │                                          │
       │  mTLS (permanent certificate)            │ one-time
       │                                          │
       ▼                                          ▼
┌──────────────────────────────────────────────────────────┐
│                    AWS IoT Core                          │
│                                                          │
│  MQTT Topics:                                            │
│  $aws/things/{thingName}/shadow/get/accepted             │
│  $aws/things/{thingName}/shadow/update/documents         │
│  $aws/things/{thingName}/shadow/update (write)           │
│                                                          │
│  thingName = MD5(mac[4:].lower() + ".Kavry9-vaqsar-wirtok")  │
└───────────────────────┬──────────────────────────────────┘
                        │
                        │ ~5s telemetry pushes
                        │
                  ┌─────▼─────┐
                  │   Grill   │
                  │ (firmware │
                  │  reports  │
                  │  shadow)  │
                  └───────────┘
```

### Data Flow
1. **Setup (one-time)**: CAS login → device discovery → Cognito SRP auth → IoT certificate provisioning → policy attachment
2. **Steady-state**: MQTT mTLS connection → shadow `update/documents` subscription → real-time entity updates
3. **Control**: HA entity change → shadow `desired` state publish → grill applies change

### Resilience
- **Certificate caching**: the IoT certificate is provisioned once per account and kept in `.storage/masterbuilt/<entry id>/certs/` (folder 0700, key 0600). The shadow policy is recorded per grill and retried at the next setup if Masterbuilt's policy API was down, so a grill paired later gets one too.
- **Device caching**: the device list is cached for 24 h; while fresh, setup needs no Masterbuilt login at all. If Masterbuilt is unreachable, an older cache is used.
- **Setup failures**: a rejected password starts Home Assistant's re-authentication prompt; an unreachable cloud is retried by Home Assistant with backoff instead of leaving the integration dead until a manual reload.
- **Grill on/off**: entities are available only while the grill itself has reported in the last 2 min, judged from the shadow's `metadata.reported` timestamps. A shadow fetched while the grill is off returns its last state, so a response alone does not mean the grill is on.
- **MQTT reconnection**: the connection is checked apart from the grill. With no shadow message for 60 s the heartbeat sends a `shadow/get`; an unanswered probe (45 s), a failed publish, or an interruption the SDK does not resume within 60 s rebuilds the connection with backoff. The logic and its tests are in `liveness.py` / `tests/test_liveness.py`; on 2026-12-04 a connection died silently and HA missed the grill for 55 h before this.

### Security Notes
- The integration uses the same shared provisioning account the Masterbuilt app ships with (see `const.py`); there is no per-user IoT credential. Those app-level values are stored wrapped, which keeps scanners quiet but is not protection: they are public in the app.
- Your own Masterbuilt email and password stay in the config entry; your device certificate stays in `.storage/masterbuilt/`, which Home Assistant backups include.
- Masterbuilt's policy API only answers on plain HTTP, so the request that binds a certificate to your grill's thing name crosses the network unencrypted. Anyone who learns a grill's thing name (or its MAC) could likely obtain control of it the same way, so do not post either publicly.
- MQTT connections look like the official app's (same certificate type, topics and mTLS).
- Nothing is sent anywhere but Masterbuilt's CAS and policy APIs and AWS (Cognito, IoT).

## Example Automations

### Cook Monitor (unified)
A single automation that handles all cook session events:

```yaml
alias: "Smokey: Cook Monitor"
mode: queued
max: 5
trigger:
  - platform: state
    entity_id: sensor.smokey_fire_health
    to: "Struggling"
    for: { minutes: 2 }
    id: fire
  - platform: state
    entity_id: sensor.smokey_probe_1_session
    to: "Stalling"
    for: { minutes: 30 }
    id: stall
  - platform: state
    entity_id: sensor.smokey_probe_1_session
    to: "Approaching"
    id: approaching
  - platform: state
    entity_id: sensor.smokey_probe_1_session
    to: "Done"
    id: done
condition:
  - condition: state
    entity_id: binary_sensor.smokey_power
    state: "on"
action:
  - choose:
      - conditions: [{ condition: trigger, id: fire }]
        sequence:
          - action: notify.mobile_app_your_phone
            data:
              title: "🔥 Fire {{ states('sensor.smokey_fire_health') }}"
              message: "Chamber {{ states('sensor.smokey_temperature') }}°F (target {{ states('sensor.smokey_heat_target') }}°F)"
      - conditions: [{ condition: trigger, id: stall }]
        sequence:
          - action: notify.mobile_app_your_phone
            data:
              title: "⏸️ Meat Stalling (30+ min)"
              message: "Probe at {{ trigger.to_state.attributes.probe_temp }}°F"
      - conditions: [{ condition: trigger, id: approaching }]
        sequence:
          - action: notify.mobile_app_your_phone
            data:
              title: "🎯 Almost Ready!"
              message: "{{ trigger.to_state.attributes.degrees_remaining }}°F to go"
      - conditions: [{ condition: trigger, id: done }]
        sequence:
          - action: notify.mobile_app_your_phone
            data:
              title: "✅ Meat is DONE!"
              message: "Hit {{ trigger.to_state.attributes.probe_temp }}°F in {{ trigger.to_state.attributes.session_minutes | int }} min"
```

## Development

### Project Structure
```
custom_components/masterbuilt/
├── __init__.py          # Setup: per-entry storage, retry/reauth on failure, platforms
├── config_flow.py       # Sign-in and re-authentication
├── const.py             # App-level constants from the Masterbuilt APK (secrets wrapped)
├── cognito_srp.py       # Pure-Python AWS Cognito SRP auth (no native deps)
├── masterbuilt_api.py   # CAS login, device discovery, IoT certificate and policies
├── storage.py           # Certificate and device-cache files (no HA imports, unit-tested)
├── coordinator.py       # MQTT connection, shadow state, reconnection
├── liveness.py          # Grill-online and connection-health decisions (no HA imports, unit-tested)
├── readings.py          # Values derived from the shadow: at-temperature, errors, units (unit-tested)
├── entity.py            # Shared base entity: device info, signals, availability, writes
├── sensor.py            # Temperatures, heat, errors, fire health, cook sessions
├── binary_sensor.py     # Power, cooking, heating, door, lid, at-temperature, problem
├── number.py            # Grill and probe target temperatures
├── switch.py            # Power, and the door/lid sensor overrides
├── AmazonRootCA1.pem    # AWS IoT's root CA, shipped instead of downloaded
├── manifest.json        # Integration metadata + pip requirements
├── strings.json         # UI strings (translations/en.json is the runtime copy)
└── translations/en.json
```

### Tests
```
python3 -m unittest discover -s tests -v
```
Stdlib only; `tests/` covers the pure logic (no Home Assistant install needed). CI runs them on every push (`.forgejo/workflows/test.yml`).

### Dependencies
- `boto3` — AWS SDK for Cognito and IoT certificate management
- `awsiotsdk` — AWS IoT MQTT client with mTLS support

No native C dependencies. The integration uses a pure-Python SRP implementation to avoid `pycognito`/`warrant` which require native builds unavailable on HAOS.

## Credits

Built by [rappo](https://github.com/rappo) with significant assistance from **Claude Opus 4.6** (Anthropic) — from APK reverse engineering and AWS IoT protocol analysis through to the pure-Python Cognito SRP implementation and fire health inference algorithm.

## License

This project is provided as-is for personal use. Use at your own risk.
