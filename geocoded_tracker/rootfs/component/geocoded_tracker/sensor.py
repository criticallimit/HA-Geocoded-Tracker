"""Sensor platform for HA Geocoded Tracker."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from math import asin, cos, isfinite, radians, sin, sqrt
from typing import Any

from homeassistant.components.sensor import RestoreSensor
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    TrackStates,
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_state_change_filtered,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.start import async_at_started

from .const import (
    CONTROL_ENTITY_ID,
    DOMAIN,
    GPS_JITTER_THRESHOLD_METERS,
    RUNTIME_ENTITY_ID,
    VERSION,
)
from .geocoder import GeocoderError, NominatimGeocoder

_LOGGER = logging.getLogger(__name__)
EARTH_RADIUS_METERS = 6_371_000.0
RETENTION = timedelta(hours=12)


def _timestamp(value: Any) -> datetime | None:
    """Read only timezone-aware persisted timestamps."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if not parsed.tzinfo or parsed > datetime.now(UTC):
            return None
        return parsed.astimezone(UTC)
    except ValueError:
        return None


def _source_status(state: State | None) -> str:
    if state is None:
        return "missing"
    if state.attributes.get("restored"):
        return "restoring"
    if state.state in ("unknown", "unavailable", ""):
        return state.state or "unknown"
    if state.attributes.get("device_status") in (
        "offline",
        "pending",
        "unregistered",
        "error",
    ):
        return str(state.attributes["device_status"])
    return "available" if _tracker_has_position(state) else "no_position"


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
        return number if isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1 = radians(lat1)
    p2 = radians(lat2)
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(p1) * cos(p2) * sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_METERS * asin(sqrt(min(1.0, max(0.0, a))))


def _tracker_has_position(state: State) -> bool:
    return (
        state.entity_id.startswith("device_tracker.")
        and (lat := _as_float(state.attributes.get("latitude"))) is not None
        and (lon := _as_float(state.attributes.get("longitude"))) is not None
        and -90 <= lat <= 90
        and -180 <= lon <= 180
    )


def _is_icloud_tracker(hass: HomeAssistant, entry: Any) -> bool:
    """Identify iCloud trackers by their owning integration, not attributes."""
    if not entry.entity_id.startswith("device_tracker."):
        return False
    config_entry = (
        hass.config_entries.async_get_entry(entry.config_entry_id)
        if entry.config_entry_id
        else None
    )
    return entry.platform == "icloud" or (
        config_entry is not None and config_entry.domain == "icloud"
    )


def _icloud_trackers(
    hass: HomeAssistant, *, excluded: bool = False
) -> set[str]:
    """Separate visible iCloud sources from hidden or disabled sources."""
    return {
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if _is_icloud_tracker(hass, entry)
        and bool(entry.disabled_by or getattr(entry, "hidden_by", None)) == excluded
    }


def source_is_visible(hass: HomeAssistant, source_id: str) -> bool:
    """Do not schedule geocoding for a disabled or hidden iCloud source."""
    entry = er.async_get(hass).async_get(source_id)
    return entry is None or (
        not entry.disabled_by
        and not (
            getattr(entry, "hidden_by", None) and _is_icloud_tracker(hass, entry)
        )
    )


