# Masterbuilt for Home Assistant

<img width="1214" height="240" alt="image" src="https://github.com/user-attachments/assets/208daa0b-6e3e-4818-bc38-e815e6da0777" />

Monitor and control Masterbuilt Wi-Fi grills (Gravity Series 560, 800, 1050) from Home Assistant: live temperatures, setpoints, power, error codes, fire health and cook progress. It connects to the same cloud as the Masterbuilt app (AWS IoT, push updates about every 5 s), so the grill needs Wi-Fi, not Bluetooth.

> Unofficial and reverse-engineered from the Masterbuilt Android app. Not affiliated with or endorsed by Masterbuilt.

## Supported devices

Model codes come from the app's device table; the device page in Home Assistant shows the model name and its code.

| Device | Model code | Status |
|---|---|---|
| Gravity Series 800 | `C:G:P26:1:D` | ✅ Tested (firmware 3.0.01) |
| Gravity Series 560 | `C:G:P24:1:D` | Expected to work: same controller and cloud data as the 800 |
| Gravity Series 1050 | `C:G:P30:1:D` | Expected to work, same reason |
| Digital Charcoal Smoker | `C:S:P40:1:D` | Probably works (same cloud); untested |
| Kamado Joe Konnected Joe, Pellet Joe | `C:G:018:1:D`, `P:G:018:1:D` | Unknown: same backend, but they may report fields this integration does not read |
| Masterbuilt Bluetooth electric smokers | `E:S:30:…` | ❌ Bluetooth only, never in the cloud |

Newer, cloud-configured models (smoke-on-demand, broiler and accessory settings) may connect, but those features are not exposed. If you run an untested model, an issue with your results and the model code from the device page helps.

## Installation

Requires Home Assistant 2024.12 or newer and a Masterbuilt account with the grill paired in the Masterbuilt app.

**HACS:** HACS → ⋮ → **Custom repositories** → add `https://github.com/rappo/masterbuilt-home-assistant` as an **Integration** → download **Masterbuilt** → restart Home Assistant.

**Manual:** copy `custom_components/masterbuilt` (including `translations/` and `AmazonRootCA1.pem`) into `<config>/custom_components/` and restart.

Then **Settings → Devices & services → Add integration → Masterbuilt** and sign in with your Masterbuilt app email and password. Every grill on the account becomes a device. If the password later changes, Home Assistant asks for the new one.

## Entities

Entity IDs follow the grill's name in the app, e.g. `sensor.smokey_chamber_temperature`. Temperatures use the unit the grill is set to (°F or °C). Everything is unavailable while the grill is off or has not reported for 2 minutes.

### Sensors
| Entity | Description |
|---|---|
| Chamber Temperature | Grill chamber temperature |
| Heat Target | Chamber setpoint |
| Heat Intensity | Fan / fire intensity |
| Probe 1–4, Probe 1–4 Target | Meat probe temperature and target; unavailable while the probe is unplugged |
| Error | Active controller codes decoded, e.g. `OK` or `Err 4: Charcoal failed to ignite` (attributes `codes`, `raw`) |
| Fire Health | Inferred fire state, see below |
| Probe 1–4 Session | Inferred cook progress per probe, see below |
| Firmware | Controller firmware (diagnostic) |
| WiFi Signal | RSSI (diagnostic, disabled by default) |

### Binary sensors
| Entity | Description |
|---|---|
| Power | Grill on |
| Cooking | Controller is running a cook (`engaged`) |
| Heating | Fire actively heating |
| Door | Hopper door open |
| Lid | Lid open. Disabled by default: the Gravity 800 never reports a lid |
| At Temperature | Chamber within 5°F (3°C) of its setpoint while on, the margin the app notifies at |
| Probe 1–4 At Temperature | Probe within the same margin of its target; unavailable when unplugged, off without a target |
| Problem | On while any controller error is active |

