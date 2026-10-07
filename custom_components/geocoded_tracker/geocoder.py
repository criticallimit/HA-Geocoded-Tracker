"""Reverse geocoding client for HA Geocoded Tracker."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .const import (
    NOMINATIM_URL,
    REQUEST_INTERVAL_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    USER_AGENT,
)


class GeocoderError(Exception):
    """Raised when reverse geocoding fails."""


class NominatimGeocoder:
    """Small, rate-limited Nominatim client using Home Assistant's web session."""

    def __init__(self, session: ClientSession, language: str = "en") -> None:
        """Initialize the geocoder."""
        self._session = session
        self._language = language
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def async_reverse(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Reverse-geocode a coordinate pair."""
        async with self._lock:
            elapsed = time.monotonic() - self._last_request
            wait_time = REQUEST_INTERVAL_SECONDS - elapsed
            if wait_time > 0:
                await asyncio.sleep(wait_time)

            params = {
                "format": "jsonv2",
                "lat": f"{latitude:.7f}",
                "lon": f"{longitude:.7f}",
                "zoom": "18",
                "addressdetails": "1",
                "layer": "address",
            }
            headers = {
                "User-Agent": USER_AGENT,
                "Accept-Language": self._language,
            }

            try:
                async with self._session.get(
                    NOMINATIM_URL,
                    params=params,
                    headers=headers,
                    timeout=ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
                ) as response:
                    self._last_request = time.monotonic()
                    if response.status != 200:
                        body = (await response.text())[:250]
                        raise GeocoderError(
                            f"Nominatim returned HTTP {response.status}: {body}"
                        )

                    payload = await response.json(content_type=None)
            except (ClientError, asyncio.TimeoutError) as err:
                self._last_request = time.monotonic()
                raise GeocoderError(f"Nominatim request failed: {err}") from err
            except ValueError as err:
                raise GeocoderError("Nominatim returned invalid JSON") from err

            if not isinstance(payload, dict):
                raise GeocoderError("Nominatim returned an unexpected response")

            if payload.get("error"):
                raise GeocoderError(str(payload["error"]))

            address = payload.get("address")
            if not isinstance(address, dict):
                raise GeocoderError("Nominatim response contains no address")

            return payload
