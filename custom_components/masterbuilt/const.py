"""Constants for Masterbuilt integration."""

DOMAIN = "masterbuilt"

# Platforms
PLATFORMS = ["sensor", "binary_sensor", "number", "switch"]

# AWS / Cognito (from APK v1.0.41)
COGNITO_REGION = "us-east-2"
COGNITO_USER_POOL_ID = "us-east-2_91Wt2hzCz"
COGNITO_APP_CLIENT_ID = "1s3lnige0e77ojajdfn9pnsso4"
COGNITO_APP_CLIENT_SECRET = "<COGNITO_APP_CLIENT_SECRET: wrapped in const.py>"
COGNITO_IDENTITY_POOL_ID = "us-east-2:ff94e741-672e-4b13-86a4-78b9e89614bf"

# Shared IoT service account (hardcoded in APK)
IOT_SERVICE_USERNAME = "<IOT_SERVICE_USERNAME: wrapped in const.py>"
IOT_SERVICE_PASSWORD = "<IOT_SERVICE_PASSWORD: wrapped in const.py>"

# CAS API
CAS_CLIENT_CREDS = "<CAS_CLIENT_CREDS: wrapped in const.py>"
CAS_API_BASE = "https://cas.masterbuilt.com"

# Policy API
POLICY_API_BASE = "http://masterbuiltaws-production.6k9fbw6cvt.us-west-2.elasticbeanstalk.com"

# AWS IoT
IOT_ENDPOINT = "a386xm06thrxxr-ats.iot.us-east-2.amazonaws.com"

# ThingName suffix (hardcoded in APK J1/f.smali)
THING_NAME_SUFFIX = ".Kavry9-vaqsar-wirtok"

# Config keys
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