### Controls
| Entity | Description |
|---|---|
| Power (switch) | Turn the grill on or off, like the app's power button |
| Target Temperature (number) | Chamber setpoint, 150–700°F in steps of 5 (the grill's own limits win where it reports them) |
| Probe 1–4 Target (number) | Probe target, 100–400°F |
| Door / Lid Sensor Override (switch) | Tell the controller the door or lid reads closed, for a failed sensor. **Bypasses a safety interlock**, so disabled by default. Its state is read back from the grill, so it stays accurate across restarts |

A change that cannot reach the grill shows an error instead of pretending it worked. Firmware-update fields (`update`, `trigger`) are deliberately not exposed.

### Error codes
| Code | Meaning |
|---|---|
| Err 1 | Grill temperature probe not connected |
| Err 2 | Meat probe malfunction |
| Err 3 | Grill overheated |
| Err 4 | Charcoal failed to ignite (under 150°F 10 min after power-on) |
| Err 5 | Meat probe above 300°F |

From Masterbuilt's Gravity troubleshooting table; Err 2 and Err 4 have been seen on a Gravity 800. Any other code shows as `Err N: unknown code`.

### Fire Health
Compares fan intensity with chamber temperature over the last ~2.5 minutes, relative to the highest intensity the grill has used. Catches low fuel, a dying fire, ash buildup and blocked airflow. Thresholds below are in °F and scale for °C.

| State | Meaning |
|---|---|
| Healthy | At or near target |
| Check Fire | Fan at 70%+ of max, chamber 5°F+ below target |
| Struggling | Fan at 70%+, 15°F+ below target and falling |
| Failing | Fan at 90%+, 30°F+ below target and falling fast |
| Idle | Grill off or not cooking |

Attributes: `avg_intensity`, `temp_vs_target`, `temp_trend`, `max_intensity_seen`.

### Probe Session
| State | Meaning |
|---|---|
| Idle | Probe unplugged or no target |
| Cooking | Rising normally |
| Stalling | Moved 2°F or less in 5+ minutes (the stall) |
| Approaching | Within 10°F of target |
| Done | Target reached |
| Concern | Chamber 40°F+ below its setpoint, possible fire problem |

Attributes: `probe_temp`, `probe_target`, `degrees_remaining`, `peak_temp`, `session_minutes`, `est_minutes_remaining`.

## Example automation

```yaml
alias: "Smokey: cook monitor"
mode: queued
triggers:
  - trigger: state
    entity_id: sensor.smokey_fire_health
    to: Struggling
    for: { minutes: 2 }
    id: fire
  - trigger: state
    entity_id: sensor.smokey_probe_1_session
    to: Stalling
    for: { minutes: 30 }
    id: stall
  - trigger: state
    entity_id: sensor.smokey_probe_1_session
    to: Done
    id: done
  - trigger: state
    entity_id: binary_sensor.smokey_problem
    to: "on"
    id: error
conditions:
  - condition: state
    entity_id: binary_sensor.smokey_power
    state: "on"
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: >-
        {{ {'fire': '🔥 Fire struggling', 'stall': '⏸️ Stalled 30 min',
            'done': '✅ Probe 1 done', 'error': '⚠️ Grill error'}[trigger.id] }}
      message: >-
        {% if trigger.id == 'error' %}{{ states('sensor.smokey_error') }}
        {% else %}Chamber {{ states('sensor.smokey_chamber_temperature') }}°,
        probe 1 {{ states('sensor.smokey_probe_1') }}°{% endif %}
```

## How it works

1. **Setup:** signs in to Masterbuilt's account API (CAS) to list the account's grills, then mints an AWS IoT certificate once, using the shared provisioning identity the app itself uses, and attaches each grill's shadow policy.
2. **Running:** one MQTT connection (mutual TLS) subscribes to each grill's device shadow; the grill pushes its state about every 5 s.
3. **Control:** a change is published as the shadow's `desired` state, which the grill applies and then reports back.

**Resilience**
- The certificate is stored per account in `.storage/masterbuilt/<entry id>/` (folder 0700, key 0600). A grill whose policy could not be attached is retried at the next setup, so a grill paired later works too.
- The grill list is cached for 24 h, so a restart needs no Masterbuilt login; if Masterbuilt is down, an older cache is used.
- A rejected password opens Home Assistant's re-authentication prompt; any other setup failure is retried with backoff.
- "Grill online" comes from the grill's own report timestamps, not from the cloud answering (the cloud keeps returning the last state of a grill that is off).
- The connection is checked separately from the grill: after 60 s with no message it asks for the shadow, and an unanswered request (45 s), a failed publish or an interruption that does not resume within 60 s rebuilds the connection. Before this, a silently dead connection once went unnoticed for 55 h.

**Security**
- The provisioning identity and app keys in `const.py` are the app's own, the same for every install. They are stored wrapped, which is not protection: they are public in the app.
- Your email and password stay in the config entry, your certificate in `.storage/masterbuilt/`; both are in Home Assistant backups.
- Masterbuilt's policy API only answers over plain HTTP, and a grill's cloud name is derived from its MAC address. Anyone who learns a grill's MAC could likely gain control of it the same way, so don't post it.
- Nothing is sent anywhere but Masterbuilt's APIs and AWS (Cognito, IoT).

## Development

```
custom_components/masterbuilt/
├── __init__.py         setup: per-account storage, retry and re-authentication
├── config_flow.py      sign-in and re-authentication
├── const.py            app constants (secrets wrapped) and the model table
├── masterbuilt_api.py  CAS login, grill list, IoT certificate and policies
├── cognito_srp.py      pure-Python Cognito SRP (no native dependencies, works on HAOS)
├── storage.py          certificate and grill-list files
├── coordinator.py      MQTT connection, shadow state, reconnection
├── liveness.py         grill-online and connection-health decisions
├── readings.py         values derived from the shadow: at-temperature, errors, units
├── entity.py           shared base entity
├── sensor.py, binary_sensor.py, number.py, switch.py
└── AmazonRootCA1.pem   AWS IoT root CA, shipped instead of downloaded
```

`storage.py`, `liveness.py` and `readings.py` have no Home Assistant imports and are unit-tested on their own.

```bash
python3 -m unittest discover -s tests      # pure logic, stdlib only
python3 -m pytest                          # against Home Assistant (pytest-homeassistant-custom-component)
```

CI runs both, plus HACS validation, on every push (`.github/workflows/test.yml`). `poc.py` is a standalone script for poking at the cloud API outside Home Assistant (`requirements.txt`); `NOTES.md` has the reverse-engineering notes.

## Credits

Built by [rappo](https://github.com/rappo) with Claude (Anthropic): APK analysis, the AWS IoT protocol, the Cognito SRP implementation and the fire-health logic.

## License

[MIT](LICENSE). Use at your own risk: this talks to a live grill through an unofficial API.
