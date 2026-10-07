"""Rate-limited Nominatim reverse geocoder."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from hashlib import sha256
from math import isfinite
from typing import Any
from urllib.parse import urlparse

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

    def __init__(self, session: ClientSession, language: str = "de") -> None:
        self._session = session
        self._cache = OrderedDict()
        self._language = language
        self._lock = asyncio.Lock()
        self._last_request = 0.0
        self._url = NOMINATIM_URL

    @property
    def provider_id(self) -> str:
        """Identify restored provider data without exposing URL query credentials."""
        return sha256(self._url.encode()).hexdigest()[:16]

    def configure(self, url: str) -> bool:
        """Switch Nominatim-compatible providers without a component update."""
        parsed = urlparse(url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise GeocoderError(
                "Geocoding URL must be HTTP(S) without embedded credentials"
            )
        if url == self._url:
            return False
        self._url = url
        self._cache.clear()
        return True

    async def _async_request(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Use the shared session; never close Home Assistant's session."""
        try:
            async with self._session.get(
                self._url,
                params={
                    "format": "jsonv2",
                    "lat": f"{latitude:.7f}",
                    "lon": f"{longitude:.7f}",
                    "zoom": "18",
                    "addressdetails": "1",
                    "layer": "address",
                },
                headers={"User-Agent": USER_AGENT, "Accept-Language": self._language},
                timeout=ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
            ) as response:
                if response.status != 200:
                    raise GeocoderError(f"Nominatim returned HTTP {response.status}")
                payload = await response.json(content_type=None)
        except TimeoutError as err:
            raise GeocoderError("Nominatim request timed out") from err
        except (ClientError, ValueError) as err:
            raise GeocoderError(f"Nominatim request failed: {err}") from err
        if not isinstance(payload, dict) or not isinstance(
            payload.get("address"), dict
        ):
            raise GeocoderError("Nominatim returned no valid address")
        if payload.get("error"):
            raise GeocoderError(f"Nominatim error: {payload['error']}")
        return payload

    async def async_reverse(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Reverse-geocode one coordinate pair."""
        if not (
            isfinite(latitude)
            and isfinite(longitude)
            and -90 <= latitude <= 90
            and -180 <= longitude <= 180
        ):
            raise GeocoderError("Invalid GPS coordinates")
        key = (round(latitude, 7), round(longitude, 7))
        async with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            # Long-running automatic use of the public service: <=4/minute.
            interval = (
                15.1
                if urlparse(self._url).hostname == "nominatim.openstreetmap.org"
                else REQUEST_INTERVAL_SECONDS
            )
            wait = interval - (time.monotonic() - self._last_request)
            if wait > 0:
                await asyncio.sleep(wait)

            try:
                request_url = self._url
                payload = await self._async_request(latitude, longitude)
                if request_url != self._url:
                    raise GeocoderError("Geocoding provider changed during the request")
                self._cache[key] = payload
                if len(self._cache) > 256:
                    self._cache.popitem(last=False)
                return payload
            finally:
                self._last_request = time.monotonic()
