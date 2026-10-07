#!/command/with-contenv sh
set -eu

SOURCE="/component/geocoded_tracker"
COMPONENT_ROOT="/homeassistant/custom_components"
TARGET="$COMPONENT_ROOT/geocoded_tracker"
STAGE="$COMPONENT_ROOT/.geocoded_tracker.new"
BACKUP="$COMPONENT_ROOT/.geocoded_tracker.previous"
PENDING="/data/companion_restart_required"

# Do not silently install into the container if the config mount is missing.
if [ ! -d /homeassistant ]; then
  echo "Home Assistant config mount /homeassistant is missing" >&2
  exit 1
fi

# Validate the bundled companion integration before touching the installed copy.
python3 - <<'PY'
import ast
import json
from pathlib import Path

root = Path("/component/geocoded_tracker")

required = (
    "__init__.py",
    "config_flow.py",
    "const.py",
    "geocoder.py",
    "manifest.json",
    "repairs.py",
    "sensor.py",
    "strings.json",
    "translations/de.json",
    "translations/en.json",
)

for name in required:
    path = root / name
    if not path.is_file():
        raise SystemExit(f"Missing companion file: {path}")

for path in root.rglob("*.py"):
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

for path in [
    root / "manifest.json",
    root / "strings.json",
    *(root / "translations").glob("*.json"),
]:
    json.loads(path.read_text(encoding="utf-8"))

manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
if manifest.get("domain") != "geocoded_tracker":
    raise SystemExit("Invalid companion manifest domain")
if not manifest.get("version"):
    raise SystemExit("Companion manifest has no version")

const_tree = ast.parse((root / "const.py").read_text(encoding="utf-8"))
runtime_version = None
for node in const_tree.body:
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "VERSION"
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    ):
        runtime_version = node.value.value
        break

if runtime_version != manifest["version"]:
    raise SystemExit(
        f"Companion version mismatch: manifest={manifest['version']} "
        f"runtime={runtime_version}"
    )
PY

BUNDLED_VERSION="$(python3 -c 'import json; print(json.load(open("/component/geocoded_tracker/manifest.json", encoding="utf-8"))["version"])')"
INSTALLED_VERSION=""

if [ -f "$TARGET/manifest.json" ]; then
  INSTALLED_VERSION="$(python3 -c 'import json; print(json.load(open("/homeassistant/custom_components/geocoded_tracker/manifest.json", encoding="utf-8")).get("version", ""))' 2>/dev/null || true)"
fi

# Stage a complete copy first. This avoids leaving a partially updated
# custom component behind if copying fails.
mkdir -p "$COMPONENT_ROOT"
rm -rf "$STAGE" "$BACKUP"
cp -R "$SOURCE" "$STAGE"

if [ -d "$TARGET" ]; then
  mv "$TARGET" "$BACKUP"
fi

if mv "$STAGE" "$TARGET"; then
  rm -rf "$BACKUP"
else
  rm -rf "$STAGE"
  if [ -d "$BACKUP" ]; then
    mv "$BACKUP" "$TARGET"
  fi
  exit 1
fi

if [ "$INSTALLED_VERSION" != "$BUNDLED_VERSION" ]; then
  printf '%s' "$BUNDLED_VERSION" > "$PENDING"
  echo "Installed companion $BUNDLED_VERSION; restart Home Assistant Core once."
fi

exec python3 /app.py
