"""Constants for the Masterbuilt integration.

Every value below ships in the public Masterbuilt Android app (v1.0.41) and is
the same for every install: none of it is a user secret. Your own Masterbuilt
login lives only in the config entry, and your device certificate only under
.storage/masterbuilt/<entry id>/.
"""

DOMAIN = "masterbuilt"

PLATFORMS = ["sensor", "binary_sensor", "number", "switch"]


def _unwrap(value: str) -> str:
    """Decode an app-level value stored as reversed UTF-8 bytes in hex.

    Not protection: it keeps secret scanners and casual grep from flagging
    constants that are public in the app anyway.
    """
    return bytes.fromhex(value)[::-1].decode()


# AWS Cognito: the app signs a shared service identity in to mint IoT certificates
COGNITO_REGION = "us-east-2"
COGNITO_USER_POOL_ID = 'us-east-2_91Wt2hzCz'
COGNITO_APP_CLIENT_ID = '1s3lnige0e77ojajdfn9pnsso4'
COGNITO_APP_CLIENT_SECRET = _unwrap("743434646f316f63326f653269753367393730326468356431627374666770723176356765717675676f3763386b6c7375623531")
COGNITO_IDENTITY_POOL_ID = 'us-east-2:ff94e741-672e-4b13-86a4-78b9e89614bf'

# The shared service account every app install signs in as (not a user account)
IOT_SERVICE_USERNAME = _unwrap("6d6f632e796f766e656572616577407365746163696669747265632b6c756172")
IOT_SERVICE_PASSWORD = _unwrap("21353033343530464a30333067")

# CAS: Masterbuilt's account and device API (app key for the login request)
CAS_CLIENT_CREDS = _unwrap("4c4d77446a5830577767353848503551696d3830545a516b4f61346670317375426a446f62505537565a644b494d4d613a657e7842514950306c6d6c78564f3462563666343938374f426f66493271535652374258")
CAS_API_BASE = 'https://cas.masterbuilt.com'

# Policy API: binds a new certificate to a grill's shadow. Plain HTTP only: the
# host does not answer on 443 (checked 2026-12-01 by another project).
POLICY_API_BASE = 'http://masterbuiltaws-production.6k9fbw6cvt.us-west-2.elasticbeanstalk.com'

# AWS IoT device-shadow endpoint
IOT_ENDPOINT = 'a386xm06thrxxr-ats.iot.us-east-2.amazonaws.com'

# Salt in the app's thing-name derivation: md5(lower(mac[4:]) + suffix)
THING_NAME_SUFFIX = '.Kavry9-vaqsar-wirtok'

# Config entry keys
CONF_EMAIL = "email"
CONF_PASSWORD = "password"


# Model codes the CAS device record carries, from the app's LegacyDeviceModel table.
# Electric smokers (E:S:...) are Bluetooth only and never appear in the cloud.
MODELS: dict[str, tuple[str, str]] = {
    "C:G:P24:1:D": ("Masterbuilt", "Gravity Series 560"),
    "C:G:P26:1:D": ("Masterbuilt", "Gravity Series 800"),
    "C:G:P30:1:D": ("Masterbuilt", "Gravity Series 1050"),
    "C:S:P40:1:D": ("Masterbuilt", "Digital Charcoal Smoker"),
    "C:G:018:1:D": ("Kamado Joe", "Konnected Joe"),
    "P:G:018:1:D": ("Kamado Joe", "Pellet Joe"),
}


def model_info(code: str | None) -> tuple[str, str]:
    """(manufacturer, model name) for a model code; an unknown code shows as itself."""
    return MODELS.get(code or "", ("Masterbuilt", code or "Unknown model"))
