#!/command/with-contenv sh
set -eu

SOURCE="/component/geocoded_tracker"
TARGET="/homeassistant/custom_components/geocoded_tracker"
PENDING="/data/companion_restart_required"

BUNDLED_VERSION="$(python3 -c 'import json; print(json.load(open("/component/geocoded_tracker/manifest.json", encoding="utf-8"))["version"])')"
INSTALLED_VERSION=""

if [ -f "$TARGET/manifest.json" ]; then
  INSTALLED_VERSION="$(python3 -c 'import json; print(json.load(open("/homeassistant/custom_components/geocoded_tracker/manifest.json", encoding="utf-8")).get("version", ""))' 2>/dev/null || true)"
fi

if [ "$INSTALLED_VERSION" != "$BUNDLED_VERSION" ]; then
  printf '%s' "$BUNDLED_VERSION" > "$PENDING"
fi

mkdir -p "$TARGET"
cp -R "$SOURCE"/. "$TARGET"/

exec python3 /app.py
