#!/bin/sh
set -eu

# Home Assistant Supervisor environment variables, including SUPERVISOR_TOKEN,
# are injected by the base image's with-contenv helper.
exec /usr/bin/with-contenv python3 /app.py
