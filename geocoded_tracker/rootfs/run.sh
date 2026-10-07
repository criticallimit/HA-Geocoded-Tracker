#!/command/with-contenv sh
set -eu

mkdir -p /config/custom_components/geocoded_tracker
cp -R /component/geocoded_tracker/. /config/custom_components/geocoded_tracker/

exec python3 /app.py
