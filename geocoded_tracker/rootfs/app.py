#!/usr/bin/env python3
"""HA Geocoded Tracker Home Assistant app."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

OPTIONS_FILE = Path("/data/options.json")
CACHE_FILE = Path("/data/cache.json")
CORE_API = "http://supervisor/core/api"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
USER_AGENT = (
    "HA-Geocoded-Tracker/0.1.0 "
    "(https://github.com/criticallimit/HA-Geocoded-Tracker)"
)
EARTH_RADIUS_METERS = 6_371_000.0
NOMINATIM_MIN_INTERVAL = 1.1

LOG = logging.getLogger("geocoded_tracker")


class AppError(Exception):
    """Application-level error."""


def load_options() -> dict[str, Any]:
    """Load Supervisor app options."""
    defaults = {
        "min_distance": 25,
        "scan_interval": 30,
        "include_all_gps_trackers": False,
        "log_level": "info",
    }
    try:
        with OPTIONS_FILE.open("r", encoding="utf-8") as file:
            loaded = json.load(file)
    except (OSError, ValueError):
        return defaults
    defaults.update(loaded if isinstance(loaded, dict) else {})
    return defaults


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
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise AppError("SUPERVISOR_TOKEN is not available")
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
    include_all_gps_trackers: bool,
) -> list[dict[str, Any]]:
    """Find source trackers."""
    if include_all_gps_trackers:
        return [state for state in states if tracker_has_position(state)]
    return [state for state in states if looks_like_icloud_tracker(state)]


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


def main() -> None:
    """Run the app."""
    options = load_options()
    setup_logging(str(options.get("log_level", "info")))

    min_distance = float(options.get("min_distance", 25))
    scan_interval = max(10, int(options.get("scan_interval", 30)))
    include_all = bool(options.get("include_all_gps_trackers", False))

    cache = load_cache()
    tracker_cache_root = cache.setdefault("trackers", {})

    LOG.info(
        "Starting HA Geocoded Tracker (minimum movement %.0f m, scan interval %d s)",
        min_distance,
        scan_interval,
    )

    ha_config: dict[str, Any] = {}
    while True:
        try:
            if not ha_config:
                ha_config = get_ha_config()
            time_zone = str(ha_config.get("time_zone") or "Europe/Berlin")
            language = str(ha_config.get("language") or "de")

            states = get_states()
            state_by_id = {
                str(state.get("entity_id")): state
                for state in states
                if state.get("entity_id")
            }
            sources = find_trackers(states, include_all)
            used_ids: set[str] = set()

            if not sources:
                LOG.warning(
                    "No matching iCloud GPS device trackers found. "
                    "Set include_all_gps_trackers=true to use every GPS tracker."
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
                        >= min_distance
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

                try:
                    set_state(target_id, sensor_state, sensor_attributes)
                except AppError as err:
                    LOG.error("Failed to publish %s: %s", target_id, err)

            save_cache(cache)

        except AppError as err:
            LOG.error("%s", err)
        except Exception:
            LOG.exception("Unexpected error")

        time.sleep(scan_interval)


if __name__ == "__main__":
    main()
