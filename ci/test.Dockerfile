# Unit tests + byte-compile. The build fails on any red, which is what makes the workflow a gate.
FROM python:3.13-alpine
WORKDIR /w
COPY custom_components custom_components
COPY tests tests
COPY poc.py poc.py
RUN python3 -m py_compile custom_components/masterbuilt/*.py
RUN pip install --no-cache-dir ruff==0.17.6 && ruff check --select F,E9,B custom_components tests poc.py
RUN python3 -m unittest discover -s tests -v -p "test_*.py"
