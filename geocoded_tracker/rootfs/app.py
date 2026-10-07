#!/usr/bin/env python3
"""HA Geocoded Tracker Home Assistant app."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

OPTIONS_FILE = Path("/data/options.json")
CACHE_FILE = Path("/data/cache.json")
CORE_API = "http://supervisor/core/api"
SUPERVISOR_API = "http://supervisor"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
USER_AGENT = (
    "HA-Geocoded-Tracker/0.1.13 "
    "(https://github.com/criticallimit/HA-Geocoded-Tracker)"
)
EARTH_RADIUS_METERS = 6_371_000.0
NOMINATIM_MIN_INTERVAL = 1.1
TRACKER_SCAN_INTERVAL_SECONDS = 30
GPS_JITTER_THRESHOLD_METERS = 5.0

LOG = logging.getLogger("geocoded_tracker")

STATUS_LOCK = threading.Lock()
STATUS: dict[str, Any] = {
    "trackers": {},
    "available_extra_trackers": [],
    "last_scan": None,
    "error": None,
    "companion_status": "unknown",
}


class AppError(Exception):
    """Application-level error."""


def load_options() -> dict[str, Any]:
    """Load Supervisor app options."""
    defaults = {
        "extra_trackers": [],
        "log_level": "info",
    }
    try:
        with OPTIONS_FILE.open("r", encoding="utf-8") as file:
            loaded = json.load(file)
    except (OSError, ValueError):
        return defaults
    defaults.update(loaded if isinstance(loaded, dict) else {})
    return defaults


def write_options_file(options: dict[str, Any]) -> None:
    """Write options locally after Supervisor accepted them."""
    tmp = OPTIONS_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as file:
        json.dump(options, file, ensure_ascii=False, indent=2)
    tmp.replace(OPTIONS_FILE)


def load_cache() -> dict[str, Any]:
    """Load persistent cache."""
    try:
        with CACHE_FILE.open("r", encoding="utf-8") as file:
            data = json.load(file)
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {"trackers": {}, "last_nominatim_request_epoch": 0.0}


def save_cache(cache: dict[str, Any]) -> None:
    """Persist cache atomically."""
    tmp = CACHE_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as file:
        json.dump(cache, file, ensure_ascii=False, indent=2)
    tmp.replace(CACHE_FILE)


def setup_logging(level: str) -> None:
    """Configure logging."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )


def request_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 20,
) -> Any:
    """Perform an HTTP request and decode JSON."""
    body = None
    final_headers = {"Accept": "application/json"}
    if headers:
        final_headers.update(headers)

    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        final_headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        url,
        data=body,
        headers=final_headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")[:500]
        raise AppError(f"HTTP {err.code} for {url}: {detail}") from err
    except urllib.error.URLError as err:
        raise AppError(f"Request failed for {url}: {err}") from err

    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError as err:
        raise AppError(f"Invalid JSON returned by {url}") from err


def core_headers() -> dict[str, str]:
    """Build Home Assistant Core API headers."""
    token = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HASSIO_TOKEN")
    if not token:
        available = ", ".join(sorted(key for key in os.environ if "TOKEN" in key))
        detail = f" Available token variables: {available}" if available else ""
        raise AppError("Supervisor API token is not available." + detail)
    return {"Authorization": f"Bearer {token}"}


def get_states() -> list[dict[str, Any]]:
    """Read all Home Assistant states."""
    data = request_json(f"{CORE_API}/states", headers=core_headers())
    if not isinstance(data, list):
        raise AppError("Home Assistant returned an unexpected states response")
    return data


def get_ha_config() -> dict[str, Any]:
    """Read Home Assistant configuration."""
    data = request_json(f"{CORE_API}/config", headers=core_headers())
    return data if isinstance(data, dict) else {}


def get_app_info() -> dict[str, Any]:
    """Read this app's Supervisor metadata."""
    data = request_json(
        f"{SUPERVISOR_API}/addons/self/info",
        headers=core_headers(),
    )
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        return data["data"]
    return data if isinstance(data, dict) else {}


def save_app_options(options: dict[str, Any]) -> None:
    """Persist app options through the Supervisor API."""
    request_json(
        f"{SUPERVISOR_API}/addons/self/options",
        method="POST",
        headers=core_headers(),
        payload={"options": options},
    )


