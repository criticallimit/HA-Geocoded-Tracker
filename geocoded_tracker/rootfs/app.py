#!/usr/bin/env python3
"""HA Geocoded Tracker Home Assistant app."""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from math import isfinite
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout, WSMsgType

OPTIONS_FILE = Path("/data/options.json")
COMPANION_RESTART_FILE = Path("/data/companion_restart_required")
RUNTIME_ENTITY_ID = "geocoded_tracker.companion"
CONTROL_ENTITY_ID = "sensor.ha_geocoded_tracker_control"
CORE_API = "http://supervisor/core/api"
SUPERVISOR_API = "http://supervisor"
CORE_RETRY_INTERVAL_SECONDS = 30
STATUS_HEARTBEAT_SECONDS = 30
STATUS_CHANGED = threading.Condition()
STATUS_REVISION = 0
SCAN_REQUESTED = threading.Event()
STATES_CHANGED = threading.Event()

LOG = logging.getLogger("geocoded_tracker")

OPTIONS_LOCK = threading.Lock()
STATUS_LOCK = threading.Lock()
STATUS: dict[str, Any] = {
    "trackers": {},
    "available_extra_trackers": [],
    "last_scan": None,
    "time_zone": None,
    "error": None,
    "companion_status": "unknown",
    "companion_version": None,
    "discovery_uuid": None,
    "config_entry_state": None,
    "config_entry_id": None,
    "companion_error": None,
    "loaded_companion_version": None,
    "restart_required": False,
    "app_slug": None,
}


class AppError(Exception):
    """Application-level error."""


def is_transient_core_error(err: AppError) -> bool:
    """Return whether Home Assistant Core is temporarily unavailable."""
    message = str(err)
    return (
        "HTTP 502 for http://supervisor/core/api/" in message
        or "HTTP 503 for http://supervisor/core/api/" in message
        or "Connection refused" in message
        or "Remote end closed connection" in message
    )


def load_options() -> dict[str, Any]:
    """Load Supervisor app options."""
    defaults = {
        "extra_trackers": [],
        "log_level": "info",
        "geocoding_url": "https://nominatim.openstreetmap.org/reverse",
    }
    try:
        with OPTIONS_FILE.open("r", encoding="utf-8") as file:
            loaded = json.load(file)
    except (OSError, ValueError):
        return defaults
    defaults.update(loaded if isinstance(loaded, dict) else {})
    if not isinstance(defaults["extra_trackers"], list):
        defaults["extra_trackers"] = []
    url = str(defaults.get("geocoding_url") or "")
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        defaults["geocoding_url"] = "https://nominatim.openstreetmap.org/reverse"
    return defaults


def write_options_file(options: dict[str, Any]) -> None:
    """Write options locally after Supervisor accepted them."""
    tmp = OPTIONS_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as file:
        json.dump(options, file, ensure_ascii=False, indent=2)
    tmp.replace(OPTIONS_FILE)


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
    except (OSError, http.client.HTTPException) as err:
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


