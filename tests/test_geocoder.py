"""HTTP failures, cancellation and cache tests without external location requests."""

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientConnectionError

COMPONENT = (
    Path(__file__).resolve().parents[1]
    / "geocoded_tracker/rootfs/component/geocoded_tracker"
)
package = types.ModuleType("geocoder_component")
package.__path__ = [str(COMPONENT)]
sys.modules[package.__name__] = package
spec = importlib.util.spec_from_file_location(
    "geocoder_component.geocoder", COMPONENT / "geocoder.py"
)
geocoder = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = geocoder
spec.loader.exec_module(geocoder)


class Response:
    status = 200
    payload = {"address": {"road": "Teststraße"}}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self, **kwargs):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Session:
    def __init__(self, response=None):
        self.calls = []
        self.response = response or Response()

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class GeocoderTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_session_and_repeated_coordinates_are_cached(self):
        session = Session()
        client = geocoder.NominatimGeocoder(session, "de")
        first, second = await asyncio.gather(
            client.async_reverse(51, 6), client.async_reverse(51, 6)
        )
        self.assertEqual(first, second)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0][1]["headers"]["Accept-Language"], "de")
        self.assertNotIn("Authorization", session.calls[0][1]["headers"])

    async def test_http_json_network_and_timeout_errors_are_handled(self):
        response = Response()
        response.status = 429
        for failing in (response, ClientConnectionError("reset"), TimeoutError()):
            with (
                self.subTest(failing=failing),
                self.assertRaises(geocoder.GeocoderError),
            ):
                await geocoder.NominatimGeocoder(Session(failing)).async_reverse(51, 6)
        for payload in (
            [],
            {"error": "missing"},
            {"address": []},
            ValueError("bad JSON"),
        ):
            response = Response()
            response.payload = payload
            with (
                self.subTest(payload=payload),
                self.assertRaises(geocoder.GeocoderError),
            ):
                await geocoder.NominatimGeocoder(Session(response)).async_reverse(51, 6)

    async def test_invalid_coordinates_never_make_http_requests(self):
        session = Session()
        for lat, lon in ((float("nan"), 6), (51, float("inf")), (91, 6), (51, -181)):
            with self.assertRaises(geocoder.GeocoderError):
                await geocoder.NominatimGeocoder(session).async_reverse(lat, lon)
        self.assertEqual(session.calls, [])

    async def test_cache_is_bounded_and_requests_remain_serial(self):
        session = Session()
        client = geocoder.NominatimGeocoder(session)
        client.configure("https://example.test/reverse")
        with patch.object(geocoder, "REQUEST_INTERVAL_SECONDS", 0):
            for index in range(257):
                await client.async_reverse(51, index / 100)
        self.assertEqual(len(client._cache), 256)
        self.assertNotIn((51, 0), client._cache)

    async def test_switching_provider_clears_cached_addresses(self):
        session = Session()
        client = geocoder.NominatimGeocoder(session)
        await client.async_reverse(51, 6)
        self.assertTrue(client.configure("https://example.test/reverse"))
        client._last_request = 0
        await client.async_reverse(51, 6)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[-1][0], "https://example.test/reverse")
        with self.assertRaises(geocoder.GeocoderError):
            client.configure("file:///etc/passwd")

    async def test_cancellation_is_not_converted_to_a_network_error(self):
        session = Session(asyncio.CancelledError())

        # CancelledError is a BaseException, so inject at the awaited boundary.
        async def canceled(*args):
            raise asyncio.CancelledError

        client = geocoder.NominatimGeocoder(session)
        client._async_request = canceled
        with self.assertRaises(asyncio.CancelledError):
            await client.async_reverse(51, 6)
