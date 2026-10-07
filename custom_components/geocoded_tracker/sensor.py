"""Sensor platform for HA Geocoded Tracker."""

from __future__ import annotations

import asyncio
import logging
from math import asin, cos, radians, sin, sqrt
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.restore_state import RestoreEntity

from .const import CONF_MIN_DISTANCE, CONF_TRACKERS, DEFAULT_MIN_DISTANCE, DOMAIN
from .geocoder import GeocoderError, NominatimGeocoder

_LOGGER = logging.getLogger(__name__)

EARTH_RADIUS_METERS = 6_371_000.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up geocoded tracker sensors."""
    trackers = list(
        entry.options.get(CONF_TRACKERS, entry.data.get(CONF_TRACKERS, []))
    )
    min_distance = float(
        entry.options.get(
            CONF_MIN_DISTANCE,
            entry.data.get(CONF_MIN_DISTANCE, DEFAULT_MIN_DISTANCE),
        )
    )
    geocoder: NominatimGeocoder = hass.data[DOMAIN][entry.entry_id]["geocoder"]

    async_add_entities(
        [
            GeocodedTrackerSensor(
                hass=hass,
                source_entity_id=entity_id,
                geocoder=geocoder,
                min_distance=min_distance,
            )
            for entity_id in trackers
        ]
    )


def _distance_meters(
    latitude_1: float,
    longitude_1: float,
    latitude_2: float,
    longitude_2: float,
) -> float:
    """Calculate the great-circle distance between two coordinates."""
    lat1 = radians(latitude_1)
    lat2 = radians(latitude_2)
    delta_lat = radians(latitude_2 - latitude_1)
    delta_lon = radians(longitude_2 - longitude_1)

    a = (
        sin(delta_lat / 2) ** 2
        + cos(lat1) * cos(lat2) * sin(delta_lon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_METERS * asin(sqrt(a))


def _as_float(value: Any) -> float | None:
    """Convert a value to float or return None."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class GeocodedTrackerSensor(SensorEntity, RestoreEntity):
    """Geocoded location sensor backed by an existing device tracker."""

    _attr_icon = "mdi:map"
    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(
        self,
        hass: HomeAssistant,
        source_entity_id: str,
        geocoder: NominatimGeocoder,
        min_distance: float,
    ) -> None:
        """Initialize the sensor."""
        self._hass = hass
        self._source_entity_id = source_entity_id
        self._geocoder = geocoder
        self._min_distance = min_distance
        self._update_lock = asyncio.Lock()

        source = hass.states.get(source_entity_id)
        source_name = (
            source.attributes.get("friendly_name")
            if source is not None
            else source_entity_id.split(".", 1)[-1].replace("_", " ").title()
        )

        self._attr_name = f"{source_name} Geocoded Location"
        self._attr_unique_id = (
            f"{source_entity_id.replace('.', '_')}_geocoded_location"
        )

        self._last_geocoded_coordinates: tuple[float, float] | None = None
        self._last_valid_attributes: dict[str, Any] = {}
        self._last_value: str | None = None

    @property
    def native_value(self) -> str | None:
        """Return the geocoded location name."""
        return self._last_value

    @property
    def available(self) -> bool:
        """Keep the sensor available while a valid cached result exists."""
        return bool(self._last_valid_attributes)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return Companion-style geocoded location attributes."""
        return self._last_valid_attributes

    async def async_added_to_hass(self) -> None:
        """Restore state and subscribe to tracker changes."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state not in (
            "unknown",
            "unavailable",
            "",
        ):
            self._last_value = last_state.state
            self._last_valid_attributes = dict(last_state.attributes)

            restored_location = last_state.attributes.get("Location")
            if (
                isinstance(restored_location, (list, tuple))
                and len(restored_location) >= 2
            ):
                latitude = _as_float(restored_location[0])
                longitude = _as_float(restored_location[1])
                if latitude is not None and longitude is not None:
                    self._last_geocoded_coordinates = (latitude, longitude)

        self.async_on_remove(
            async_track_state_change_event(
                self.hass,
                [self._source_entity_id],
                self._handle_source_change,
            )
        )

        current_state = self.hass.states.get(self._source_entity_id)
        if current_state is not None:
            self.hass.async_create_task(self._async_process_state(current_state))

    @callback
    def _handle_source_change(self, event: Event) -> None:
        """Handle a source tracker state change."""
        new_state = event.data.get("new_state")
        if new_state is not None:
            self.hass.async_create_task(self._async_process_state(new_state))

    async def _async_process_state(self, state: State) -> None:
        """Update dynamic attributes and reverse-geocode when needed."""
        latitude = _as_float(state.attributes.get("latitude"))
        longitude = _as_float(state.attributes.get("longitude"))
        if latitude is None or longitude is None:
            return

        async with self._update_lock:
            self._update_dynamic_attributes(state, latitude, longitude)

            should_geocode = self._last_geocoded_coordinates is None
            if self._last_geocoded_coordinates is not None:
                distance = _distance_meters(
                    self._last_geocoded_coordinates[0],
                    self._last_geocoded_coordinates[1],
                    latitude,
                    longitude,
                )
                should_geocode = distance >= self._min_distance

            if should_geocode:
                try:
                    payload = await self._geocoder.async_reverse(latitude, longitude)
                except GeocoderError as err:
                    _LOGGER.warning(
                        "Reverse geocoding failed for %s: %s",
                        self._source_entity_id,
                        err,
                    )
                else:
                    self._apply_geocoded_result(
                        state,
                        latitude,
                        longitude,
                        payload,
                    )
                    self._last_geocoded_coordinates = (latitude, longitude)

            self.async_write_ha_state()

    def _update_dynamic_attributes(
        self,
        state: State,
        latitude: float,
        longitude: float,
    ) -> None:
        """Update attributes that can change without another geocoding request."""
        if not self._last_valid_attributes:
            return

        self._last_valid_attributes["Location"] = [latitude, longitude]
        self._last_valid_attributes["Zones"] = self._zone_names(state)
        self._last_valid_attributes["Time Zone"] = self.hass.config.time_zone

    def _apply_geocoded_result(
        self,
        state: State,
        latitude: float,
        longitude: float,
        payload: dict[str, Any],
    ) -> None:
        """Map a Nominatim response to Companion-style attributes."""
        address = payload.get("address", {})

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
            name = (
                f"{thoroughfare} {house_number}"
                if house_number
                else str(thoroughfare)
            )
        else:
            display_name = str(payload.get("display_name") or "")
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
        sub_admin = (
            address.get("county")
            or address.get("state_district")
            or "N/A"
        )

        self._last_value = name
        self._last_valid_attributes = {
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
            "Time Zone": self.hass.config.time_zone,
            "Zones": self._zone_names(state),
        }

    def _zone_names(self, state: State) -> list[str]:
        """Resolve tracker in_zones entity IDs to friendly names."""
        zones = state.attributes.get("in_zones")
        if not isinstance(zones, (list, tuple)):
            return []

        names: list[str] = []
        for zone_entity_id in zones:
            zone_state = self.hass.states.get(str(zone_entity_id))
            if zone_state is not None:
                name = zone_state.attributes.get("friendly_name")
                if name:
                    names.append(str(name))
                    continue

            raw_name = str(zone_entity_id)
            if raw_name.startswith("zone."):
                raw_name = raw_name[5:]
            names.append(raw_name.replace("_", " ").title())

        return names
