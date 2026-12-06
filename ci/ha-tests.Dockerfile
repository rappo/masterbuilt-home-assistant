# Home Assistant tests: config flow, setup, entities and writes, run against a
# real HA core via pytest-homeassistant-custom-component (pinned; it pins HA,
# 2026.10.4 here). The build fails on any red.
FROM python:3.14-slim
WORKDIR /w
RUN pip install --no-cache-dir pytest-homeassistant-custom-component==0.13.375 boto3==1.44.19 awsiotsdk==1.31.0
COPY custom_components custom_components
COPY tests tests
COPY pytest.ini pytest.ini
RUN python -m pytest -q -p no:cacheprovider