def _selected_trackers(hass: HomeAssistant) -> set[str]:
    selected = _icloud_trackers(hass)
    control = hass.states.get(CONTROL_ENTITY_ID)
    if control is not None:
        extras = control.attributes.get("extra_trackers", [])
        if isinstance(extras, (list, tuple)):
            selected.update(str(item) for item in extras)

    return selected - _icloud_trackers(hass, excluded=True)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up and dynamically maintain geocoded sensors."""
    manager = TrackerEntityManager(
        hass,
        async_add_entities,
        hass.data[DOMAIN][entry.entry_id]["geocoder"],
        entry=entry,
    )
    entry.async_on_unload(manager.async_stop)
    await manager.async_load()
    entry.async_on_unload(
        async_track_state_change_event(
            hass,
            [CONTROL_ENTITY_ID],
            manager.async_control_changed,
        )
    )
    entry.async_on_unload(
        async_track_state_change_filtered(
            hass,
            TrackStates(False, set(), {"device_tracker"}),
            manager.async_tracker_changed,
        ).async_remove
    )
    entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            manager.async_registry_changed,
        )
    )
    entry.async_on_unload(async_at_started(hass, manager.async_started))
    await manager.async_reconcile()
    hass.data[DOMAIN][entry.entry_id]["manager"] = manager


class TrackerEntityManager:
    """Create sensors for automatically selected source trackers."""

    def __init__(
        self,
        hass: HomeAssistant,
        async_add_entities: AddEntitiesCallback,
        geocoder: NominatimGeocoder,
        entry: ConfigEntry | None = None,
    ) -> None:
        self.hass = hass
        self._async_add_entities = async_add_entities
        self._geocoder = geocoder
        self._entry = entry
        self._entities: dict[str, GeocodedTrackerSensor] = {}
        self._lock = asyncio.Lock()
        self._stopped = False
        self._reconcile_task: asyncio.Task | None = None
        self._reconcile_pending = False
        self._records: dict[str, dict[str, Any]] = {}
        self._extras: set[str] = set()
        self._aliases: dict[str, str] = {}
        self._deleted_sources: set[str] = set()
        self._store = (
            Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.retention") if entry else None
        )

    async def async_load(self) -> None:
        if self._store and isinstance(data := await self._store.async_load(), dict):
            self._records = {
                key: value
                for key, value in data.get("sources", {}).items()
                if isinstance(key, str) and isinstance(value, dict)
            }
            self._extras = set(data.get("extras", []))
            self._aliases = dict(data.get("aliases", {}))
            self._deleted_sources = set(data.get("deleted_sources", []))
            registry = er.async_get(self.hass)
            self._deleted_sources = {
                source_id
                for source_id in self._deleted_sources
                if registry.async_get(source_id) is None
            }

    @callback
    def _save(self) -> None:
        if self._store and not self._stopped:
            self._store.async_delay_save(self._storage_data, 1)

    @callback
    def _storage_data(self) -> dict[str, Any]:
        return {
            "sources": deepcopy(self._records),
            "extras": sorted(self._extras),
            "aliases": dict(self._aliases),
            "deleted_sources": sorted(self._deleted_sources),
        }

    async def async_flush(self) -> None:
        if self._store:
            await self._store.async_save(self._storage_data())

    @callback
    def async_started(self, hass: HomeAssistant) -> None:
        for entity in self._entities.values():
            if entity._ready:
                entity._observe_source(hass.states.get(entity._source_entity_id))
        self._schedule_reconcile()

    def _selected_sources(self) -> set[str]:
        control = self.hass.states.get(CONTROL_ENTITY_ID)
        if control and control.state not in ("unavailable", "unknown"):
            extras = control.attributes.get("extra_trackers")
            if isinstance(extras, (list, tuple)):
                self._extras = {
                    self._aliases.get(item, item)
                    for item in extras
                    if isinstance(item, str) and item.startswith("device_tracker.")
                }
        excluded = _icloud_trackers(self.hass, excluded=True)
        selected = (_icloud_trackers(self.hass) | self._extras) - excluded
        # Preserve existing sensors and IDs, but suspend excluded iCloud sources.
        registry = er.async_get(self.hass)
        for source_id in self._records:
            if source_id in excluded or (
                (source := registry.async_get(source_id)) and source.disabled_by
            ):
                selected.add(source_id)
        return selected - self._deleted_sources

    def _rename_source(self, old: str, new: str) -> None:
        if old == new:
            return
        if old in self._records:
            self._records[new] = self._records.pop(old)
        if old in self._entities:
            entity = self._entities.pop(old)
            self._entities[new] = entity
            entity._source_entity_id = new
            if entity._ready:
                entity._listen_source()
                entity._observe_source(self.hass.states.get(new))
        if old in self._extras:
            self._extras.remove(old)
            self._extras.add(new)
        self._aliases = {
            key: new if value == old else value for key, value in self._aliases.items()
        }
        self._aliases[old] = new
        self._save()

    def _ensure_record(self, source_id: str) -> dict[str, Any]:
        registry = er.async_get(self.hass)
        source = registry.async_get(source_id)
        registry_id = source.id if source else None
        record = self._records.setdefault(source_id, {})
        unique_id = (
            f"registry_{registry_id}_geocoded_location"
            if registry_id
            else f"{source_id}_geocoded_location"
        )
        legacy_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{source_id}_geocoded_location"
        )
        if legacy_id and unique_id != f"{source_id}_geocoded_location":
            if registry.async_get_entity_id("sensor", DOMAIN, unique_id) is None:
                registry.async_update_entity(legacy_id, new_unique_id=unique_id)
        record.update(registry_id=registry_id, unique_id=unique_id)
        return record

    async def _remove_source(self, source_id: str, *, delete: bool) -> None:
        record = self._records.get(source_id, {})
        registry = er.async_get(self.hass)
        if entity := self._entities.pop(source_id, None):
            entity._cancel_updates()
            entity._delete_on_add = delete
            if entity._ready:
                await entity.async_remove()
        if delete:
            generated_id = registry.async_get_entity_id(
                "sensor", DOMAIN, record.get("unique_id", "")
            )
            if generated_id:
                registry.async_remove(generated_id)
            self._records.pop(source_id, None)
        self._save()

    async def async_reconcile(self) -> None:
        """Keep sensor entities aligned with the current tracker selection."""
        async with self._lock:
            if self._stopped:
                return
            control = self.hass.states.get(CONTROL_ENTITY_ID)
            url = control.attributes.get("geocoding_url") if control else None
            if url and self._geocoder.configure(str(url)):
                for entity in self._entities.values():
                    entity._last_geocoded_coordinates = None
                    current = self.hass.states.get(entity._source_entity_id)
                    if current and source_is_visible(self.hass, entity._source_entity_id):
                        entity._schedule_update(current)
            registry = er.async_get(self.hass)
            by_id = {item.id: item for item in registry.entities.values()}
            for source_id, record in list(self._records.items()):
                registry_id = record.get("registry_id")
                if registry_id and registry_id in by_id:
                    self._rename_source(source_id, by_id[registry_id].entity_id)
                elif registry_id:
                    # Registry is loaded before platform setup. Absence of a
                    # known registry identity is authoritative, unlike states.
                    if registry.async_get(source_id) is None:
                        self._deleted_sources.add(source_id)
                    else:
                        self._deleted_sources.discard(source_id)
                    await self._remove_source(source_id, delete=True)
            selected = self._selected_sources()
            for source_id in list(self._records):
                if source_id not in selected:
                    await self._remove_source(source_id, delete=True)
                elif source_id in self._entities and self._entities[source_id]._ready:
                    self._entities[source_id]._observe_source(
                        self.hass.states.get(source_id), observe=False
                    )

            new_entities: list[GeocodedTrackerSensor] = []
            for source_id in sorted(selected):
                if source_id in self._entities:
                    continue
                state = self.hass.states.get(source_id)
                existing = self._records.get(source_id)
                legacy = registry.async_get_entity_id(
                    "sensor", DOMAIN, f"{source_id}_geocoded_location"
                )
                if not existing and not legacy and _source_status(state) != "available":
                    continue
                record = self._ensure_record(source_id)
                entity = GeocodedTrackerSensor(
                    self.hass,
                    source_id,
                    self._geocoder,
                    on_added=self.async_publish_sources,
                    entry=self._entry,
                    record=record,
                    persist=self._save,
                )
                self._entities[source_id] = entity
                new_entities.append(entity)

            if new_entities:
                self._async_add_entities(new_entities)

            self._save()
            self.async_publish_sources()

    @callback
    def async_publish_sources(self) -> None:
        """Publish real source membership and registered sensor IDs to the App."""
        if self._stopped:
            return
        registry = er.async_get(self.hass)
        sensors = {}
        excluded = _icloud_trackers(self.hass, excluded=True)
        for source_id in self._selected_sources() - excluded:
            entity_id = registry.async_get_entity_id(
                "sensor",
                DOMAIN,
                self._records.get(source_id, {}).get(
                    "unique_id", f"{source_id}_geocoded_location"
                ),
            )
            if entity_id:
                sensors[source_id] = entity_id
        runtime = self.hass.states.get(RUNTIME_ENTITY_ID)
        self.hass.states.async_set(
            RUNTIME_ENTITY_ID,
            runtime.state if runtime else "starting",
            {
                "version": VERSION,
                "icloud_trackers": sorted(_icloud_trackers(self.hass)),
                "excluded_trackers": sorted(excluded),
                "sensors": sensors,
            },
        )

    @callback
    def async_control_changed(self, event: Event) -> None:
        self._schedule_reconcile()

    @callback
    def async_tracker_changed(self, event: Event) -> None:
        """Reconcile when trackers appear or disappear.

        Position updates for already-managed trackers are handled by the sensor
        itself and do not need a full membership reconciliation.
        """
        source_id = str(event.data.get("entity_id") or "")
        new_state = event.data.get("new_state")
        if source_id in self._entities and new_state is not None:
            return
        self._schedule_reconcile()

    @callback
    def async_registry_changed(self, event: Event) -> None:
        """Reconcile iCloud membership when device_tracker registry entries change."""
        entity_id = str(event.data.get("entity_id") or "")
        old_entity_id = str(event.data.get("old_entity_id") or "")
        if not (
            entity_id.startswith("device_tracker.")
            or old_entity_id.startswith("device_tracker.")
        ):
            return
        if event.data.get("action") == "update" and old_entity_id:
            self._rename_source(old_entity_id, entity_id)
        elif event.data.get("action") == "remove":
            self._deleted_sources.add(entity_id)
        elif event.data.get("action") == "create":
            self._deleted_sources.discard(entity_id)
            self._aliases.pop(entity_id, None)
        self._schedule_reconcile()

    @callback
    def _schedule_reconcile(self) -> None:
        if self._stopped:
            return
        self._reconcile_pending = True
        if self._reconcile_task is None or self._reconcile_task.done():
            if self._entry:
                self._reconcile_task = self._entry.async_create_task(
                    self.hass,
                    self._drain_reconcile(),
                    "Reconcile geocoded trackers",
                    eager_start=False,
                )
            else:
                self._reconcile_task = self.hass.async_create_task(
                    self._drain_reconcile()
                )

    async def _drain_reconcile(self) -> None:
        while self._reconcile_pending and not self._stopped:
            self._reconcile_pending = False
            await self.async_reconcile()

    @callback
    def async_stop(self) -> None:
        """Prevent queued work from recreating sensors after entry unload."""
        self._stopped = True
        if self._reconcile_task:
            self._reconcile_task.cancel()
        for entity in self._entities.values():
            entity._cancel_updates()


class GeocodedTrackerSensor(RestoreSensor):
    """Real Home Assistant sensor attached to the source tracker's device."""

    _attr_icon = "mdi:map"
    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(
        self,
        hass: HomeAssistant,
        source_entity_id: str,
        geocoder: NominatimGeocoder,
        on_added: Callable[[], None] | None = None,
        entry: ConfigEntry | None = None,
        record: dict[str, Any] | None = None,
        persist: Callable[[], None] | None = None,
    ) -> None:
        self._record = record if record is not None else {}
        self._persist = persist or (lambda: None)
        self._source_status = "restoring"
        self._offline_since = _timestamp(self._record.get("offline_since"))
        self._last_valid_source_at = _timestamp(
            self._record.get("last_valid_source_at")
        )
        self._expiry_unsub: Callable[[], None] | None = None
        self._source_unsub: Callable[[], None] | None = None
        self._ready = False
        self._delete_on_add = False
        self._source_generation = 0
        self._source_entity_id = source_entity_id
        self._entry = entry
        self._geocoder = geocoder
        self._on_added = on_added
        self._update_lock = asyncio.Lock()
        self._update_task: asyncio.Task | None = None
        self._pending_state: State | None = None
        self._removed = False
        self._geocoding_error: str | None = None
        source = hass.states.get(source_entity_id)
        source_name = (
            source.attributes.get("friendly_name")
            if source
            else source_entity_id.split(".", 1)[-1]
        )
        source_object_id = source_entity_id.split(".", 1)[-1]
        self._attr_name = f"{source_name} Geocoded Location"
        self._attr_suggested_object_id = f"{source_object_id}_geocoded_location"
        self._attr_unique_id = self._record.get(
            "unique_id", f"{source_entity_id}_geocoded_location"
        )
        self._last_geocoded_coordinates: tuple[float, float] | None = None
        self._attributes: dict[str, Any] = {}
        self._value: str | None = None

    @property
    def native_value(self) -> str | None:
        return self._value

    @property
    def available(self) -> bool:
        if self._source_status in ("disabled", "hidden"):
            return False
        if self._offline_since and datetime.now(UTC) >= self._offline_since + RETENTION:
            return False
        return self._value is not None and bool(self._attributes)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            **self._attributes,
            "source_entity_id": self._source_entity_id,
            "geocoding_error": self._geocoding_error,
            "source_status": self._source_status,
            "location_stale": self._source_status != "available",
            "offline_since": self._offline_since.isoformat()
            if self._offline_since
            else None,
            "retention_expires_at": (self._offline_since + RETENTION).isoformat()
            if self._offline_since
            else None,
            "retention_expired": bool(
                self._offline_since
                and datetime.now(UTC) >= self._offline_since + RETENTION
            ),
            "last_valid_source_at": self._last_valid_source_at.isoformat()
            if self._last_valid_source_at
            else None,
        }

    async def async_added_to_hass(self) -> None:
        """Attach to source device, restore state and listen for changes."""
        await super().async_added_to_hass()
        if self._removed:
            # A source can be removed while platform addition is still queued.
            self.hass.async_create_task(self._async_discard(), eager_start=False)
            return

        registry = er.async_get(self.hass)
        source_entry = registry.async_get(self._source_entity_id)
        own_entry = registry.async_get(self.entity_id)

        if (
            source_entry is not None
            and source_entry.device_id
            and own_entry is not None
            and own_entry.device_id != source_entry.device_id
        ):
            try:
                registry.async_update_entity(
                    own_entry.entity_id,
                    device_id=source_entry.device_id,
                )
            except ValueError as err:
                _LOGGER.warning(
                    "Could not attach %s to source device %s: %s",
                    self.entity_id,
                    source_entry.device_id,
                    err,
                )

        last = await self.async_get_last_state()
        native = await self.async_get_last_sensor_data()
        snapshot = self._record.get("snapshot", {})
        if not isinstance(snapshot, dict):
            snapshot = {}
        value = snapshot.get("value") or (native.native_value if native else None)
        if not value and last and last.state not in ("unknown", "unavailable", ""):
            value = last.state  # Migration from pre-RestoreSensor versions.
        if isinstance(value, str) and value not in ("unknown", "unavailable", ""):
            self._value = value
        restored_attrs = snapshot.get("attributes") or (last.attributes if last else {})
        if not isinstance(restored_attrs, dict):
            restored_attrs = {}
        if isinstance(restored_attrs, dict):
            allowed = {
                "Administrative Area",
                "Areas Of Interest",
                "Country",
                "Inland Water",
                "ISO Country Code",
                "Locality",
                "Location",
                "Name",
                "Ocean",
                "Postal Code",
                "Sub Administrative Area",
                "Sub Locality",
                "Sub Thoroughfare",
                "Thoroughfare",
                "Time Zone",
                "Zones",
                "geocoded_coordinates",
                "geocoding_provider_id",
                "last_geocoded",
            }
            self._attributes = {
                key: value for key, value in restored_attrs.items() if key in allowed
            }
            location = self._attributes.get("geocoded_coordinates")
            if self._attributes.get("geocoding_provider_id") != getattr(
                self._geocoder, "provider_id", None
            ):
                location = None
            if isinstance(location, (list, tuple)) and len(location) >= 2:
                lat = _as_float(location[0])
                lon = _as_float(location[1])
                if (
                    lat is not None
                    and lon is not None
                    and -90 <= lat <= 90
                    and -180 <= lon <= 180
                ):
                    self._last_geocoded_coordinates = (lat, lon)

        if not self._offline_since:
            self._offline_since = _timestamp(restored_attrs.get("offline_since"))
        if not self._last_valid_source_at:
            self._last_valid_source_at = _timestamp(
                restored_attrs.get("last_valid_source_at")
            )
        # Legacy addresses without a trustworthy source observation never gain
        # a fresh 12-hour lease just because HA restarted.
        current = self.hass.states.get(self._source_entity_id)
        if _source_status(current) != "available" and not self._offline_since:
            self._offline_since = (
                self._last_valid_source_at or datetime.now(UTC) - RETENTION
            )
        self._ready = True
        self._listen_source()
        self.async_on_remove(self._cancel_updates)
        if self._on_added:
            self._on_added()
        self._observe_source(current, startup=True)

    async def _async_discard(self) -> None:
        await self.async_remove()
        registry = er.async_get(self.hass)
        if self._delete_on_add and registry.async_get(self.entity_id):
            registry.async_remove(self.entity_id)

    @callback
    def _listen_source(self) -> None:
        if self._source_unsub:
            self._source_unsub()
        self._source_unsub = async_track_state_change_event(
            self.hass, [self._source_entity_id], self._handle_source_change
        )

    @callback
    def _checkpoint(self) -> None:
        self._record.update(
            offline_since=self._offline_since.isoformat()
            if self._offline_since
            else None,
            last_valid_source_at=self._last_valid_source_at.isoformat()
            if self._last_valid_source_at
            else None,
            snapshot={"value": self._value, "attributes": dict(self._attributes)},
        )
        self._persist()

    @callback
    def _observe_source(
        self, state: State | None, *, observe: bool = True, startup: bool = False
    ) -> None:
        if self._removed:
            return
        status = _source_status(state)
        source_entry = er.async_get(self.hass).async_get(self._source_entity_id)
        if source_entry and source_entry.disabled_by:
            status = "disabled"
        elif (
            source_entry
            and getattr(source_entry, "hidden_by", None)
            and _is_icloud_tracker(self.hass, source_entry)
        ):
            status = "hidden"
        now = datetime.now(UTC)
        previous = self._source_status
        self._source_status = status
        if status != "available" or previous != status:
            self._source_generation += 1
        if self._expiry_unsub:
            self._expiry_unsub()
            self._expiry_unsub = None
        if status == "available":
            self._offline_since = None
            if observe:
                self._last_valid_source_at = now
        else:
            if self._offline_since is None:
                self._offline_since = now
            if startup and not self.hass.is_running and status not in ("disabled", "hidden"):
                self._source_status = "restoring"
            self._pending_state = None
            if self._update_task:
                self._update_task.cancel()
                self._update_task = None
            expires = self._offline_since + RETENTION
            if expires > now:
                self._expiry_unsub = async_track_point_in_utc_time(
                    self.hass, self._expire, expires
                )
        self._checkpoint()
        if self._ready:
            self.async_write_ha_state()
        if (
            status == "available"
            and state is not None
            and (observe or previous != status)
        ):
            self._schedule_update(state)

    @callback
    def _expire(self, now: datetime) -> None:
        self._expiry_unsub = None
        # Re-read the source: it may have returned in the same event-loop turn.
        self._observe_source(
            self.hass.states.get(self._source_entity_id), observe=False
        )

    @callback
    def _handle_source_change(self, event: Event) -> None:
        self._observe_source(event.data.get("new_state"))

    @callback
    def _cancel_updates(self) -> None:
        self._removed = True
        if self._expiry_unsub:
            self._expiry_unsub()
            self._expiry_unsub = None
        if self._source_unsub:
            self._source_unsub()
            self._source_unsub = None
        if self._update_task:
            self._update_task.cancel()

    @callback
    def _schedule_update(self, state: State) -> None:
        """Keep at most one request and the latest pending source state."""
        if (
            self._removed
            or _source_status(state) != "available"
            or not source_is_visible(self.hass, self._source_entity_id)
        ):
            return
        self._pending_state = state
        if self._update_task is None or self._update_task.done():
            if self._entry:
                self._update_task = self._entry.async_create_background_task(
                    self.hass,
                    self._drain_updates(),
                    f"Geocode {self._source_entity_id}",
                    eager_start=False,
                )
            else:
                self._update_task = self.hass.async_create_task(self._drain_updates())

    async def _drain_updates(self) -> None:
        while (
            self._pending_state is not None
            and not self._removed
            and self._update_task is asyncio.current_task()
        ):
            state = self._pending_state
            self._pending_state = None
            await self._async_process_state(state)

    async def _async_process_state(self, state: State) -> None:
        if self._removed or _source_status(state) != "available":
            return
        generation = self._source_generation
        lat = _as_float(state.attributes.get("latitude"))
        lon = _as_float(state.attributes.get("longitude"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return

        async with self._update_lock:
            if self._attributes:
                self._attributes["Location"] = [lat, lon]
                self._attributes["Zones"] = self._zone_names(state)
                self._attributes["Time Zone"] = self.hass.config.time_zone
                self._value = self._state_value()

            should_geocode = self._last_geocoded_coordinates is None
            if self._last_geocoded_coordinates is not None:
                should_geocode = (
                    _distance_meters(
                        self._last_geocoded_coordinates[0],
                        self._last_geocoded_coordinates[1],
                        lat,
                        lon,
                    )
                    >= GPS_JITTER_THRESHOLD_METERS
                )

            if should_geocode:
                try:
                    payload = await self._geocoder.async_reverse(lat, lon)
                except GeocoderError as err:
                    if self._removed or generation != self._source_generation:
                        return
                    self._geocoding_error = str(err)
                    _LOGGER.warning(
                        "Reverse geocoding failed for %s at %.7f, %.7f: %s",
                        self._source_entity_id,
                        lat,
                        lon,
                        err,
                    )
                else:
                    if (
                        self._removed
                        or generation != self._source_generation
                        or (self._ready and self._source_status != "available")
                    ):
                        return
                    self._geocoding_error = None
                    self._apply_result(state, lat, lon, payload)
                    self._last_geocoded_coordinates = (lat, lon)
                    if self._pending_state and _tracker_has_position(
                        self._pending_state
                    ):
                        latest = self._pending_state
                        self._attributes["Location"] = [
                            _as_float(latest.attributes["latitude"]),
                            _as_float(latest.attributes["longitude"]),
                        ]
                        self._attributes["Zones"] = self._zone_names(latest)
                        self._value = self._state_value()

            self._checkpoint()
            self.async_write_ha_state()

    def _state_value(self) -> str:
        zones = self._attributes.get("Zones")
        if isinstance(zones, list) and zones:
            return str(zones[0])[:255]
        return str(self._attributes.get("Name") or "N/A")[:255]

    def _apply_result(
        self,
        state: State,
        lat: float,
        lon: float,
        payload: dict[str, Any],
    ) -> None:
        address = payload.get("address", {})
        thoroughfare = (
            address.get("road")
            or address.get("pedestrian")
            or address.get("residential")
            or address.get("path")
            or address.get("footway")
            or address.get("place")
        )
        house = address.get("house_number")
        if thoroughfare:
            name = f"{thoroughfare} {house}" if house else str(thoroughfare)
        else:
            name = (
                str(payload.get("display_name") or "").split(",", 1)[0].strip() or "N/A"
            )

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

        self._attributes = {
            "Administrative Area": address.get("state") or "N/A",
            "Areas Of Interest": "N/A",
            "Country": address.get("country") or "N/A",
            "Inland Water": "N/A",
            "ISO Country Code": str(address.get("country_code") or "N/A").upper(),
            "Locality": locality,
            "Location": [lat, lon],
            "geocoded_coordinates": [lat, lon],
            "geocoding_provider_id": getattr(self._geocoder, "provider_id", None),
            "last_geocoded": datetime.now(UTC).isoformat(),
            "Name": name,
            "Ocean": "N/A",
            "Postal Code": address.get("postcode") or "N/A",
            "Sub Administrative Area": (
                address.get("county") or address.get("state_district") or "N/A"
            ),
            "Sub Locality": sub_locality,
            "Sub Thoroughfare": house or "N/A",
            "Thoroughfare": thoroughfare or "N/A",
            "Time Zone": self.hass.config.time_zone,
            "Zones": self._zone_names(state),
        }
        self._value = self._state_value()

    def _zone_names(self, state: State) -> list[str]:
        zones = state.attributes.get("in_zones")
        if not isinstance(zones, (list, tuple)):
            # Native device trackers report the active zone as their state.
            if state.state == "home":
                home = self.hass.states.get("zone.home")
                return (
                    [str(home.attributes.get("friendly_name") or "Home")]
                    if home
                    else ["Home"]
                )
            if state.state not in ("not_home", "unknown", "unavailable", ""):
                return [state.state]
            return []
        names: list[str] = []
        for zone_id in zones:
            zone_state = self.hass.states.get(str(zone_id))
            if zone_state is not None and zone_state.attributes.get("friendly_name"):
                names.append(str(zone_state.attributes["friendly_name"]))
            else:
                raw = str(zone_id)
                if raw.startswith("zone."):
                    raw = raw[5:]
                names.append(raw.replace("_", " ").title())
        return names