def ensure_companion_integration() -> bool:
    """Try to create the companion config entry after Home Assistant loaded it."""
    try:
        result = request_json(
            f"{CORE_API}/config/config_entries/flow",
            method="POST",
            headers=core_headers(),
            payload={
                "handler": "geocoded_tracker",
                "show_advanced_options": False,
            },
        )
    except AppError as err:
        LOG.info(
            "Companion integration is not active yet; a Home Assistant Core "
            "restart is required after the app update: %s",
            err,
        )
        with STATUS_LOCK:
            STATUS["companion_status"] = "restart_required"
        return False

    if isinstance(result, dict):
        result_type = str(result.get("type") or "")
        reason = str(result.get("reason") or "")
        if result_type == "abort" and reason == "single_instance_allowed":
            with STATUS_LOCK:
                STATUS["companion_status"] = "active"
            return True
        if result_type == "create_entry":
            with STATUS_LOCK:
                STATUS["companion_status"] = "active"
            LOG.info("Companion integration configured automatically")
            return True

    with STATUS_LOCK:
        STATUS["companion_status"] = "active"
    return True


def set_state(entity_id: str, state: str, attributes: dict[str, Any]) -> None:
    """Create or update a Home Assistant state entity."""
    request_json(
        f"{CORE_API}/states/{urllib.parse.quote(entity_id, safe='._')}",
        method="POST",
        headers=core_headers(),
        payload={"state": state, "attributes": attributes},
    )


def as_float(value: Any) -> float | None:
    """Convert a value to float."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def distance_meters(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> float:
    """Calculate great-circle distance."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_METERS * math.asin(math.sqrt(a))


def slugify(value: str) -> str:
    """Create a Home Assistant-style object ID."""
    normalized = unicodedata.normalize("NFKD", value)
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_value).strip("_").lower()
    return slug or "tracker"


def tracker_has_position(state: dict[str, Any]) -> bool:
    """Return whether a device tracker has valid coordinates."""
    attrs = state.get("attributes") or {}
    return (
        str(state.get("entity_id", "")).startswith("device_tracker.")
        and as_float(attrs.get("latitude")) is not None
        and as_float(attrs.get("longitude")) is not None
    )


def looks_like_icloud_tracker(state: dict[str, Any]) -> bool:
    """Detect the iCloud position tracker shape used by Home Assistant."""
    if not tracker_has_position(state):
        return False

    attrs = state.get("attributes") or {}
    if attrs.get("tracking_type") != "position":
        return False

    icloud_markers = {
        "account_fetch_interval",
        "device_status",
        "owner_fullname",
        "battery_status",
        "low_power_mode",
    }
    return len(icloud_markers.intersection(attrs)) >= 2


def find_trackers(
    states: list[dict[str, Any]],
    extra_trackers: set[str],
) -> list[dict[str, Any]]:
    """Find automatic iCloud trackers plus explicitly selected GPS trackers."""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()

    for state in states:
        entity_id = str(state.get("entity_id") or "")
        if not tracker_has_position(state):
            continue
        if looks_like_icloud_tracker(state) or entity_id in extra_trackers:
            if entity_id not in seen:
                result.append(state)
                seen.add(entity_id)

    return result


def extra_tracker_candidates(
    states: list[dict[str, Any]],
    selected: set[str],
) -> list[dict[str, Any]]:
    """Return non-iCloud GPS trackers available for optional selection."""
    candidates: list[dict[str, Any]] = []
    present_ids: set[str] = set()

    for state in states:
        if not tracker_has_position(state) or looks_like_icloud_tracker(state):
            continue

        entity_id = str(state.get("entity_id") or "")
        attrs = state.get("attributes") or {}
        candidates.append(
            {
                "entity_id": entity_id,
                "name": str(attrs.get("friendly_name") or entity_id),
                "selected": entity_id in selected,
                "available": True,
            }
        )
        present_ids.add(entity_id)

    for entity_id in sorted(selected - present_ids):
        candidates.append(
            {
                "entity_id": entity_id,
                "name": entity_id,
                "selected": True,
                "available": False,
            }
        )

    candidates.sort(key=lambda item: (not item["available"], item["name"].lower()))
    return candidates


