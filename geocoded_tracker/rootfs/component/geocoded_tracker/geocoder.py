"""Rate-limited Nominatim reverse geocoder."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .const import (
    NOMINATIM_URL,
    REQUEST_INTERVAL_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    USER_AGENT,
)


class GeocoderError(Exception):
    """Raised when reverse geocoding fails."""


class NominatimGeocoder:
    """Small shared Nominatim client."""

    def __init__(self, _session: Any = None, language: str = "de") -> None:
        self._language = language
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    def _reverse_sync(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Perform the Nominatim request outside Home Assistant's event loop."""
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
        request = urllib.request.Request(
            f"{NOMINATIM_URL}?{query}",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Accept-Language": self._language,
            },
            method="GET",
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=REQUEST_TIMEOUT_SECONDS,
            ) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            body = err.read().decode("utf-8", errors="replace")[:300]
            raise GeocoderError(
                f"Nominatim returned HTTP {err.code}: {body}"
            ) from err
        except urllib.error.URLError as err:
            raise GeocoderError(f"Nominatim request failed: {err}") from err
        except TimeoutError as err:
            raise GeocoderError("Nominatim request timed out") from err

        try:
            payload = json.loads(raw)
        except ValueError as err:
            raise GeocoderError("Nominatim returned invalid JSON") from err

        if not isinstance(payload, dict):
            raise GeocoderError("Nominatim returned an unexpected response")
        if payload.get("error"):
            raise GeocoderError(f"Nominatim error: {payload['error']}")
        if not isinstance(payload.get("address"), dict):
            raise GeocoderError("Nominatim response contains no address")
        return payload

    async def async_reverse(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Reverse-geocode one coordinate pair."""
        async with self._lock:
            wait = REQUEST_INTERVAL_SECONDS - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)

            try:
                return await asyncio.to_thread(
                    self._reverse_sync,
                    latitude,
                    longitude,
                )
            finally:
                self._last_request = time.monotonic()
