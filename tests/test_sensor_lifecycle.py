"""Address recovery and asynchronous entity lifecycle regressions."""

import asyncio
import types
import unittest
from unittest.mock import AsyncMock

import test_tracker_selection as support


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    setUp = support.SensorTests.setUp

    def make_sensor(self, reverse=None):
        self.hass.config = types.SimpleNamespace(time_zone="Europe/Berlin")
        self.source_id = "device_tracker.mo"
        self.hass.states.items[self.source_id] = support.state(
            self.source_id, {"latitude": 51, "longitude": 6}
        )
        entity = self.sensor.GeocodedTrackerSensor(
            self.hass,
            self.source_id,
            types.SimpleNamespace(
                async_reverse=reverse
                or AsyncMock(return_value={"address": {"road": "A"}})
            ),
        )
        entity.hass = self.hass
        entity.entity_id = "sensor.mo_address"
        self.addCleanup(entity._cancel_updates)
        return entity

    async def drain(self):
        while self.tasks:
            await self.tasks.pop(0)

    async def test_failed_request_retries_without_a_new_tracker_event(self):
        reverse = AsyncMock(
            side_effect=[
                self.sensor.GeocoderError("offline"),
                {"address": {"road": "B"}},
            ]
        )
        entity = self.make_sensor(reverse)
        await entity.async_added_to_hass()
        await self.drain()
        self.assertFalse(entity.available)
        self.assertEqual(entity.extra_state_attributes["geocoding_error"], "offline")
        self.assertIsNotNone(entity._retry_handle)
        # Deliver the scheduled timer callback without a one-minute test sleep.
        entity._retry_handle.cancel()
        entity._retry_after = 0
        entity._retry_geocoding()
        await self.drain()
        self.assertEqual(reverse.await_count, 2)
        self.assertEqual(entity.native_value, "B")
        self.assertIsNone(entity._retry_handle)
        self.assertIsNone(entity.extra_state_attributes["geocoding_error"])

    async def test_failed_move_preserves_successful_coordinates_and_timestamp(self):
        reverse = AsyncMock(
            side_effect=[
                {"address": {"road": "A"}},
                self.sensor.GeocoderError("offline"),
            ]
        )
        entity = self.make_sensor(reverse)
        await entity._async_process_state(self.hass.states.get(self.source_id))
        timestamp = entity.extra_state_attributes["last_geocoded"]
        moved = support.state(self.source_id, {"latitude": 52, "longitude": 7})
        await entity._async_process_state(moved)
        self.assertEqual(entity.native_value, "A")
        self.assertEqual(entity.extra_state_attributes["Location"], [52, 7])
        self.assertEqual(entity.extra_state_attributes["geocoded_coordinates"], [51, 6])
        self.assertEqual(entity.extra_state_attributes["last_geocoded"], timestamp)
        self.assertTrue(entity.available)

    async def test_restore_after_failed_move_requests_current_address(self):
        reverse = AsyncMock(return_value={"address": {"road": "B"}})
        entity = self.make_sensor(reverse)
        self.hass.states.items[self.source_id] = support.state(
            self.source_id, {"latitude": 52, "longitude": 7}
        )
        entity.async_get_last_state = AsyncMock(
            return_value=support.state(
                entity.entity_id,
                {"Name": "A", "Location": [52, 7], "geocoded_coordinates": [51, 6]},
                "A",
            )
        )
        await entity.async_added_to_hass()
        await self.drain()
        reverse.assert_awaited_once_with(52, 7)
        self.assertEqual(entity.native_value, "B")

    async def test_legacy_restore_location_is_not_assumed_to_be_successful(self):
        reverse = AsyncMock(return_value={"address": {"road": "B"}})
        entity = self.make_sensor(reverse)
        entity.async_get_last_state = AsyncMock(
            return_value=support.state(
                entity.entity_id, {"Name": "A", "Location": [51, 6]}, "A"
            )
        )
        await entity.async_added_to_hass()
        await self.drain()
        reverse.assert_awaited_once_with(51, 6)

    async def test_burst_updates_coalesce_to_latest_location(self):
        started, finish = asyncio.Event(), asyncio.Event()
        calls = []

        async def reverse(lat, lon):
            calls.append((lat, lon))
            started.set()
            await finish.wait()
            return {"address": {"road": str(lat)}}

        entity = self.make_sensor(reverse)
        entity._schedule_update(self.hass.states.get(self.source_id))
        await started.wait()
        for lat in (52, 53, 54):
            entity._schedule_update(
                support.state(self.source_id, {"latitude": lat, "longitude": 6})
            )
        finish.set()
        await self.drain()
        self.assertEqual(calls, [(51, 6), (54, 6)])
        self.assertEqual(entity.extra_state_attributes["Location"], [54, 6])

    async def test_removal_cancels_pending_request_and_future_updates(self):
        started = asyncio.Event()

        async def reverse(*args):
            started.set()
            await asyncio.Event().wait()

        entity = self.make_sensor(reverse)
        await entity.async_added_to_hass()
        await started.wait()
        for remove in entity.remove_callbacks:
            remove()
        with self.assertRaises(asyncio.CancelledError):
            await entity._update_task
        entity._schedule_update(self.hass.states.get(self.source_id))
        self.assertTrue(entity._removed)
        self.assertTrue(entity._update_task.cancelled())

    async def test_invalid_coordinates_make_no_request(self):
        reverse = AsyncMock()
        entity = self.make_sensor(reverse)
        for lat, lon in ((float("nan"), 6), (51, float("inf")), (91, 6), (51, -181)):
            source = support.state(self.source_id, {"latitude": lat, "longitude": lon})
            self.assertFalse(self.sensor._tracker_has_position(source))
            await entity._async_process_state(source)
        reverse.assert_not_awaited()

    async def test_native_tracker_zone_state_and_state_length(self):
        entity = self.make_sensor()
        school = support.state(
            self.source_id, {"latitude": 51, "longitude": 6}, "In der Schule"
        )
        await entity._async_process_state(school)
        self.assertEqual(entity.native_value, "In der Schule")
        self.assertEqual(entity.extra_state_attributes["Zones"], ["In der Schule"])
        entity._attributes = {"Name": "A" * 300}
        self.assertEqual(len(entity._state_value()), 255)

    async def test_manager_stop_prevents_recreation(self):
        self.hass.registry.entities["device_tracker.mo"] = support.entry(
            "device_tracker.mo"
        )
        self.hass.states.items["device_tracker.mo"] = support.state(
            "device_tracker.mo", {"latitude": 51, "longitude": 6}
        )
        added = []
        manager = self.sensor.TrackerEntityManager(self.hass, added.extend, None)
        manager._schedule_reconcile()
        manager.async_stop()
        await asyncio.sleep(0)
        await manager.async_reconcile()
        self.assertEqual(added, [])
        self.assertIsNone(self.hass.states.get("geocoded_tracker.companion"))

    async def test_production_worker_uses_entry_owned_background_task(self):
        calls = []

        def background(hass, coroutine, name, eager_start):
            calls.append((hass, name, eager_start))
            return self.hass.async_create_task(coroutine)

        entity = self.make_sensor()
        entity._entry = types.SimpleNamespace(async_create_background_task=background)
        entity._schedule_update(self.hass.states.get(self.source_id))
        await self.drain()
        self.assertEqual(calls, [(self.hass, "Geocode device_tracker.mo", False)])

    async def test_restored_address_from_previous_provider_is_refreshed(self):
        reverse = AsyncMock(return_value={"address": {"road": "New provider"}})
        entity = self.make_sensor(reverse)
        entity._geocoder.provider_id = "new-provider"
        entity.async_get_last_state = AsyncMock(
            return_value=support.state(
                entity.entity_id,
                {
                    "Name": "Old",
                    "Location": [51, 6],
                    "geocoded_coordinates": [51, 6],
                    "geocoding_provider_id": "old-provider",
                },
                "Old",
            )
        )
        await entity.async_added_to_hass()
        await self.drain()
        reverse.assert_awaited_once_with(51, 6)
        self.assertEqual(
            entity.extra_state_attributes["geocoding_provider_id"], "new-provider"
        )