def zone_names(
    tracker_state: dict[str, Any],
    state_by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """Resolve in_zones entity IDs to friendly names."""
    zones = (tracker_state.get("attributes") or {}).get("in_zones")
    if not isinstance(zones, list):
        return []

    result: list[str] = []
    for zone_id in zones:
        zone_id = str(zone_id)
        zone_state = state_by_id.get(zone_id)
        if zone_state:
            friendly = (zone_state.get("attributes") or {}).get("friendly_name")
            if friendly:
                result.append(str(friendly))
                continue

        raw = zone_id[5:] if zone_id.startswith("zone.") else zone_id
        result.append(raw.replace("_", " ").title())
    return result


def target_entity_id(
    source: dict[str, Any],
    tracker_cache: dict[str, Any],
    used_ids: set[str],
) -> str:
    """Create and persist a stable target sensor entity ID."""
    cached = tracker_cache.get("target_entity_id")
    if isinstance(cached, str) and cached.startswith("sensor."):
        used_ids.add(cached)
        return cached

    attrs = source.get("attributes") or {}
    friendly_name = str(attrs.get("friendly_name") or "")
    source_object = str(source.get("entity_id", "device_tracker.tracker")).split(".", 1)[-1]
    base = slugify(friendly_name) if friendly_name else slugify(source_object)
    candidate = f"sensor.{base}_geocoded_location"

    if candidate in used_ids:
        candidate = f"sensor.{slugify(source_object)}_geocoded_location"

    suffix = 2
    original = candidate
    while candidate in used_ids:
        candidate = f"{original}_{suffix}"
        suffix += 1

    used_ids.add(candidate)
    tracker_cache["target_entity_id"] = candidate
    return candidate


def reverse_geocode(
    latitude: float,
    longitude: float,
    cache: dict[str, Any],
    language: str,
) -> dict[str, Any]:
    """Reverse geocode with Nominatim and enforce the public rate limit."""
    elapsed = time.time() - float(cache.get("last_nominatim_request_epoch", 0.0))
    if elapsed < NOMINATIM_MIN_INTERVAL:
        time.sleep(NOMINATIM_MIN_INTERVAL - elapsed)

    query = urllib.parse.urlencode(
        {
            "format": "jsonv2",
            "lat": f"{latitude:.7f}",
            "lon": f"{longitude:.7f}",
            "zoom": "18",
            "addressdetails": "1",
            "layer": "address",
        }
    )
    try:
        data = request_json(
            f"{NOMINATIM_URL}?{query}",
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": language,
            },
            timeout=20,
        )
    finally:
        cache["last_nominatim_request_epoch"] = time.time()

    if not isinstance(data, dict):
        raise AppError("Nominatim returned an unexpected response")
    if data.get("error"):
        raise AppError(f"Nominatim error: {data['error']}")
    if not isinstance(data.get("address"), dict):
        raise AppError("Nominatim response contains no address")
    return data


def sensor_state_from_attributes(attributes: dict[str, Any]) -> str:
    """Return a Companion-style sensor state.

    When the tracker is inside one or more Home Assistant zones, the first
    zone name becomes the sensor state. Otherwise the geocoded address name
    is used.
    """
    zones = attributes.get("Zones")
    if isinstance(zones, list) and zones:
        return str(zones[0])

    name = attributes.get("Name")
    return str(name) if name else "N/A"


