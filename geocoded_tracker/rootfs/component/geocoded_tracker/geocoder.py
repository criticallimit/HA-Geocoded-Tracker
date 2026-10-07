"""Rate-limited Nominatim reverse geocoder."""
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
    """Small shared Nominatim client."""

    def __init__(self, session: ClientSession, language: str) -> None:
        self._session = session
        self._language = language
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def async_reverse(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Reverse-geocode one coordinate pair."""
        async with self._lock:
            wait = REQUEST_INTERVAL_SECONDS - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)

            try:
                async with self._session.get(
                    NOMINATIM_URL,
                    params={
                        "format": "jsonv2",
                        "lat": f"{latitude:.7f}",
                        "lon": f"{longitude:.7f}",
                        "zoom": "18",
                        "addressdetails": "1",
                        "layer": "address",
                    },
                    headers={
                        "User-Agent": USER_AGENT,
                        "Accept-Language": self._language,
                    },
                    timeout=ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
                ) as response:
                    self._last_request = time.monotonic()
                    if response.status != 200:
                        raise GeocoderError(
                            f"Nominatim returned HTTP {response.status}"
                        )
                    payload = await response.json(content_type=None)
            except (ClientError, asyncio.TimeoutError, ValueError) as err:
                self._last_request = time.monotonic()
                raise GeocoderError(str(err)) from err

            if not isinstance(payload, dict) or not isinstance(
                payload.get("address"), dict
            ):
                raise GeocoderError("Nominatim response contains no address")
            return payload
