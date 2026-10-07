"""Sensor platform for HA Geocoded Tracker."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from math import asin, cos, isfinite, radians, sin, sqrt
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    TrackStates,
    async_track_state_change_event,
    async_track_state_change_filtered,
)
from homeassistant.helpers.restore_state import RestoreEntity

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


def _icloud_trackers(hass: HomeAssistant) -> set[str]:
    """Identify iCloud trackers by their owning integration, not attributes."""
    registry = er.async_get(hass)
    result: set[str] = set()
    for entry in registry.entities.values():
        if not entry.entity_id.startswith("device_tracker.") or entry.disabled_by:
            continue
        config_entry = (
            hass.config_entries.async_get_entry(entry.config_entry_id)
            if entry.config_entry_id
            else None
        )
        if entry.platform == "icloud" or (
            config_entry is not None and config_entry.domain == "icloud"
        ):
            result.add(entry.entity_id)
    return result


def _selected_trackers(hass: HomeAssistant) -> set[str]:
    selected = _icloud_trackers(hass)
    control = hass.states.get(CONTROL_ENTITY_ID)
    if control is not None:
        extras = control.attributes.get("extra_trackers", [])
        if isinstance(extras, (list, tuple)):
            selected.update(str(item) for item in extras)

    return selected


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
    await manager.async_reconcile()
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
                    entity._retry_after = 0.0
                    current = self.hass.states.get(entity._source_entity_id)
                    if current:
                        entity._schedule_update(current)
            selected = _selected_trackers(self.hass)

            registry = er.async_get(self.hass)
            for source_id in list(self._entities):
                source_state = self.hass.states.get(source_id)
                if source_id in selected and source_state is not None:
                    continue

                entity = self._entities.pop(source_id)
                generated_entity_id = entity.entity_id
                await entity.async_remove()

                # When the iCloud source really disappears, remove the generated
                # registry entry as well so no stale unavailable entity remains.
                if (
                    source_id not in selected
                    and generated_entity_id
                    and registry.async_get(generated_entity_id) is not None
                ):
                    registry.async_remove(generated_entity_id)

            new_entities: list[GeocodedTrackerSensor] = []
            for source_id in sorted(selected):
                if source_id in self._entities:
                    continue
                state = self.hass.states.get(source_id)
                if state is None or not _tracker_has_position(state):
                    continue
                entity = GeocodedTrackerSensor(
                    self.hass,
                    source_id,
                    self._geocoder,
                    on_added=self.async_publish_sources,
                    entry=self._entry,
                )
                self._entities[source_id] = entity
                new_entities.append(entity)

            if new_entities:
                self._async_add_entities(new_entities)

            self.async_publish_sources()

    @callback
    def async_publish_sources(self) -> None:
        """Publish real source membership and registered sensor IDs to the App."""
        if self._stopped:
            return
        registry = er.async_get(self.hass)
        sensors = {}
        for source_id in _selected_trackers(self.hass):
            entity_id = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{source_id}_geocoded_location"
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


class GeocodedTrackerSensor(SensorEntity, RestoreEntity):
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
    ) -> None:
        self._source_entity_id = source_entity_id
        self._entry = entry
        self._geocoder = geocoder
        self._on_added = on_added
        self._update_lock = asyncio.Lock()
        self._update_task: asyncio.Task | None = None
        self._pending_state: State | None = None
        self._retry_handle: asyncio.TimerHandle | None = None
        self._retry_after = 0.0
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
        self._attr_unique_id = f"{source_entity_id}_geocoded_location"
        self._last_geocoded_coordinates: tuple[float, float] | None = None
        self._attributes: dict[str, Any] = {}
        self._value: str | None = None

    @property
    def native_value(self) -> str | None:
        return self._value

    @property
    def available(self) -> bool:
        return self._value is not None and bool(self._attributes)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            **self._attributes,
            "source_entity_id": self._source_entity_id,
            "geocoding_error": self._geocoding_error,
        }

    async def async_added_to_hass(self) -> None:
        """Attach to source device, restore state and listen for changes."""
        await super().async_added_to_hass()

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
        if last and last.state not in ("unknown", "unavailable", ""):
            self._value = last.state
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
                key: value for key, value in last.attributes.items() if key in allowed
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

        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._source_entity_id],
                self._handle_source_change,
            )
        )

        self.async_on_remove(self._cancel_updates)
        current = self.hass.states.get(self._source_entity_id)
        if self._on_added:
            self._on_added()
        if current is not None:
            self._schedule_update(current)

    @callback
    def _handle_source_change(self, event: Event) -> None:
        new_state = event.data.get("new_state")
        if new_state is not None:
            self._schedule_update(new_state)

    @callback
    def _cancel_updates(self) -> None:
        self._removed = True
        if self._retry_handle:
            self._retry_handle.cancel()
            self._retry_handle = None
        if self._update_task:
            self._update_task.cancel()

    @callback
    def _schedule_update(self, state: State) -> None:
        """Keep at most one request and the latest pending source state."""
        if self._removed:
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
        while self._pending_state is not None and not self._removed:
            state = self._pending_state
            self._pending_state = None
            await self._async_process_state(state)

    @callback
    def _retry_geocoding(self) -> None:
        self._retry_handle = None
        current = self.hass.states.get(self._source_entity_id)
        if current is not None:
            self._schedule_update(current)

    async def _async_process_state(self, state: State) -> None:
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

            if should_geocode and time.monotonic() >= self._retry_after:
                try:
                    payload = await self._geocoder.async_reverse(lat, lon)
                except GeocoderError as err:
                    self._geocoding_error = str(err)
                    self._retry_after = time.monotonic() + 60
                    if self._retry_handle is None:
                        self._retry_handle = asyncio.get_running_loop().call_later(
                            60, self._retry_geocoding
                        )
                    _LOGGER.warning(
                        "Reverse geocoding failed for %s at %.7f, %.7f: %s",
                        self._source_entity_id,
                        lat,
                        lon,
                        err,
                    )
                else:
                    self._geocoding_error = None
                    self._retry_after = 0.0
                    if self._retry_handle:
                        self._retry_handle.cancel()
                        self._retry_handle = None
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
