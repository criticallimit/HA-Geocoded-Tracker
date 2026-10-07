#!/command/with-contenv sh
set -eu

mkdir -p /homeassistant/custom_components/geocoded_tracker
cp -R /component/geocoded_tracker/. /homeassistant/custom_components/geocoded_tracker/

exec python3 /app.py