def build_sensor(
    source: dict[str, Any],
    geocoded: dict[str, Any],
    state_by_id: dict[str, dict[str, Any]],
    time_zone: str,
) -> tuple[str, dict[str, Any]]:
    """Map Nominatim data to Companion-style Geocoded Location data."""
    source_attrs = source.get("attributes") or {}
    address = geocoded.get("address") or {}

    latitude = as_float(source_attrs.get("latitude"))
    longitude = as_float(source_attrs.get("longitude"))
    assert latitude is not None and longitude is not None

    thoroughfare = (
        address.get("road")
        or address.get("pedestrian")
        or address.get("residential")
        or address.get("path")
        or address.get("footway")
        or address.get("place")
    )
    house_number = address.get("house_number")

    if thoroughfare:
        name = f"{thoroughfare} {house_number}" if house_number else str(thoroughfare)
    else:
        display_name = str(geocoded.get("display_name") or "")
        name = display_name.split(",", 1)[0].strip() or "N/A"

    locality = (
        address.get("city")
        or address.get("town")
        or address.get("village")
        or address.get("municipality")
        or "N/A"
    )
    sub_locality = (
        address.get("suburb")
        or address.get("neighbourhood")
        or address.get("quarter")
        or address.get("borough")
        or address.get("city_district")
        or "N/A"
    )
    sub_admin = address.get("county") or address.get("state_district") or "N/A"

    friendly = str(source_attrs.get("friendly_name") or source.get("entity_id") or "Tracker")
    attributes = {
        "Administrative Area": address.get("state") or "N/A",
        "Areas Of Interest": "N/A",
        "Country": address.get("country") or "N/A",
        "Inland Water": "N/A",
        "ISO Country Code": str(address.get("country_code") or "N/A").upper(),
        "Locality": locality,
        "Location": [latitude, longitude],
        "Name": name,
        "Ocean": "N/A",
        "Postal Code": address.get("postcode") or "N/A",
        "Sub Administrative Area": sub_admin,
        "Sub Locality": sub_locality,
        "Sub Thoroughfare": house_number or "N/A",
        "Thoroughfare": thoroughfare or "N/A",
        "Time Zone": time_zone,
        "Zones": zone_names(source, state_by_id),
        "icon": "mdi:map",
        "friendly_name": f"{friendly} Geocoded Location",
    }
    return sensor_state_from_attributes(attributes), attributes


def update_dynamic_attributes(
    attributes: dict[str, Any],
    source: dict[str, Any],
    state_by_id: dict[str, dict[str, Any]],
    time_zone: str,
) -> dict[str, Any]:
    """Refresh coordinates, zones and timezone without a geocoder request."""
    result = dict(attributes)
    source_attrs = source.get("attributes") or {}
    latitude = as_float(source_attrs.get("latitude"))
    longitude = as_float(source_attrs.get("longitude"))
    if latitude is not None and longitude is not None:
        result["Location"] = [latitude, longitude]
    result["Zones"] = zone_names(source, state_by_id)
    result["Time Zone"] = time_zone
    return result



def update_ingress_status(
    source: dict[str, Any],
    target_id: str,
    sensor_state: str,
    sensor_attributes: dict[str, Any],
    per_tracker: dict[str, Any],
) -> None:
    """Update the data shown on the Ingress overview."""
    source_attrs = source.get("attributes") or {}
    source_id = str(source.get("entity_id") or "")
    zones = sensor_attributes.get("Zones")
    zone_text = ", ".join(str(item) for item in zones) if isinstance(zones, list) else ""

    item = {
        "source_entity_id": source_id,
        "source_name": str(source_attrs.get("friendly_name") or source_id),
        "target_entity_id": target_id,
        "target_name": str(sensor_attributes.get("friendly_name") or target_id),
        "sensor_state": sensor_state,
        "latitude": source_attrs.get("latitude"),
        "longitude": source_attrs.get("longitude"),
        "gps_accuracy": source_attrs.get("gps_accuracy"),
        "zone": zone_text or "—",
        "name": sensor_attributes.get("Name") or "N/A",
        "thoroughfare": sensor_attributes.get("Thoroughfare") or "N/A",
        "house_number": sensor_attributes.get("Sub Thoroughfare") or "N/A",
        "locality": sensor_attributes.get("Locality") or "N/A",
        "postal_code": sensor_attributes.get("Postal Code") or "N/A",
        "last_geocoded": per_tracker.get("last_geocoded_at") or "—",
    }

    with STATUS_LOCK:
        STATUS["trackers"][source_id] = item
        STATUS["last_scan"] = time.strftime("%Y-%m-%d %H:%M:%S")
        STATUS["error"] = None


def set_ingress_error(message: str) -> None:
    """Expose the last main-loop error on the Ingress page."""
    with STATUS_LOCK:
        STATUS["error"] = message
        STATUS["last_scan"] = time.strftime("%Y-%m-%d %H:%M:%S")


