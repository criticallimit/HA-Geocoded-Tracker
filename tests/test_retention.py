"""Last-known location retention, identity and UI regressions with a frozen clock."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import types
import unittest
from unittest.mock import AsyncMock, patch

import test_tracker_selection as support


class Clock(datetime):
    current = datetime(2026, 10, 8, 10, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.current if tz else cls.current.replace(tzinfo=None)


class RetentionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        support.SensorTests.setUp(self)
        Clock.current = datetime(2026, 10, 8, 10, tzinfo=UTC)
        clock_patch = patch.object(self.sensor, "datetime", Clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        self.hass.config = types.SimpleNamespace(time_zone="Europe/Berlin")
        self.source_id = "device_tracker.mo"
        self.hass.registry.entities[self.source_id] = support.entry(self.source_id)
        self.online = support.state(
            self.source_id, {"latitude": 51, "longitude": 6}, "Schule"
        )
        self.hass.states.items[self.source_id] = self.online
        self.reverse = AsyncMock(return_value={"address": {"road": "A"}})
        self.geocoder = types.SimpleNamespace(
            async_reverse=self.reverse, provider_id="test"
        )

    async def drain(self):
        while self.tasks:
            await asyncio.gather(self.tasks.pop(0), return_exceptions=False)

    async def make_sensor(self, record=None):
        entity = self.sensor.GeocodedTrackerSensor(
            self.hass, self.source_id, self.geocoder, record=record
        )
        entity.hass = self.hass
        entity.entity_id = "sensor.mos_adresse"
        self.addCleanup(entity._cancel_updates)
        await entity.async_added_to_hass()
        await self.drain()
        return entity

    def change(self, entity, state):
        if state is None:
            self.hass.states.items.pop(self.source_id, None)
        else:
            self.hass.states.items[self.source_id] = state
        entity._handle_source_change(types.SimpleNamespace(data={"new_state": state}))

    async def test_all_outages_freeze_location_zone_address_and_timestamp(self):
        entity = await self.make_sensor()
        before = dict(entity._attributes)
        last_valid = entity.extra_state_attributes["last_valid_source_at"]
        bad_states = [
            None,
            support.state(self.source_id, {}, "unavailable"),
            support.state(self.source_id, {}, "unknown"),
            support.state(
                self.source_id, {"latitude": 90, "longitude": 60}, "unavailable"
            ),
            support.state(
                self.source_id,
                {"latitude": 90, "longitude": 60, "device_status": "offline"},
            ),
            support.state(self.source_id, {}),
        ]
        for state in bad_states:
            Clock.current += timedelta(minutes=1)
            self.change(entity, state)
            await self.drain()
            self.assertTrue(entity.available)
            self.assertEqual(entity._attributes, before)
            self.assertEqual(entity.native_value, "Schule")
            self.assertTrue(entity.extra_state_attributes["location_stale"])
            self.assertEqual(
                entity.extra_state_attributes["last_valid_source_at"], last_valid
            )
        self.reverse.assert_awaited_once()
        self.assertEqual(
            entity._offline_since, datetime(2026, 10, 8, 10, 1, tzinfo=UTC)
        )

    async def test_expiry_without_source_events_preserves_entity(self):
        entity = await self.make_sensor()
        self.change(entity, None)
        timer = self.timers[-1]
        Clock.current = timer.when - timedelta(microseconds=1)
        self.assertTrue(entity.available)
        Clock.current = timer.when
        timer.action(Clock.current)
        self.assertFalse(entity.available)
        self.assertEqual(self.hass.states.get(entity.entity_id).state, "unavailable")
        self.assertEqual(entity.native_value, "Schule")
        self.assertTrue(entity.extra_state_attributes["retention_expired"])

    async def test_return_before_timeout_cancels_timer_without_geocoding_same_position(
        self,
    ):
        entity = await self.make_sensor()
        self.change(entity, None)
        timer = self.timers[-1]
        Clock.current += timedelta(hours=11)
        self.change(entity, self.online)
        await self.drain()
        self.assertTrue(timer.cancelled)
        self.assertIsNone(entity._offline_since)
        self.assertFalse(entity.extra_state_attributes["location_stale"])
        self.reverse.assert_awaited_once()

    async def test_return_at_deadline_wins_over_timer(self):
        entity = await self.make_sensor()
        self.change(entity, None)
        timer = self.timers[-1]
        Clock.current = timer.when
        self.hass.states.items[self.source_id] = self.online
        timer.action(Clock.current)
        await self.drain()
        self.assertTrue(entity.available)
        self.assertIsNone(entity._offline_since)

    async def test_restart_keeps_remaining_two_hours_then_expires(self):
        entity = await self.make_sensor()
        self.change(entity, None)
        saved = deepcopy(entity._record)
        entity._cancel_updates()
        Clock.current += timedelta(hours=10)
        restored = await self.make_sensor(saved)
        self.assertTrue(restored.available)
        self.assertEqual(self.timers[-1].when - Clock.current, timedelta(hours=2))
        Clock.current += timedelta(hours=3)
        restored._cancel_updates()
        expired = await self.make_sensor(deepcopy(restored._record))
        self.assertFalse(expired.available)
        self.assertTrue(expired.extra_state_attributes["retention_expired"])

    async def test_restart_without_known_outage_uses_last_source_observation(self):
        entity = await self.make_sensor()
        saved = deepcopy(entity._record)
        entity._cancel_updates()
        self.hass.states.items.pop(self.source_id)
        Clock.current += timedelta(hours=10)
        restored = await self.make_sensor(saved)
        self.assertEqual(self.timers[-1].when - Clock.current, timedelta(hours=2))
        self.assertTrue(restored.available)

    async def test_legacy_restore_without_source_timestamp_is_not_given_new_lease(self):
        self.hass.states.items.pop(self.source_id)
        entity = await self.make_sensor(
            {"snapshot": {"value": "Schule", "attributes": {"Zones": ["Schule"]}}}
        )
        self.assertFalse(entity.available)
        self.assertTrue(entity.extra_state_attributes["retention_expired"])

    async def test_startup_missing_source_keeps_snapshot_then_recovers(self):
        entity = await self.make_sensor()
        saved = deepcopy(entity._record)
        entity._cancel_updates()
        Clock.current += timedelta(minutes=10)
        self.hass.states.items.pop(self.source_id)
        self.hass.is_running = False
        restored = await self.make_sensor(saved)
        self.assertEqual(restored.extra_state_attributes["source_status"], "restoring")
        self.assertTrue(restored.available)
        self.hass.is_running = True
        self.change(restored, self.online)
        await self.drain()
        self.assertEqual(restored.extra_state_attributes["source_status"], "available")

    async def test_late_response_cannot_revive_offline_source(self):
        entity = await self.make_sensor()
        before = dict(entity._attributes)
        started, finish = asyncio.Event(), asyncio.Event()

        async def reverse(*args):
            started.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                await finish.wait()  # Deliberately emulate an uncancellable response.
            return {"address": {"road": "Wrong"}}

        entity._geocoder.async_reverse = reverse
        entity._last_geocoded_coordinates = None
        self.change(entity, self.online)
        await started.wait()
        self.change(entity, None)
        finish.set()
        await self.drain()
        self.assertEqual(entity._attributes, before)
        self.assertEqual(entity.extra_state_attributes["source_status"], "missing")

    async def test_unload_cancels_timer_and_ignores_late_callbacks(self):
        entity = await self.make_sensor()
        self.change(entity, None)
        timer = self.timers[-1]
        entity._cancel_updates()
        self.assertTrue(timer.cancelled)
        timer.action(timer.when)
        self.assertIsNone(entity._expiry_unsub)

    def manager(self):
        self.added = []

        def add(entities):
            for entity in entities:
                entity.hass = self.hass
                existing = self.hass.registry.async_get_entity_id(
                    "sensor", "geocoded_tracker", entity._attr_unique_id
                )
                entity.entity_id = existing or "sensor.mos_adresse"
                self.hass.registry.entities[entity.entity_id] = support.entry(
                    entity.entity_id,
                    "geocoded_tracker",
                    unique_id=entity._attr_unique_id,
                )
                self.added.append(entity)
                self.hass.async_create_task(entity.async_added_to_hass())

        manager = self.sensor.TrackerEntityManager(self.hass, add, self.geocoder)
        self.addCleanup(manager.async_stop)
        return manager

    async def test_manager_missing_state_does_not_remove_and_startup_restores(self):
        manager = self.manager()
        await manager.async_reconcile()
        await self.drain()
        entity = manager._entities[self.source_id]
        self.change(entity, None)
        await manager.async_reconcile()
        self.assertIs(manager._entities[self.source_id], entity)
        records = deepcopy(manager._records)
        manager.async_stop()
        restored = self.manager()
        restored._records = records
        await restored.async_reconcile()
        await self.drain()
        self.assertTrue(restored._entities[self.source_id].available)

    async def test_rename_migrates_legacy_id_and_preserves_sensor_and_deadline(self):
        target = "sensor.meine_adresse_2"
        self.hass.registry.entities[target] = support.entry(
            target, "geocoded_tracker", unique_id=self.source_id + "_geocoded_location"
        )
        manager = self.manager()
        await manager.async_reconcile()
        await self.drain()
        entity = manager._entities[self.source_id]
        self.change(entity, None)
        deadline = self.timers[-1].when
        new = "device_tracker.umbenannt"
        self.hass.registry.async_update_entity(self.source_id, new_entity_id=new)
        manager.async_registry_changed(
            types.SimpleNamespace(
                data={
                    "action": "update",
                    "entity_id": new,
                    "old_entity_id": self.source_id,
                }
            )
        )
        await self.drain()
        self.assertIs(manager._entities[new], entity)
        self.assertEqual(entity.entity_id, target)
        self.assertEqual(self.timers[-1].when, deadline)
        self.assertEqual(
            self.hass.states.get("geocoded_tracker.companion").attributes["sensors"],
            {new: target},
        )

    async def test_registry_removal_cleans_sensor_and_snapshot(self):
        manager = self.manager()
        await manager.async_reconcile()
        await self.drain()
        self.hass.registry.async_remove(self.source_id)
        manager.async_registry_changed(
            types.SimpleNamespace(
                data={"action": "remove", "entity_id": self.source_id}
            )
        )
        await self.drain()
        self.assertEqual(manager._records, {})
        self.assertEqual(manager._entities, {})
        self.assertIsNone(self.hass.registry.async_get("sensor.mos_adresse"))
        await manager.async_reconcile()
        self.assertEqual(len(self.added), 1)

    async def test_disabled_source_keeps_registry_and_returns_on_enable(self):
        manager = self.manager()
        await manager.async_reconcile()
        await self.drain()
        entity = manager._entities[self.source_id]
        self.hass.registry.entities[self.source_id].disabled_by = "user"
        await manager.async_reconcile()
        self.assertFalse(entity.available)
        self.assertIsNotNone(self.hass.registry.async_get(entity.entity_id))
        self.hass.registry.entities[self.source_id].disabled_by = None
        await manager.async_reconcile()
        await self.drain()
        self.assertTrue(entity.available)

    async def test_hidden_source_is_suspended_and_returns_on_registry_event(self):
        manager = self.manager()
        await manager.async_reconcile()
        await self.drain()
        entity = manager._entities[self.source_id]
        source = self.hass.registry.entities[self.source_id]
        source.hidden_by = "user"
        manager.async_registry_changed(
            types.SimpleNamespace(data={"action": "update", "entity_id": self.source_id})
        )
        await self.drain()
        self.assertFalse(entity.available)
        self.assertEqual(entity.extra_state_attributes["source_status"], "hidden")
        runtime = self.hass.states.get("geocoded_tracker.companion")
        self.assertIn(self.source_id, runtime.attributes["excluded_trackers"])
        self.assertNotIn(self.source_id, runtime.attributes["sensors"])
        self.assertIsNotNone(self.hass.registry.async_get(entity.entity_id))
        source.hidden_by = None
        manager.async_registry_changed(
            types.SimpleNamespace(data={"action": "update", "entity_id": self.source_id})
        )
        await self.drain()
        self.assertIs(manager._entities[self.source_id], entity)
        self.assertTrue(entity.available)
        runtime = self.hass.states.get("geocoded_tracker.companion")
        self.assertNotIn(self.source_id, runtime.attributes["excluded_trackers"])
        self.assertEqual(runtime.attributes["sensors"][self.source_id], entity.entity_id)

    async def test_missing_control_preserves_extra_but_explicit_deselection_removes_it(
        self,
    ):
        self.hass.registry.entities[self.source_id].platform = "mobile_app"
        self.hass.states.async_set(
            "sensor.ha_geocoded_tracker_control",
            "ready",
            {"extra_trackers": [self.source_id]},
        )
        manager = self.manager()
        await manager.async_reconcile()
        await self.drain()
        self.hass.states.items.pop("sensor.ha_geocoded_tracker_control")
        await manager.async_reconcile()
        self.assertIn(self.source_id, manager._entities)
        self.hass.states.async_set(
            "sensor.ha_geocoded_tracker_control", "ready", {"extra_trackers": []}
        )
        await manager.async_reconcile()
        self.assertEqual(manager._records, {})


class RetentionDisplayTests(unittest.TestCase):
    def test_absent_and_coordinate_less_sources_stay_visible(self):
        app = support.app
        source_id = "device_tracker.mo"
        mapping = {source_id: "sensor.mos_adresse"}
        for states in (
            [],
            [{"entity_id": source_id, "state": "unavailable", "attributes": {}}],
        ):
            sources = app.find_trackers(states, set(), {source_id}, mapping)
            self.assertEqual(len(sources), 1)
            target = {
                "state": "Schule",
                "attributes": {
                    "source_status": "offline",
                    "location_stale": True,
                    "Location": [51, 6],
                    "Zones": ["Schule"],
                },
            }
            app.update_ingress_status(sources[0], target, mapping[source_id])
            shown = app.STATUS["trackers"][source_id]
            self.assertIn("offline", shown["sensor_status"])
            self.assertEqual(shown["latitude"], 51)
            self.assertEqual(shown["zone"], "Schule")
            target["attributes"]["retention_expired"] = True
            target["state"] = "unavailable"
            app.update_ingress_status(sources[0], target, mapping[source_id])
            self.assertIn(
                "abgelaufen", app.STATUS["trackers"][source_id]["sensor_status"]
            )