class CoreStateStream:
    """Mirror relevant states using a filtered Core WebSocket subscription."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.states: dict[str, dict[str, Any]] = {}
        self.entity_ids: set[str] = {RUNTIME_ENTITY_ID}
        self.registry_trackers: set[str] = set()

    def refresh(self) -> list[dict[str, Any]]:
        # Keep incoming events queued while taking a full snapshot. Their
        # timestamps prevent an older queued event overwriting that snapshot.
        with self.lock:
            states = get_states()
            _, sensors = companion_sources(states)
            self.entity_ids = {
                str(state["entity_id"])
                for state in states
                if str(state.get("entity_id", "")).startswith("device_tracker.")
            } | self.registry_trackers | set(sensors) | set(sensors.values()) | {RUNTIME_ENTITY_ID, CONTROL_ENTITY_ID}
            self.states = {
                str(state["entity_id"]): state
                for state in states
                if state.get("entity_id") in self.entity_ids
            }
            return list(self.states.values())

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.states.values())

    def apply_event(self, event: dict[str, Any]) -> None:
        trigger = event.get("variables", {}).get("trigger", {})
        entity_id = trigger.get("entity_id")
        state = trigger.get("to_state")
        with self.lock:
            if entity_id not in self.entity_ids:
                return
            previous = self.states.get(entity_id)
            timestamp = (state or trigger.get("from_state") or {}).get("last_updated")
            if (
                previous and timestamp and previous.get("last_updated")
                and timestamp < previous["last_updated"]
            ):
                return
            if state is None:
                self.states.pop(entity_id, None)
            elif isinstance(state, dict):
                self.states[entity_id] = state
                if entity_id == RUNTIME_ENTITY_ID:
                    _, sensors = companion_sources([state])
                    self.entity_ids.update(set(sensors) | set(sensors.values()))
            else:
                return
            if entity_id == RUNTIME_ENTITY_ID and (
                (previous or {}).get("state") != (state or {}).get("state")
                or (previous or {}).get("attributes") != (state or {}).get("attributes")
            ):
                SCAN_REQUESTED.set()
            elif entity_id == CONTROL_ENTITY_ID and state is None:
                SCAN_REQUESTED.set()
        STATES_CHANGED.set()

    def apply_registry_event(self, event: dict[str, Any]) -> None:
        """Discover additional trackers without polling all Core states."""
        data = event.get("data", {})
        entity_id = str(data.get("entity_id") or "")
        old_id = str(data.get("changes", {}).get("entity_id") or "")
        if not entity_id.startswith("device_tracker.") and not old_id.startswith("device_tracker."):
            return
        with self.lock:
            if old_id:
                self.registry_trackers.discard(old_id)
                self.entity_ids.discard(old_id)
                self.states.pop(old_id, None)
            if data.get("action") == "remove":
                self.registry_trackers.discard(entity_id)
                self.entity_ids.discard(entity_id)
                self.states.pop(entity_id, None)
            elif entity_id.startswith("device_tracker."):
                # Registry entries may precede their first state. Keep listening
                # even when the reconciliation snapshot has no state yet.
                self.registry_trackers.add(entity_id)
                self.entity_ids.add(entity_id)
        SCAN_REQUESTED.set()
        STATES_CHANGED.set()

    async def listen(self, ws: Any) -> None:
        if (await ws.receive_json(timeout=20)).get("type") != "auth_required":
            raise AppError("Core WebSocket authentication unavailable")
        token = core_headers()["Authorization"].removeprefix("Bearer ")
        await ws.send_json({"type": "auth", "access_token": token})
        if (await ws.receive_json(timeout=20)).get("type") != "auth_ok":
            raise AppError("Core WebSocket authentication failed")

        subscribed: set[str] = set()
        subscription_id = None
        pending_id = None
        pending_since = 0.0
        command_id = 0
        registry_subscription_id = None
        while not ws.closed:
            with self.lock:
                wanted = set(self.entity_ids)
            if pending_id is not None and time.monotonic() - pending_since >= 20:
                raise AppError("Core WebSocket subscription timed out")
            if wanted != subscribed and pending_id is None:
                command_id += 1
                pending_id = command_id
                pending_since = time.monotonic()
                await ws.send_json({
                    "id": command_id,
                    "type": "subscribe_trigger",
                    "trigger": {"platform": "state", "entity_id": sorted(wanted)},
                })
                subscribed = wanted
                if registry_subscription_id is None:
                    command_id += 1
                    registry_subscription_id = command_id
                    await ws.send_json({
                        "id": command_id, "type": "subscribe_events",
                        "event_type": "entity_registry_updated",
                    })
            try:
                message = await ws.receive(timeout=1)
            except TimeoutError:
                continue
            if message.type != WSMsgType.TEXT:
                if message.type in (WSMsgType.CLOSED, WSMsgType.CLOSE, WSMsgType.ERROR):
                    raise AppError("Core WebSocket disconnected")
                continue
            data = json.loads(message.data)
            if data.get("type") == "result":
                if not data.get("success"):
                    raise AppError("Core WebSocket subscription rejected")
                if data.get("id") == pending_id:
                    if subscription_id is not None:
                        command_id += 1
                        await ws.send_json({
                            "id": command_id, "type": "unsubscribe_events",
                            "subscription": subscription_id,
                        })
                    subscription_id = pending_id
                    pending_id = None
                    # Repair changes missed before subscribing or reconnecting.
                    SCAN_REQUESTED.set()
                    STATES_CHANGED.set()
            elif data.get("type") == "event":
                if data.get("id") == registry_subscription_id:
                    self.apply_registry_event(data.get("event", {}))
                else:
                    self.apply_event(data.get("event", {}))
        raise AppError("Core WebSocket disconnected")

    async def run(self) -> None:
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=20)) as session:
            while True:
                try:
                    async with session.ws_connect(
                        "http://supervisor/core/websocket", heartbeat=30,
                        headers=core_headers(),
                    ) as ws:
                        await self.listen(ws)
                except Exception:
                    # Upstream errors may contain credentials; log no bodies.
                    LOG.warning("Core event connection unavailable; retrying in 30 s")
                await asyncio.sleep(CORE_RETRY_INTERVAL_SECONDS)

    def start(self) -> None:
        threading.Thread(
            target=lambda: asyncio.run(self.run()), name="core-events", daemon=True,
        ).start()


def notify_status_changed() -> None:
    """Wake Ingress streams after a complete status update."""
    global STATUS_REVISION
    with STATUS_CHANGED:
        STATUS_REVISION += 1
        STATUS_CHANGED.notify_all()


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
    result = request_json(
        f"{SUPERVISOR_API}/addons/self/options",
        method="POST",
        headers=core_headers(),
        payload={"options": options},
    )
    if not isinstance(result, dict) or result.get("result") != "ok":
        raise AppError("Supervisor hat die Einstellungen nicht bestätigt.")


def installed_companion_version() -> str | None:
    """Return the companion version installed in Home Assistant config."""
    manifest = Path("/homeassistant/custom_components/geocoded_tracker/manifest.json")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return str(version) if version else None


def get_companion_config_entries() -> list[dict[str, Any]]:
    """Read geocoded_tracker config entries from Home Assistant."""
    data = request_json(
        f"{CORE_API}/config/config_entries/entry?domain=geocoded_tracker",
        headers=core_headers(),
    )
    if not isinstance(data, list):
        raise AppError("Home Assistant returned an unexpected config entries response")
    return [
        item
        for item in data
        if isinstance(item, dict) and item.get("domain") == "geocoded_tracker"
    ]


def refresh_companion_diagnostics() -> None:
    """Refresh installed version and Home Assistant config entry state."""
    version = installed_companion_version()
    entry_id = None
    entry_state = None
    error = None
    try:
        entries = get_companion_config_entries()
    except AppError as err:
        error = str(err)
        entries = []

    if entries:
        entry = entries[0]
        entry_id = str(entry.get("entry_id") or "") or None
        entry_state = str(entry.get("state") or "") or None

    with STATUS_LOCK:
        STATUS["companion_version"] = version
        STATUS["config_entry_id"] = entry_id
        STATUS["config_entry_state"] = entry_state
        STATUS["companion_error"] = error
        if error:
            STATUS["companion_status"] = "diagnostics_unavailable"
        elif entry_state == "loaded":
            STATUS["companion_status"] = "loaded"
        elif entry_state:
            STATUS["companion_status"] = entry_state
        else:
            STATUS["companion_status"] = "not_configured"


def ensure_supervisor_discovery() -> bool:
    """Publish the companion integration through official Supervisor discovery."""
    try:
        try:
            app_info = get_app_info()
        except AppError:
            app_info = {}
        with STATUS_LOCK:
            STATUS["app_slug"] = app_info.get("slug")
        response = request_json(
            f"{SUPERVISOR_API}/discovery",
            method="POST",
            headers=core_headers(),
            payload={
                "service": "geocoded_tracker",
                "config": {
                    "source": "HA Geocoded Tracker App",
                    # Supervisor does not push identical messages again. A new
                    # companion version must trigger discovery after an update.
                    "companion_version": installed_companion_version(),
                },
            },
        )
        data = response.get("data") if isinstance(response, dict) else None
        uuid = data.get("uuid") if isinstance(data, dict) else None
        if not isinstance(response, dict) or response.get("result") != "ok" or not uuid:
            raise AppError("Supervisor did not acknowledge discovery with a UUID")
        LOG.info(
            "Published geocoded_tracker through Supervisor discovery%s",
            f" ({uuid})" if uuid else "",
        )
        with STATUS_LOCK:
            STATUS["companion_status"] = "discovered"
            STATUS["discovery_uuid"] = str(uuid) if uuid else None
        return True
    except AppError as err:
        LOG.warning("Could not publish Supervisor discovery: %s", err)
        with STATUS_LOCK:
            STATUS["companion_status"] = "error"
        return False


def dismiss_legacy_restart_notification() -> None:
    """Remove the old persistent restart notification from earlier versions."""
    try:
        request_json(
            f"{CORE_API}/services/persistent_notification/dismiss",
            method="POST",
            headers=core_headers(),
            payload={"notification_id": "ha_geocoded_tracker_restart_required"},
        )
    except AppError:
        pass


def pending_companion_version(states: list[dict[str, Any]]) -> str:
    """Return the companion version waiting for a Home Assistant restart."""
    try:
        pending_version = COMPANION_RESTART_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        pending_version = ""

    runtime = next(
        (state for state in states if state.get("entity_id") == RUNTIME_ENTITY_ID),
        {},
    )
    loaded_version = (runtime.get("attributes") or {}).get("version")
    with STATUS_LOCK:
        STATUS["loaded_companion_version"] = loaded_version
        loaded = STATUS["config_entry_state"] == "loaded"

    if not pending_version:
        return ""

    if (
        loaded
        and runtime.get("state") == "loaded"
        and loaded_version == pending_version
    ):
        try:
            COMPANION_RESTART_FILE.unlink()
        except OSError:
            pass
        LOG.info("Companion integration %s is active", loaded_version)
        return ""

    return pending_version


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
        number = float(value)
        return number if isfinite(number) else None
    except (TypeError, ValueError):
        return None


def tracker_has_position(state: dict[str, Any]) -> bool:
    """Return whether a device tracker has valid coordinates."""
    attrs = state.get("attributes") or {}
    return (
        str(state.get("entity_id", "")).startswith("device_tracker.")
        and (lat := as_float(attrs.get("latitude"))) is not None
        and (lon := as_float(attrs.get("longitude"))) is not None
        and -90 <= lat <= 90
        and -180 <= lon <= 180
    )


def companion_sources(
    states: list[dict[str, Any]],
) -> tuple[set[str], dict[str, str]]:
    """Use source membership and entity IDs resolved by Core's registries."""
    runtime = next(
        (state for state in states if state.get("entity_id") == RUNTIME_ENTITY_ID),
        {},
    )
    if runtime.get("state") != "loaded":
        return set(), {}
    attributes = runtime.get("attributes") or {}
    trackers = attributes.get("icloud_trackers", [])
    sensors = attributes.get("sensors", {})
    return (
        {item for item in trackers if isinstance(item, str)}
        if isinstance(trackers, list)
        else set(),
        {
            key: value
            for key, value in sensors.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        if isinstance(sensors, dict)
        else {},
    )


def companion_excluded_sources(states: list[dict[str, Any]]) -> set[str]:
    """Read hidden/disabled iCloud membership from the running companion."""
    runtime = next(
        (state for state in states if state.get("entity_id") == RUNTIME_ENTITY_ID),
        {},
    )
    if runtime.get("state") != "loaded":
        return set()
    excluded = (runtime.get("attributes") or {}).get("excluded_trackers", [])
    return {item for item in excluded if isinstance(item, str)} if isinstance(excluded, list) else set()


def find_trackers(
    states: list[dict[str, Any]],
    extra_trackers: set[str],
    icloud_trackers: set[str],
    sensors: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Include managed sources even when their live state or GPS is missing."""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()

    for state in states:
        entity_id = str(state.get("entity_id") or "")
        if not tracker_has_position(state) and entity_id not in (sensors or {}):
            continue
        if entity_id in icloud_trackers or entity_id in extra_trackers or entity_id in (sensors or {}):
            if entity_id not in seen:
                result.append(state)
                seen.add(entity_id)

    for source_id in sorted(sensors or {}):
        if source_id not in seen:
            result.append({"entity_id": source_id, "state": "unavailable", "attributes": {}})
    return result


def extra_tracker_candidates(
    states: list[dict[str, Any]],
    selected: set[str],
    icloud_trackers: set[str],
) -> list[dict[str, Any]]:
    """Return non-iCloud GPS trackers available for optional selection."""
    candidates: list[dict[str, Any]] = []
    present_ids: set[str] = set()

    for state in states:
        if not tracker_has_position(state) or state.get("entity_id") in icloud_trackers:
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


def update_ingress_status(
    source: dict[str, Any],
    target: dict[str, Any] | None,
    target_id: str | None,
) -> None:
    """Update the Ingress overview from the real companion sensor state."""
    source_attrs = source.get("attributes") or {}
    source_id = str(source.get("entity_id") or "")
    target_attrs = (target or {}).get("attributes") or {}
    stored_location = target_attrs.get("Location")
    if not isinstance(stored_location, (list, tuple)) or len(stored_location) < 2:
        stored_location = [None, None]
    source_status = target_attrs.get("source_status")
    stale = bool(target_attrs.get("location_stale"))
    zones = target_attrs.get("Zones")
    zone_text = (
        ", ".join(str(item) for item in zones) if isinstance(zones, list) else ""
    )

    item = {
        "source_entity_id": source_id,
        "source_name": str(source_attrs.get("friendly_name") or source_id),
        "target_entity_id": target_id,
        "target_name": str(target_attrs.get("friendly_name") or target_id or "—"),
        "sensor_state": str((target or {}).get("state") or "—"),
        "sensor_status": (
            "Noch nicht angelegt"
            if target is None
            else "Nicht geladen (wiederhergestellt)"
            if target_attrs.get("restored")
            else "Quelle deaktiviert"
            if source_status == "disabled"
            else "Quelle nicht verfügbar; Aufbewahrungsfrist abgelaufen"
            if target_attrs.get("retention_expired")
            else "Warte auf Quelle nach Neustart; letzter bekannter Standort"
            if source_status == "restoring"
            else "Gerät offline; letzter bekannter Standort (max. 12 Stunden)"
            if source_status == "offline"
            else "Quelle nicht verfügbar; letzter bekannter Standort (max. 12 Stunden)"
            if stale
            else "Adressabfrage fehlgeschlagen; erneuter Versuch folgt"
            if target_attrs.get("geocoding_error")
            else "Aktiv, noch ohne Adresse"
            if target.get("state") == "unavailable"
            else "Aktiv"
        ),
        "latitude": stored_location[0] if stale else source_attrs.get("latitude"),
        "longitude": stored_location[1] if stale else source_attrs.get("longitude"),
        "source_status": source_status,
        "location_stale": stale,
        "offline_since": target_attrs.get("offline_since"),
        "retention_expires_at": target_attrs.get("retention_expires_at"),
        "last_valid_source_at": target_attrs.get("last_valid_source_at"),
        "gps_accuracy": source_attrs.get("gps_accuracy"),
        "zone": zone_text or "—",
        "name": target_attrs.get("Name") or "N/A",
        "thoroughfare": target_attrs.get("Thoroughfare") or "N/A",
        "house_number": target_attrs.get("Sub Thoroughfare") or "N/A",
        "locality": target_attrs.get("Locality") or "N/A",
        "postal_code": target_attrs.get("Postal Code") or "N/A",
        "last_geocoded": target_attrs.get("last_geocoded") or "—",
        "geocoding_error": target_attrs.get("geocoding_error") or "—",
    }

    with STATUS_LOCK:
        STATUS["trackers"][source_id] = item
        STATUS["last_scan"] = datetime.now(UTC).isoformat()
        STATUS["error"] = None


def set_ingress_error(message: str) -> None:
    """Expose the last main-loop error on the Ingress page."""
    with STATUS_LOCK:
        STATUS["error"] = message
        STATUS["last_scan"] = datetime.now(UTC).isoformat()


def status_snapshot() -> dict[str, Any]:
    """Return a JSON-safe copy of the current Ingress status."""
    with STATUS_LOCK:
        snapshot = json.loads(json.dumps(STATUS, ensure_ascii=False))

    snapshot["options"] = load_options()
    return snapshot


def validated_options(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate options submitted from the Ingress UI."""
    raw_extra = payload.get("extra_trackers", [])
    if not isinstance(raw_extra, list):
        raise AppError("Zusätzliche Tracker müssen als Liste übergeben werden.")

    extra_trackers: list[str] = []
    for entity_id in raw_extra:
        if not isinstance(entity_id, str) or not re.fullmatch(
            r"device_tracker\.[a-z0-9_]+", entity_id
        ):
            raise AppError(f"Ungültiger Tracker: {entity_id}")
        if entity_id not in extra_trackers:
            extra_trackers.append(entity_id)

    current = load_options()
    return {
        **current,
        "extra_trackers": extra_trackers,
    }


INGRESS_HTML = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HA Geocoded Tracker</title>
<style>
:root {
  color-scheme: dark;
  --bg: #111315;
  --panel: #1c1f22;
  --line: #34383d;
  --text: #e8eaed;
  --muted: #a8adb4;
  --accent: #03a9f4;
  --ok: #66bb6a;
  --input: #111315;
  --button: #25292d;
  --row-line: rgba(255,255,255,.055);
  --error: #ef9a9a;
  --notice: #ffcf66;
}
:root[data-theme="light"] { color-scheme:light; --bg:#f5f6f8; --panel:#ffffff; --line:#d4d8dd; --text:#202124; --muted:#5f6368; --accent:#0079b5; --ok:#2e7d32; --input:#f5f6f8; --button:#eef1f4; --row-line:rgba(0,0,0,.08); --error:#b3261e; --notice:#755500; }
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--text);
}
main { max-width: 1180px; margin: 0 auto; padding: 22px; }
header { display:grid; grid-template-columns:1fr auto; grid-template-rows:auto auto; column-gap:20px; margin-bottom:20px; align-items:start; }
.header-left { grid-column:1; grid-row:1 / 3; }
.header-right { grid-column:2; grid-row:1; justify-self:end; }
header > .status { grid-column:2; grid-row:2; align-self:end; padding-bottom:2px; }
.header-left { display:flex; align-items:center; gap:14px; min-width:0; }
.header-logo { width:52px; height:52px; flex:0 0 52px; border-radius:10px; display:block; }
.header-title { min-width:0; }
.header-right { display:flex; align-items:flex-start; gap:12px; }
button, input, select { font: inherit; }
button {
  border:1px solid var(--line); background:var(--button); color:var(--text);
  border-radius:8px; padding:9px 13px; cursor:pointer;
}
button:hover { border-color:#586069; }
button.primary { background:var(--accent); color:#ffffff; border-color:var(--accent); font-weight:600; }
#backButton { border:0; background:transparent; padding:0; border-radius:0; color:var(--muted); font-size:13px; white-space:nowrap; }
#backButton:hover { color:var(--text); text-decoration:underline; }
#backButton:focus-visible { outline:2px solid var(--accent); outline-offset:4px; }
h1 { font-size: 25px; margin: 0 0 5px; font-weight: 600; }
.subtitle { color: var(--muted); font-size: 14px; }
.status { color: var(--muted); font-size: 13px; text-align:right; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:16px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:12px; overflow:hidden; }
.card-head { padding:16px 18px; border-bottom:1px solid var(--line); }
.card-head h2 { margin:0 0 4px; font-size:18px; font-weight:600; }
.entity { color:var(--muted); font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:12px; word-break:break-all; }
.rows { padding:8px 18px 14px; }
.row { display:grid; grid-template-columns:135px 1fr; gap:12px; padding:8px 0; border-bottom:1px solid var(--row-line); }
.row:last-child { border-bottom:0; }
.label { color:var(--muted); font-size:13px; }
.value { font-size:14px; word-break:break-word; }
.sensor { color:var(--accent); }
.badge { display:inline-block; padding:3px 8px; border-radius:999px; background:rgba(102,187,106,.14); color:var(--ok); font-size:12px; }
.empty, .error { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:20px; color:var(--muted); }
.settings { margin:0 0 18px; padding:18px; background:var(--panel); border:1px solid var(--line); border-radius:12px; }
.setup-notice { margin-bottom:18px; padding:18px; border:1px solid #a17d28; border-radius:12px; background:rgba(255,193,7,.08); }
.setup-notice strong { color:var(--notice); }
.setup-notice p { margin:8px 0 0; font-size:14px; line-height:1.5; }
.settings h2 { margin:0 0 14px; font-size:18px; }
.settings-grid { display:grid; grid-template-columns:repeat(4,minmax(150px,1fr)); gap:14px; }
.field { display:flex; flex-direction:column; gap:6px; }
.field label { color:var(--muted); font-size:13px; }
.field input[type="number"], .field select {
  width:100%; padding:9px 10px; background:var(--input); color:var(--text);
  border:1px solid var(--line); border-radius:8px;
}
.check { display:flex; align-items:center; gap:9px; min-height:40px; }
.tracker-field { grid-column: span 3; }
.tracker-list {
  display:grid;
  grid-template-columns:repeat(auto-fit,minmax(230px,1fr));
  gap:8px 12px;
  padding:10px 12px;
  background:var(--input);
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
.location-update { margin-left:auto; flex-shrink:0; }
.location-update-status { display:block; text-align:right; margin-top:8px; }
.save-status { color:var(--muted); font-size:13px; }
.error { border-color:#8b3a3a; color:var(--error); margin-bottom:16px; }
@media (max-width:600px) {
  main { padding:14px; }
  header { grid-template-columns:1fr auto; }
  .header-left { margin-bottom:10px; }
  .header-logo { width:46px; height:46px; flex-basis:46px; border-radius:9px; }
  .header-left { grid-row:1; }
  .header-right { width:auto; margin:0; }
  header > .status { grid-column:1 / -1; grid-row:2; text-align:left; margin-top:10px; }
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
  <div class="header-left">
    <img class="header-logo" src="app_icon.png" alt="" width="52" height="52">
    <div class="header-title">
      <h1>HA Geocoded Tracker</h1>
      <div class="subtitle" data-i18n="Die Standorte deiner Geräte auf einen Blick">Die Standorte deiner Geräte auf einen Blick</div>
    </div>
  </div>
  <div class="header-right">
    <button id="backButton" type="button" data-i18n="← Zurück zur App">← Zurück zur App</button>
  </div>
  <div class="status" id="status" data-i18n="Lade …">Lade …</div>
</header>
<div id="error"></div>
<section id="setupNotice" class="setup-notice" role="status" aria-live="polite" hidden>
  <strong data-i18n="Einmalig Home Assistant neu starten">Einmalig Home Assistant neu starten</strong>
  <p data-i18n="Damit deine Standortsensoren eingerichtet werden, starte Home Assistant einmal neu.\n  Lass diese App dabei weiterlaufen. Der Hinweis verschwindet, sobald die Einrichtung abgeschlossen ist.">Damit deine Standortsensoren eingerichtet werden, starte Home Assistant einmal neu.
  Lass diese App dabei weiterlaufen. Der Hinweis verschwindet, sobald die Einrichtung abgeschlossen ist.</p>
</section>
<section class="settings">
  <h2 data-i18n="Einstellungen">Einstellungen</h2>
  <div class="settings-grid">
    <div class="field tracker-field">
      <label data-i18n="Zusätzliche Tracker">Zusätzliche Tracker</label>
      <div id="extraTrackers" class="tracker-list">
        <span class="subtitle" data-i18n="Lade verfügbare GPS-Tracker …">Lade verfügbare GPS-Tracker …</span>
      </div>
      <span class="subtitle" data-i18n="iCloud-Tracker werden automatisch erkannt und müssen hier nicht ausgewählt werden.">iCloud-Tracker werden automatisch erkannt und müssen hier nicht ausgewählt werden.</span>
    </div>
  </div>
  <div class="settings-footer">
    <button class="primary" id="saveSettings" type="button" data-i18n="Speichern">Speichern</button>
    <span class="save-status" id="saveStatus"></span>
    <button class="location-update" id="locationUpdate" type="button" data-i18n="Location update">Location update</button>
  </div>
  <span class="save-status location-update-status" id="locationUpdateStatus" role="status"></span>
</section>
<div class="grid" id="grid"></div>
<details class="settings"><summary data-i18n="Info und Hilfe">Info und Hilfe</summary>
<h3 data-i18n="Einrichtung">Einrichtung</h3><p data-i18n="Richte iCloud in Home Assistant ein. Starte diese App und danach Home Assistant einmal neu. Lass die App dabei weiterlaufen. Nach Companion-Updates erinnert dich Home Assistant an einen nötigen Neustart.">Richte iCloud in Home Assistant ein. Starte diese App und danach Home Assistant einmal neu. Lass die App dabei weiterlaufen. Nach Companion-Updates erinnert dich Home Assistant an einen nötigen Neustart.</p>
<h3 data-i18n="Verwendung">Verwendung</h3><p data-i18n="iCloud-Geräte erscheinen automatisch. Wähle weitere GPS-Tracker aus und speichere die Auswahl. Die Standortaktualisierung fragt alle geladenen iCloud-Konten ab. Der Hinweis verschwindet nach der Core-Antwort, spätestens nach 30 Sekunden; das garantiert keinen neuen Standort eines ausgeschalteten Geräts.">iCloud-Geräte erscheinen automatisch. Wähle weitere GPS-Tracker aus und speichere die Auswahl. Die Standortaktualisierung fragt alle geladenen iCloud-Konten ab. Der Hinweis verschwindet nach der Core-Antwort, spätestens nach 30 Sekunden; das garantiert keinen neuen Standort eines ausgeschalteten Geräts.</p>
<h3 data-i18n="Offline-Geräte">Offline-Geräte</h3><p data-i18n="Der letzte Standort und die Zone bleiben bis zu zwölf Stunden erhalten. Danach wird der Sensor nicht verfügbar; die ID bleibt erhalten. Ein Neustart verlängert die Frist nicht. Bei bestätigter Registry-Entfernung oder Abwahl eines Zusatztrackers wird der Sensor entfernt.">Der letzte Standort und die Zone bleiben bis zu zwölf Stunden erhalten. Danach wird der Sensor nicht verfügbar; die ID bleibt erhalten. Ein Neustart verlängert die Frist nicht. Bei bestätigter Registry-Entfernung oder Abwahl eines Zusatztrackers wird der Sensor entfernt.</p>
<h3 data-i18n="Sprache und Darstellung">Sprache und Darstellung</h3><p data-i18n="Sprache und Hell-/Dunkelmodus folgen deinem HA-Profil. Falls diese Einstellungen nicht erreichbar sind, gelten Browsersprache und Systemdesign. Nicht unterstützte Sprachen verwenden Englisch. Gerätenamen, Adressen, Zonen und technische IDs bleiben unverändert.">Sprache und Hell-/Dunkelmodus folgen deinem HA-Profil. Falls diese Einstellungen nicht erreichbar sind, gelten Browsersprache und Systemdesign. Nicht unterstützte Sprachen verwenden Englisch. Gerätenamen, Adressen, Zonen und technische IDs bleiben unverändert.</p>
<h3 data-i18n="Datenschutz und fehlende Adressen">Datenschutz und fehlende Adressen</h3><p data-i18n="Zur Adresssuche werden nur Koordinaten an den Kartendienst gesendet, standardmäßig OpenStreetMap Nominatim. Namen und HA-Zugangsdaten werden nicht übertragen. Fehlende Adressen können durch unvollständige Kartendaten entstehen; vorübergehende Fehler werden automatisch erneut versucht.">Zur Adresssuche werden nur Koordinaten an den Kartendienst gesendet, standardmäßig OpenStreetMap Nominatim. Namen und HA-Zugangsdaten werden nicht übertragen. Fehlende Adressen können durch unvollständige Kartendaten entstehen; vorübergehende Fehler werden automatisch erneut versucht.</p>
</details>

<p class="subtitle"><span data-i18n="Adressdaten:">Adressdaten:</span> <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a> · <a href="https://operations.osmfoundation.org/policies/nominatim/" target="_blank" rel="noopener" data-i18n="Nominatim-Nutzungsbedingungen">Nominatim-Nutzungsbedingungen</a></p>
</main>
<script>

const normalizeText = value => Array.from(String(value ?? ""), c => c.trim() ? c : " ").join("").split(" ").filter(Boolean).join(" ");
const TRANSLATIONS = Object.fromEntries(Object.entries(__TRANSLATIONS__).map(([language, texts]) =>
  [language, Object.fromEntries(Object.entries(texts).map(([key, value]) => [normalizeText(key), value]))]
));
let uiLanguage = "de";
let lastData = null;
let preferenceSignature = null;
function tr(key) { return TRANSLATIONS[uiLanguage]?.[normalizeText(key)] || TRANSLATIONS.en[normalizeText(key)] || key; }
function syncPreferences() {
  let language = navigator.language || "en";
  let dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  try {
    const hass = window.parent.document.querySelector("home-assistant")?.hass;
    if (hass) {
      language = hass.locale?.language || hass.language || language;
      if (typeof hass.themes?.darkMode === "boolean") dark = hass.themes.darkMode;
    }
  } catch { /* Standalone or cross-origin: use browser preferences. */ }
  language = String(language).toLowerCase().split(/[-_]/)[0];
  if (language === "no") language = "nb";
  if (!Object.hasOwn(TRANSLATIONS, language)) language = "en";
  const signature = language + ":" + dark;
  if (signature === preferenceSignature) return;
  const languageChanged = uiLanguage !== language;
  uiLanguage = language;
  preferenceSignature = signature;
  document.documentElement.lang = language;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelectorAll("[data-i18n]").forEach(el => {
    el.textContent = tr(el.dataset.i18n);
  });
  if (languageChanged) {
    settingsSignature = null;
    if (document.getElementById("saveSettings").disabled) document.getElementById("saveStatus").textContent = tr("Speichere …");
    if (document.getElementById("locationUpdate").disabled) document.getElementById("locationUpdateStatus").textContent = tr("iCloud wird abgefragt …");
  }
  if (lastData) render(lastData);
}

const esc = (v) => String(v ?? "—")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");
function localTime(value, timeZone) {
  if (!value || value === "—" || !timeZone) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  try {
    const formatter = new Intl.DateTimeFormat(uiLanguage, {
      timeZone, day: "2-digit", month: "2-digit", year: "numeric",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
    });
    if (uiLanguage !== "de") return formatter.format(date);
    const parts = formatter.formatToParts(date);
    const p = Object.fromEntries(parts.map(part => [part.type, part.value]));
    return `${p.day}.${p.month}.${p.year}, ${p.hour}:${p.minute}:${p.second}`;
  } catch {
    return "—";
  }
}
function row(label, value, cls="") {
  return '<div class="row"><div class="label">'+esc(label)+'</div><div class="value '+esc(cls)+'">'+esc(value)+'</div></div>';
}
let appSlug = null;
let settingsSignature = null;
let settingsDirty = false;
let refreshing = false;
document.getElementById("extraTrackers").addEventListener("change", () => { settingsDirty = true; });

function render(data) {
  lastData = data;
  const status = document.getElementById("status");
  const trackers = Object.values(data.trackers || {});
  appSlug = data.app_slug || appSlug;
  const signature = JSON.stringify([data.options, data.available_extra_trackers]);
  if (!settingsDirty && signature !== settingsSignature && data.options) {
    const selected = new Set(data.options.extra_trackers || []);
    const candidates = data.available_extra_trackers || [];
    const holder = document.getElementById("extraTrackers");
    if (!candidates.length) {
      holder.innerHTML = '<span class="subtitle">'+esc(tr("Keine weiteren GPS-Tracker gefunden."))+'</span>';
    } else {
      holder.innerHTML = candidates.map(t => {
        const checked = selected.has(t.entity_id) ? " checked" : "";
        const disabled = t.available || selected.has(t.entity_id) ? "" : " disabled";
        const suffix = t.available ? "" : tr(" · aktuell ohne GPS");
        return '<label class="tracker-option">'+
          '<input type="checkbox" class="extra-tracker" value="'+esc(t.entity_id)+'"'+checked+disabled+'>'+
          '<span>'+esc(t.name)+suffix+'<small>'+esc(t.entity_id)+'</small></span>'+
          '</label>';
      }).join("");
    }
    settingsSignature = signature;
  }
  status.textContent = trackers.length + " " + tr("Tracker") + " · " + tr("Letzte Prüfung:") + " " + localTime(data.last_scan, data.time_zone);
  document.getElementById("error").innerHTML = data.error ? '<div class="error">'+esc(tr("Standortdaten konnten nicht geladen werden."))+'</div>' : "";
  document.getElementById("setupNotice").hidden =
    !(
      data.restart_required &&
      data.companion_version &&
      data.loaded_companion_version !== data.companion_version
    );
  const grid = document.getElementById("grid");
  if (!trackers.length) {
    grid.innerHTML = '<div class="empty">'+esc(tr("Noch keine passenden iCloud-GPS-Tracker gefunden."))+'</div>';
    return;
  }
  grid.innerHTML = trackers.map(t => {
    const coords = String(t.latitude ?? "—") + ", " + String(t.longitude ?? "—");
    const accuracy = t.gps_accuracy == null ? "—" : String(t.gps_accuracy) + " m";
    return '<section class="card">'+
      '<div class="card-head"><h2>'+esc(t.source_name)+'</h2><div class="entity">'+esc(t.source_entity_id)+'</div></div>'+
      '<div class="rows">'+
      row(tr("Erzeugter Sensor"), t.target_entity_id, "sensor")+
      row(tr("Sensorzustand"), t.sensor_state)+
      row(tr("Sensorstatus"), tr(t.sensor_status))+
      (t.location_stale ? row(tr("Quelle nicht verfügbar seit"), localTime(t.offline_since, data.time_zone)) : "")+
      (t.location_stale ? row(tr("Aufbewahrt bis"), localTime(t.retention_expires_at, data.time_zone)) : "")+
      row(tr("Letzte brauchbare Quellenmeldung"), localTime(t.last_valid_source_at, data.time_zone))+
      row(tr("Adresse"), t.name)+
      row(tr("Straße"), t.thoroughfare)+
      row(tr("Hausnummer"), t.house_number)+
      row(tr("PLZ / Ort"), String(t.postal_code)+" "+String(t.locality))+
      row(tr("Zone"), t.zone)+
      row(tr("Koordinaten"), coords)+
      row(tr("GPS-Genauigkeit"), accuracy)+
      row(tr("Letzte erfolgreiche Adressabfrage"), localTime(t.last_geocoded, data.time_zone))+
      (t.geocoding_error && t.geocoding_error !== "—" && !t.location_stale ? row(tr("Hinweis"), tr("Bei der nächsten Standortaktualisierung wird die Adresse erneut abgefragt.")) : "")+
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
  const button = document.getElementById("saveSettings");
  button.disabled = true;
  settingsDirty = true;
  saveStatus.textContent = tr("Speichere …");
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
    saveStatus.textContent = tr("Gespeichert");
    settingsDirty = false;
    settingsSignature = null;
    await refresh();
  } catch (e) {
    saveStatus.textContent = tr("Einstellungen konnten nicht gespeichert werden.");
  } finally {
    button.disabled = false;
  }
});

document.getElementById("locationUpdate").addEventListener("click", async () => {
  const button = document.getElementById("locationUpdate");
  if (button.disabled) return;
  const status = document.getElementById("locationUpdateStatus");
  const controller = new AbortController();
  button.disabled = true;
  status.textContent = tr("iCloud wird abgefragt …");
  const fallback = setTimeout(() => {
    status.textContent = "";
    controller.abort();
  }, 30000);
  try {
    const response = await fetch("api/location-update", {method: "POST", signal: controller.signal});
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error();
    status.textContent = "";
    await refresh();
  } catch {
    status.textContent = controller.signal.aborted ? "" : tr("Standortaktualisierung fehlgeschlagen");
  } finally {
    clearTimeout(fallback);
    button.disabled = false;
  }
});

async function refresh() {
  if (refreshing || document.hidden) return;
  refreshing = true;
  const controller = new AbortController();
  statusController = controller;
  try {
    const r = await fetch("api/status", {cache:"no-store", signal:controller.signal});
    if (!r.ok) throw new Error("HTTP " + r.status);
    const data = await r.json();
    if (!controller.signal.aborted && !document.hidden) render(data);
  } catch (e) {
    if (!controller.signal.aborted) {
      document.getElementById("error").innerHTML = '<div class="error">'+esc(tr("Status konnte nicht geladen werden:"))+'</div>';
    }
  } finally {
    if (statusController === controller) {
      statusController = null;
      refreshing = false;
    }
  }
}
let statusController = null;
let statusStream = null;
function showStatusConnectionError() {
  document.getElementById("error").innerHTML = '<div class="error">'+esc(tr("Status konnte nicht geladen werden:"))+'</div>';
}
function syncStatusConnection() {
  if (document.hidden) {
    if (statusStream) statusStream.close();
    statusStream = null;
    if (statusController) statusController.abort();
    statusController = null;
    refreshing = false;
    return;
  }
  if (statusStream) return;
  if (typeof EventSource === "undefined") {
    refresh(); // One snapshot when shown; manual refresh remains available.
    return;
  }
  const stream = new EventSource("api/events");
  statusStream = stream;
  stream.onmessage = event => {
    if (statusStream !== stream || document.hidden) return;
    try {
      const data = JSON.parse(event.data);
      if (statusController) statusController.abort();
      statusController = null;
      refreshing = false;
      render(data);
    } catch { showStatusConnectionError(); }
  };
  stream.onerror = () => {
    // EventSource reconnects automatically and receives a fresh snapshot.
    if (statusStream === stream && !document.hidden) showStatusConnectionError();
  };
}
document.addEventListener("visibilitychange", syncStatusConnection);
window.addEventListener("pagehide", () => {
  if (statusStream) statusStream.close();
  statusStream = null;
  if (statusController) statusController.abort();
  statusController = null;
  refreshing = false;
});
window.addEventListener("pageshow", syncStatusConnection);
syncPreferences();
setInterval(() => { if (!document.hidden) syncPreferences(); }, 1000);
syncStatusConnection();
</script>
</body>
</html>
"""


INGRESS_HTML = INGRESS_HTML.replace(
    "__TRANSLATIONS__",
    Path(__file__).with_name("ingress_translations.json").read_text(encoding="utf-8"),
)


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
        if path.endswith("/api/events"):
            self._stream_status()
            return
        if path.endswith("/api/status") or path == "/api/status":
            self._send_json(200, status_snapshot())
            return
        if path.endswith("/app_icon.png") or path == "/app_icon.png":
            try:
                body = Path("/app_icon.png").read_bytes()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        body = INGRESS_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stream_status(self) -> None:
        """Send snapshots only when changed, with small proxy keepalives."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        revision = -1
        last_payload = None
        try:
            while True:
                with STATUS_CHANGED:
                    STATUS_CHANGED.wait_for(
                        lambda: STATUS_REVISION != revision,
                        timeout=STATUS_HEARTBEAT_SECONDS,
                    )
                    revision = STATUS_REVISION
                payload = json.dumps(status_snapshot(), ensure_ascii=False)
                if payload != last_payload:
                    self.wfile.write(("data: " + payload + "\n\n").encode("utf-8"))
                    last_payload = payload
                else:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except OSError:
            pass  # Tab hidden, closed, or proxy disconnected.

    def do_POST(self) -> None:
        """Handle settings updates from the Ingress UI."""
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if path.endswith("/api/location-update"):
            try:
                # Core 2026.10.0 accepts an empty payload and updates all loaded
                # iCloud accounts. No entity/config-entry target is supported.
                request_json(
                    f"{CORE_API}/services/icloud/update",
                    method="POST",
                    headers=core_headers(),
                    payload={},
                    timeout=30,
                )
            except AppError:
                # Never return upstream response bodies or credentials to Ingress.
                self._send_json(502, {"ok": False, "error": "Standortaktualisierung fehlgeschlagen"})
                return
            SCAN_REQUESTED.set()
            STATES_CHANGED.set()
            self._send_json(200, {"ok": True})
            return
        if not (path.endswith("/api/options") or path == "/api/options"):
            self._send_json(404, {"ok": False, "error": "Not found"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 65536:
                raise AppError("Ungültige Größe der Einstellungsdaten.")
            raw = self.rfile.read(length).decode("utf-8")
            payload = json.loads(raw) if raw else {}
            if not isinstance(payload, dict):
                raise AppError("Ungültige Einstellungsdaten.")
            with OPTIONS_LOCK:
                options = validated_options(payload)
                save_app_options(options)
                write_options_file(options)
        except (ValueError, AppError, OSError) as err:
            self._send_json(400, {"ok": False, "error": str(err)})
            return

        SCAN_REQUESTED.set()
        STATES_CHANGED.set()
        notify_status_changed()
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


def refresh_overview(states: list[dict[str, Any]], extra_trackers: set[str]) -> None:
    """Render cached tracker and sensor states without querying Core."""
    state_by_id = {
        str(state.get("entity_id")): state
        for state in states
        if state.get("entity_id")
    }
    icloud_trackers, sensors = companion_sources(states)
    excluded = companion_excluded_sources(states)
    visible_states = [state for state in states if state.get("entity_id") not in excluded]
    visible_extras = extra_trackers - excluded
    sensors = {source: target for source, target in sensors.items() if source not in excluded}
    sources = find_trackers(visible_states, visible_extras, icloud_trackers - excluded, sensors)
    candidates = extra_tracker_candidates(
        visible_states, visible_extras, icloud_trackers | excluded
    )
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
        source_id = str(source.get("entity_id") or "")
        target_id = sensors.get(source_id)
        update_ingress_status(
            source,
            state_by_id.get(target_id),
            target_id,
        )

    with STATUS_LOCK:
        STATUS["last_scan"] = datetime.now(UTC).isoformat()
        STATUS["error"] = None


def sync_control_state(states: list[dict[str, Any]], options: dict[str, Any], required_version: str) -> None:
    """Publish selection/configuration only when the control entity changed."""
    attributes = {
        "friendly_name": "HA Geocoded Tracker Control",
        "icon": "mdi:map-marker-radius",
        "extra_trackers": sorted(options.get("extra_trackers", [])),
        "geocoding_url": options["geocoding_url"],
        "companion_status": STATUS.get("companion_status", "unknown"),
        "required_companion_version": required_version,
    }
    current = next((state for state in states if state.get("entity_id") == CONTROL_ENTITY_ID), {})
    if current.get("state") != "ready" or current.get("attributes") != attributes:
        set_state(CONTROL_ENTITY_ID, "ready", attributes)


def main() -> None:
    """Run the app."""
    options = load_options()
    setup_logging(str(options.get("log_level", "info")))
    start_ingress_server()
    dismiss_legacy_restart_notification()

    LOG.info("Starting HA Geocoded Tracker (event-driven updates)")

    stream = CoreStateStream()
    stream.start()
    discovery_published = False
    SCAN_REQUESTED.set()
    while True:
        retry_delay = None
        try:
            STATES_CHANGED.clear()
            full_scan = SCAN_REQUESTED.is_set()
            if full_scan:
                SCAN_REQUESTED.clear()
            options = load_options()
            extra_trackers = {
                str(entity_id)
                for entity_id in options.get("extra_trackers", [])
                if str(entity_id).startswith("device_tracker.")
            }
            LOG.setLevel(
                getattr(
                    logging,
                    str(options.get("log_level", "info")).upper(),
                    logging.INFO,
                )
            )

            if full_scan:
                # Application startup does not imply Core has finished starting.
                # A stored discovery message is replayed by Core on its next start.
                ha_config = get_ha_config()
                with STATUS_LOCK:
                    STATUS["time_zone"] = ha_config.get("time_zone")
                if ha_config.get("state") != "RUNNING":
                    LOG.info("Waiting for Home Assistant Core to finish starting")
                    SCAN_REQUESTED.set()
                    STATES_CHANGED.wait(CORE_RETRY_INTERVAL_SECONDS)
                    continue
                if not discovery_published:
                    discovery_published = ensure_supervisor_discovery()
                    if not discovery_published:
                        raise AppError("Supervisor discovery is temporarily unavailable")

                refresh_companion_diagnostics()
                states = stream.refresh()
                required_companion_version = pending_companion_version(states)
                with STATUS_LOCK:
                    STATUS["restart_required"] = bool(required_companion_version)
                sync_control_state(states, options, required_companion_version)
            else:
                states = stream.snapshot()

            refresh_overview(states, extra_trackers)

        except AppError as err:
            SCAN_REQUESTED.set()
            retry_delay = CORE_RETRY_INTERVAL_SECONDS
            if is_transient_core_error(err):
                LOG.info("Home Assistant Core is temporarily unavailable: %s", err)
                with STATUS_LOCK:
                    STATUS["last_scan"] = datetime.now(UTC).isoformat()
                    STATUS["error"] = None
            else:
                LOG.error("%s", err)
                set_ingress_error(str(err))
        except Exception as err:
            SCAN_REQUESTED.set()
            retry_delay = CORE_RETRY_INTERVAL_SECONDS
            LOG.exception("Unexpected error")
            set_ingress_error(f"Unexpected error: {err}")

        notify_status_changed()
        STATES_CHANGED.wait(retry_delay)


if __name__ == "__main__":
    main()