def status_snapshot() -> dict[str, Any]:
    """Return a JSON-safe copy of the current Ingress status."""
    with STATUS_LOCK:
        snapshot = json.loads(json.dumps(STATUS, ensure_ascii=False))

    snapshot["options"] = load_options()
    try:
        app_info = get_app_info()
        snapshot["app_slug"] = app_info.get("slug")
    except AppError:
        snapshot["app_slug"] = None
    return snapshot


def validated_options(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate options submitted from the Ingress UI."""
    raw_extra = payload.get("extra_trackers", [])
    if not isinstance(raw_extra, list):
        raise AppError("Zusätzliche Tracker müssen als Liste übergeben werden.")

    extra_trackers: list[str] = []
    for entity_id in raw_extra:
        entity_id = str(entity_id)
        if not entity_id.startswith("device_tracker."):
            raise AppError(f"Ungültiger Tracker: {entity_id}")
        if entity_id not in extra_trackers:
            extra_trackers.append(entity_id)

    current = load_options()
    return {
        "extra_trackers": extra_trackers,
        "log_level": str(current.get("log_level", "info")),
    }


INGRESS_HTML = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HA Geocoded Tracker</title>
<style>
:root {
  color-scheme: light dark;
  --bg: #111315;
  --panel: #1c1f22;
  --line: #34383d;
  --text: #e8eaed;
  --muted: #a8adb4;
  --accent: #03a9f4;
  --ok: #66bb6a;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--text);
}
main { max-width: 1180px; margin: 0 auto; padding: 22px; }
header { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin-bottom:20px; }
.header-right { display:flex; align-items:flex-start; gap:12px; }
button, input, select { font: inherit; }
button {
  border:1px solid var(--line); background:#25292d; color:var(--text);
  border-radius:8px; padding:9px 13px; cursor:pointer;
}
button:hover { border-color:#586069; }
button.primary { background:var(--accent); color:#07131a; border-color:var(--accent); font-weight:600; }
h1 { font-size: 25px; margin: 0 0 5px; font-weight: 600; }
.subtitle { color: var(--muted); font-size: 14px; }
.status { color: var(--muted); font-size: 13px; text-align:right; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:16px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:12px; overflow:hidden; }
.card-head { padding:16px 18px; border-bottom:1px solid var(--line); }
.card-head h2 { margin:0 0 4px; font-size:18px; font-weight:600; }
.entity { color:var(--muted); font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:12px; word-break:break-all; }
.rows { padding:8px 18px 14px; }
.row { display:grid; grid-template-columns:135px 1fr; gap:12px; padding:8px 0; border-bottom:1px solid rgba(255,255,255,.055); }
.row:last-child { border-bottom:0; }
.label { color:var(--muted); font-size:13px; }
.value { font-size:14px; word-break:break-word; }
.sensor { color:var(--accent); }
.badge { display:inline-block; padding:3px 8px; border-radius:999px; background:rgba(102,187,106,.14); color:var(--ok); font-size:12px; }
.empty, .error { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:20px; color:var(--muted); }
.settings { margin:0 0 18px; padding:18px; background:var(--panel); border:1px solid var(--line); border-radius:12px; }
.settings h2 { margin:0 0 14px; font-size:18px; }
.settings-grid { display:grid; grid-template-columns:repeat(4,minmax(150px,1fr)); gap:14px; }
.field { display:flex; flex-direction:column; gap:6px; }
.field label { color:var(--muted); font-size:13px; }
.field input[type="number"], .field select {
  width:100%; padding:9px 10px; background:#111315; color:var(--text);
  border:1px solid var(--line); border-radius:8px;
}
.check { display:flex; align-items:center; gap:9px; min-height:40px; }
.tracker-field { grid-column: span 3; }
.tracker-list {
  display:grid;
  grid-template-columns:repeat(auto-fit,minmax(230px,1fr));
  gap:8px 12px;
  padding:10px 12px;
  background:#111315;
  border:1px solid var(--line);
  border-radius:8px;
  min-height:42px;
}
.tracker-option {
  display:flex;
  align-items:flex-start;
  gap:8px;
  font-size:13px;
}
.tracker-option small {
  display:block;
  color:var(--muted);
  word-break:break-all;
}
.settings-footer { display:flex; align-items:center; gap:12px; margin-top:14px; }
.save-status { color:var(--muted); font-size:13px; }
.error { border-color:#8b3a3a; color:#ef9a9a; margin-bottom:16px; }
@media (max-width:600px) {
  main { padding:14px; }
  header { display:block; }
  .header-right { width:100%; justify-content:space-between; margin-top:10px; }
  .status { text-align:left; margin-top:0; }
  .grid { grid-template-columns:1fr; }
  .row { grid-template-columns:115px 1fr; }
  .settings-grid { grid-template-columns:1fr; }
  .tracker-field { grid-column:auto; }
}
</style>
</head>
<body>
<main>
<header>
  <div>
    <h1>HA Geocoded Tracker</h1>
    <div class="subtitle">Gefundene iCloud-Tracker und die daraus erzeugten Geocoded-Location-Sensoren</div>
  </div>
  <div class="header-right">
    <div class="status" id="status">Lade …</div>
    <button id="backButton" type="button">← Zurück zur App</button>
  </div>
</header>
<div id="error"></div>
<section class="settings">
  <h2>Einstellungen</h2>
  <div class="settings-grid">
    <div class="field tracker-field">
      <label>Zusätzliche Tracker</label>
      <div id="extraTrackers" class="tracker-list">
        <span class="subtitle">Lade verfügbare GPS-Tracker …</span>
      </div>
      <span class="subtitle">iCloud-Tracker werden automatisch erkannt und müssen hier nicht ausgewählt werden.</span>
    </div>
  </div>
  <div class="settings-footer">
    <button class="primary" id="saveSettings" type="button">Speichern</button>
    <span class="save-status" id="saveStatus"></span>
  </div>
</section>
<div class="grid" id="grid"></div>
</main>
<script>
const esc = (v) => String(v ?? "—")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");
function row(label, value, cls="") {
  return '<div class="row"><div class="label">'+esc(label)+'</div><div class="value '+esc(cls)+'">'+esc(value)+'</div></div>';
}
let appSlug = null;
let settingsLoaded = false;

function render(data) {
  const status = document.getElementById("status");
  const trackers = Object.values(data.trackers || {});
  appSlug = data.app_slug || appSlug;
  if (!settingsLoaded && data.options) {
    const selected = new Set(data.options.extra_trackers || []);
    const candidates = data.available_extra_trackers || [];
    const holder = document.getElementById("extraTrackers");
    if (!candidates.length) {
      holder.innerHTML = '<span class="subtitle">Keine weiteren GPS-Tracker gefunden.</span>';
    } else {
      holder.innerHTML = candidates.map(t => {
        const checked = selected.has(t.entity_id) ? " checked" : "";
        const disabled = t.available ? "" : " disabled";
        const suffix = t.available ? "" : " · aktuell ohne GPS";
        return '<label class="tracker-option">'+
          '<input type="checkbox" class="extra-tracker" value="'+esc(t.entity_id)+'"'+checked+disabled+'>'+
          '<span>'+esc(t.name)+suffix+'<small>'+esc(t.entity_id)+'</small></span>'+
          '</label>';
      }).join("");
    }
    settingsLoaded = true;
  }
  status.textContent = trackers.length + " Tracker · Letzte Prüfung: " + (data.last_scan || "—");
  document.getElementById("error").innerHTML = data.error ? '<div class="error">'+esc(data.error)+'</div>' : "";
  const grid = document.getElementById("grid");
  if (!trackers.length) {
    grid.innerHTML = '<div class="empty">Noch keine passenden iCloud-GPS-Tracker gefunden.</div>';
    return;
  }
  grid.innerHTML = trackers.map(t => {
    const coords = esc(t.latitude) + ", " + esc(t.longitude);
    const accuracy = t.gps_accuracy == null ? "—" : esc(t.gps_accuracy) + " m";
    return '<section class="card">'+
      '<div class="card-head"><h2>'+esc(t.source_name)+'</h2><div class="entity">'+esc(t.source_entity_id)+'</div></div>'+
      '<div class="rows">'+
      row("Erzeugter Sensor", t.target_entity_id, "sensor")+
      row("Sensorzustand", t.sensor_state)+
      row("Adresse", t.name)+
      row("Straße", t.thoroughfare)+
      row("Hausnummer", t.house_number)+
      row("PLZ / Ort", esc(t.postal_code)+" "+esc(t.locality))+
      row("Zone", t.zone)+
      row("Koordinaten", coords)+
      row("GPS-Genauigkeit", accuracy)+
      row("Letztes Geocoding", t.last_geocoded)+
      '</div></section>';
  }).join("");
}
document.getElementById("backButton").addEventListener("click", () => {
  if (appSlug) {
    window.top.location.href = "/config/app/" + encodeURIComponent(appSlug);
  } else if (window.history.length > 1) {
    window.history.back();
  } else {
    window.top.location.href = "/hassio/dashboard";
  }
});

document.getElementById("saveSettings").addEventListener("click", async () => {
  const saveStatus = document.getElementById("saveStatus");
  saveStatus.textContent = "Speichere …";
  const payload = {
    extra_trackers: Array.from(document.querySelectorAll(".extra-tracker:checked")).map(el => el.value)
  };
  try {
    const r = await fetch("api/options", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    });
    const data = await r.json();
    if (!r.ok || !data.ok) throw new Error(data.error || ("HTTP " + r.status));
    saveStatus.textContent = "Gespeichert";
    settingsLoaded = false;
    await refresh();
  } catch (e) {
    saveStatus.textContent = "Fehler: " + e;
  }
});

async function refresh() {
  try {
    const r = await fetch("api/status", {cache:"no-store"});
    if (!r.ok) throw new Error("HTTP " + r.status);
    render(await r.json());
  } catch (e) {
    document.getElementById("error").innerHTML = '<div class="error">Status konnte nicht geladen werden: '+esc(e)+'</div>';
  }
}
refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


class IngressHandler(BaseHTTPRequestHandler):
    """Serve the lightweight Ingress UI."""

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        """Send a JSON response."""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Serve UI or status JSON."""
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if path.endswith("/api/status") or path == "/api/status":
            self._send_json(200, status_snapshot())
            return

        body = INGRESS_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        """Handle settings updates from the Ingress UI."""
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if not (path.endswith("/api/options") or path == "/api/options"):
            self._send_json(404, {"ok": False, "error": "Not found"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            payload = json.loads(raw) if raw else {}
            if not isinstance(payload, dict):
                raise AppError("Ungültige Einstellungsdaten.")
            options = validated_options(payload)
            save_app_options(options)
            write_options_file(options)
        except (ValueError, AppError) as err:
            self._send_json(400, {"ok": False, "error": str(err)})
            return

        self._send_json(200, {"ok": True, "options": options})

    def log_message(self, format: str, *args: Any) -> None:
        """Silence normal HTTP access logging."""
        LOG.debug("Ingress: " + format, *args)


def start_ingress_server() -> ThreadingHTTPServer:
    """Start the Ingress HTTP server in a daemon thread."""
    server = ThreadingHTTPServer(("0.0.0.0", 8099), IngressHandler)
    thread = threading.Thread(
        target=server.serve_forever,
        name="ingress-http",
        daemon=True,
    )
    thread.start()
    LOG.info("Ingress web interface listening on port 8099")
    return server


def main() -> None:
    """Run the app."""
    options = load_options()
    setup_logging(str(options.get("log_level", "info")))

    extra_trackers = {
        str(entity_id)
        for entity_id in options.get("extra_trackers", [])
        if str(entity_id).startswith("device_tracker.")
    }

    cache = load_cache()
    tracker_cache_root = cache.setdefault("trackers", {})
    start_ingress_server()

    LOG.info(
        "Starting HA Geocoded Tracker (scan interval %d s, GPS jitter threshold %.1f m)",
        TRACKER_SCAN_INTERVAL_SECONDS,
        GPS_JITTER_THRESHOLD_METERS,
    )

    ha_config: dict[str, Any] = {}
    companion_checked = False
    while True:
        try:
            options = load_options()
            extra_trackers = {
                str(entity_id)
                for entity_id in options.get("extra_trackers", [])
                if str(entity_id).startswith("device_tracker.")
            }
            LOG.setLevel(getattr(logging, str(options.get("log_level", "info")).upper(), logging.INFO))

            if not ha_config:
                ha_config = get_ha_config()

            if not companion_checked:
                companion_checked = ensure_companion_integration()
            time_zone = str(ha_config.get("time_zone") or "Europe/Berlin")
            language = str(ha_config.get("language") or "de")

            states = get_states()
            set_state(
                "sensor.ha_geocoded_tracker_control",
                "ready",
                {
                    "friendly_name": "HA Geocoded Tracker Control",
                    "icon": "mdi:map-marker-radius",
                    "extra_trackers": sorted(extra_trackers),
                    "companion_status": STATUS.get("companion_status", "unknown"),
                },
            )
            state_by_id = {
                str(state.get("entity_id")): state
                for state in states
                if state.get("entity_id")
            }
            sources = find_trackers(states, extra_trackers)
            candidates = extra_tracker_candidates(states, extra_trackers)
            used_ids: set[str] = set()
            active_source_ids = {
                str(source.get("entity_id"))
                for source in sources
                if source.get("entity_id")
            }
            with STATUS_LOCK:
                STATUS["available_extra_trackers"] = candidates
                for stale_id in list(STATUS["trackers"]):
                    if stale_id not in active_source_ids:
                        STATUS["trackers"].pop(stale_id, None)

            if not sources:
                LOG.warning(
                    "No matching iCloud GPS device trackers or selected extra trackers found."
                )

            for source in sources:
                source_id = str(source.get("entity_id"))
                source_attrs = source.get("attributes") or {}
                latitude = as_float(source_attrs.get("latitude"))
                longitude = as_float(source_attrs.get("longitude"))
                if latitude is None or longitude is None:
                    continue

                per_tracker = tracker_cache_root.setdefault(source_id, {})
                target_id = target_entity_id(source, per_tracker, used_ids)

                last_lat = as_float(per_tracker.get("last_geocoded_latitude"))
                last_lon = as_float(per_tracker.get("last_geocoded_longitude"))
                cached_geo = per_tracker.get("geocoded")
                cached_attributes = per_tracker.get("attributes")

                needs_geocode = (
                    last_lat is None
                    or last_lon is None
                    or not isinstance(cached_geo, dict)
                    or not isinstance(cached_attributes, dict)
                )
                if not needs_geocode:
                    needs_geocode = (
                        distance_meters(last_lat, last_lon, latitude, longitude)
                        >= GPS_JITTER_THRESHOLD_METERS
                    )

                if needs_geocode:
                    try:
                        geocoded = reverse_geocode(
                            latitude,
                            longitude,
                            cache,
                            language,
                        )
                        sensor_state, sensor_attributes = build_sensor(
                            source,
                            geocoded,
                            state_by_id,
                            time_zone,
                        )
                    except AppError as err:
                        LOG.warning("Reverse geocoding failed for %s: %s", source_id, err)
                        if not isinstance(cached_attributes, dict):
                            continue
                        sensor_attributes = update_dynamic_attributes(
                            cached_attributes,
                            source,
                            state_by_id,
                            time_zone,
                        )
                        sensor_state = sensor_state_from_attributes(sensor_attributes)
                    else:
                        per_tracker["last_geocoded_latitude"] = latitude
                        per_tracker["last_geocoded_longitude"] = longitude
                        per_tracker["geocoded"] = geocoded
                        per_tracker["last_geocoded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        per_tracker["sensor_state"] = sensor_state
                        per_tracker["attributes"] = sensor_attributes
                        LOG.info(
                            "%s -> %s: %s",
                            source_id,
                            target_id,
                            sensor_state,
                        )
                else:
                    sensor_attributes = update_dynamic_attributes(
                        cached_attributes,
                        source,
                        state_by_id,
                        time_zone,
                    )
                    sensor_state = sensor_state_from_attributes(sensor_attributes)
                    per_tracker["sensor_state"] = sensor_state
                    per_tracker["attributes"] = sensor_attributes

                update_ingress_status(
                    source,
                    target_id,
                    sensor_state,
                    sensor_attributes,
                    per_tracker,
                )

            with STATUS_LOCK:
                STATUS["last_scan"] = time.strftime("%Y-%m-%d %H:%M:%S")
                STATUS["error"] = None

            save_cache(cache)

        except AppError as err:
            LOG.error("%s", err)
            set_ingress_error(str(err))
        except Exception as err:
            LOG.exception("Unexpected error")
            set_ingress_error(f"Unexpected error: {err}")

        time.sleep(TRACKER_SCAN_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
