"""Registry selection and sensor lifecycle regressions with HA boundary doubles."""

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "geocoded_tracker/rootfs/component/geocoded_tracker"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


app = load_module("selection_app", ROOT / "geocoded_tracker/rootfs/app.py")


def state(entity_id, attributes=None, value="not_home"):
    return types.SimpleNamespace(
        entity_id=entity_id, attributes=attributes or {}, state=value
    )


def entry(
    entity_id,
    platform="icloud",
    disabled_by=None,
    config_entry_id=None,
    unique_id="source",
    hidden_by=None,
):
    return types.SimpleNamespace(
        id="registry_" + entity_id,
        entity_id=entity_id,
        platform=platform,
        disabled_by=disabled_by,
        hidden_by=hidden_by,
        config_entry_id=config_entry_id,
        unique_id=unique_id,
        device_id=None,
    )


class StatesDouble:
    def __init__(self):
        self.items = {}

    def get(self, entity_id):
        return self.items.get(entity_id)

    def async_set(self, entity_id, value, attributes):
        self.items[entity_id] = state(entity_id, attributes, value)


class RegistryDouble:
    def __init__(self):
        self.entities = {}

    def async_get(self, entity_id):
        return self.entities.get(entity_id)

    def async_remove(self, entity_id):
        self.entities.pop(entity_id, None)

    def async_update_entity(self, entity_id, **changes):
        item = self.entities.pop(entity_id)
        for key, value in changes.items():
            setattr(
                item,
                {"new_entity_id": "entity_id", "new_unique_id": "unique_id"}.get(
                    key, key
                ),
                value,
            )
        self.entities[item.entity_id] = item
        return item

    def async_get_entity_id(self, domain, platform, unique_id):
        return next(
            (
                item.entity_id
                for item in self.entities.values()
                if item.entity_id.startswith(domain + ".")
                and item.platform == platform
                and item.unique_id == unique_id
            ),
            None,
        )


class EntityDouble:
    async def async_added_to_hass(self):
        pass

    def async_on_remove(self, action):
        if not hasattr(self, "remove_callbacks"):
            self.remove_callbacks = []
        self.remove_callbacks.append(action)

    async def async_remove(self):
        for action in getattr(self, "remove_callbacks", []):
            action()
        self.removed = True

    def async_write_ha_state(self):
        self.hass.states.async_set(
            self.entity_id,
            self.native_value if self.available else "unavailable",
            self.extra_state_attributes,
        )


class RestoreDouble:
    async def async_get_last_state(self):
        return None

    async def async_get_last_sensor_data(self):
        return None


class RestoreSensorDouble(EntityDouble, RestoreDouble):
    pass


class SensorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        names = [
            "homeassistant",
            "homeassistant.components",
            "homeassistant.components.sensor",
            "homeassistant.config_entries",
            "homeassistant.core",
            "homeassistant.helpers",
            "homeassistant.helpers.entity_registry",
            "homeassistant.helpers.entity_platform",
            "homeassistant.helpers.event",
            "homeassistant.helpers.restore_state",
            "homeassistant.helpers.storage",
            "homeassistant.helpers.start",
            "selection_component",
        ]
        modules = {name: types.ModuleType(name) for name in names}
        modules["selection_component"].__path__ = [str(COMPONENT)]
        modules["homeassistant.components.sensor"].SensorEntity = EntityDouble
        modules["homeassistant.components.sensor"].RestoreSensor = RestoreSensorDouble
        modules["homeassistant.helpers.storage"].Store = object
        modules["homeassistant.helpers.start"].async_at_started = lambda *args: (
            lambda: None
        )
        modules["homeassistant.config_entries"].ConfigEntry = object
        for name in ("Event", "HomeAssistant", "State"):
            setattr(modules["homeassistant.core"], name, object)
        modules["homeassistant.core"].callback = lambda fn: fn
        registry = modules["homeassistant.helpers.entity_registry"]
        registry.async_get = lambda hass: hass.registry
        modules["homeassistant.helpers"].entity_registry = registry
        modules["homeassistant.helpers.entity_platform"].AddEntitiesCallback = object
        events = modules["homeassistant.helpers.event"]
        events.TrackStates = object
        events.async_track_state_change_event = lambda *args: lambda: None
        events.async_track_state_change_filtered = lambda *args: None
        self.timers = []

        def point(hass, action, when):
            timer = types.SimpleNamespace(action=action, when=when, cancelled=False)
            self.timers.append(timer)

            def cancel():
                timer.cancelled = True

            return cancel

        events.async_track_point_in_utc_time = point
        modules["homeassistant.helpers.restore_state"].RestoreEntity = RestoreDouble
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sensor = load_module("selection_component.sensor", COMPONENT / "sensor.py")
        self.hass = types.SimpleNamespace(
            states=StatesDouble(), registry=RegistryDouble(), is_running=True
        )
        self.config_entries = {}
        self.hass.config_entries = types.SimpleNamespace(
            async_get_entry=self.config_entries.get
        )
        self.tasks = []

        def create_task(coroutine):
            task = asyncio.create_task(coroutine)
            self.tasks.append(task)
            return task

        self.hass.async_create_task = create_task

    async def test_real_icloud_tracker_needs_no_attribute_markers(self):
        self.hass.registry.entities["device_tracker.iphone_von_mo"] = entry(
            "device_tracker.iphone_von_mo"
        )
        self.hass.states.items["device_tracker.iphone_von_mo"] = state(
            "device_tracker.iphone_von_mo", {"latitude": 51.4, "longitude": 6.6}
        )
        self.assertEqual(
            self.sensor._selected_trackers(self.hass), {"device_tracker.iphone_von_mo"}
        )

    async def test_same_phone_from_other_integrations_is_excluded(self):
        for name, platform in [
            ("mo", "icloud"),
            ("mo_2", "mobile_app"),
            ("mo_3", "router"),
        ]:
            entity_id = "device_tracker." + name
            self.hass.registry.entities[entity_id] = entry(entity_id, platform)
        self.assertEqual(
            self.sensor._selected_trackers(self.hass), {"device_tracker.mo"}
        )

    async def test_disabled_icloud_and_non_tracker_entities_are_excluded(self):
        for item in [
            entry("device_tracker.disabled", disabled_by="user"),
            entry("sensor.mo"),
        ]:
            self.hass.registry.entities[item.entity_id] = item
        self.assertEqual(self.sensor._selected_trackers(self.hass), set())

    async def test_hidden_icloud_cannot_be_selected_as_extra(self):
        hidden = "device_tracker.hidden"
        disabled = "device_tracker.disabled"
        visible = "device_tracker.visible"
        for item in (
            entry(hidden, hidden_by="user"),
            entry(disabled, disabled_by="user"),
            entry(visible),
        ):
            self.hass.registry.entities[item.entity_id] = item
        self.hass.states.async_set(
            "sensor.ha_geocoded_tracker_control",
            "ready",
            {"extra_trackers": [hidden, disabled]},
        )
        self.assertEqual(self.sensor._selected_trackers(self.hass), {visible})
        manager = self.sensor.TrackerEntityManager(self.hass, lambda entities: None, None)
        self.assertEqual(manager._selected_sources(), {visible})
        manager.async_publish_sources()
        runtime = self.hass.states.get("geocoded_tracker.companion")
        self.assertEqual(set(runtime.attributes["excluded_trackers"]), {hidden, disabled})

    async def test_config_entry_ownership_and_explicit_extras(self):
        self.config_entries["cloud"] = types.SimpleNamespace(domain="icloud")
        self.hass.registry.entities["device_tracker.mo"] = entry(
            "device_tracker.mo", platform="device_tracker", config_entry_id="cloud"
        )
        self.hass.states.async_set(
            "sensor.ha_geocoded_tracker_control",
            "ready",
            {"extra_trackers": ["device_tracker.explicit"]},
        )
        self.assertEqual(
            self.sensor._selected_trackers(self.hass),
            {"device_tracker.mo", "device_tracker.explicit"},
        )

    async def test_initial_placeholder_is_taken_over_and_geocoded(self):
        source_id = "device_tracker.iphone_von_mo"
        # This reproduces the old skip: real iCloud ownership and GPS, but no
        # tracking_type/owner_fullname/account_fetch_interval state attributes.
        self.hass.registry.entities[source_id] = entry(source_id)
        self.hass.states.items[source_id] = state(
            source_id, {"latitude": 51.4, "longitude": 6.6}
        )
        target_id = "sensor.iphone_von_mo_geocoded_location"
        self.hass.registry.entities[target_id] = entry(
            target_id, "geocoded_tracker", unique_id=source_id + "_geocoded_location"
        )
        self.hass.states.async_set(target_id, "unavailable", {"restored": True})
        calls = []

        async def reverse(lat, lon):
            calls.append((lat, lon))
            return {"address": {"road": "Teststraße", "house_number": "7"}}

        self.hass.config = types.SimpleNamespace(time_zone="Europe/Berlin")
        added = []

        def add_entities(entities):
            for entity in entities:
                entity.hass = self.hass
                entity.entity_id = target_id
                added.append(entity)
                self.hass.async_create_task(entity.async_added_to_hass())

        manager = self.sensor.TrackerEntityManager(
            self.hass, add_entities, types.SimpleNamespace(async_reverse=reverse)
        )
        await manager.async_reconcile()
        while self.tasks:
            await self.tasks.pop(0)
        result = self.hass.states.get(target_id)
        self.assertEqual(result.state, "Teststraße 7")
        self.assertNotIn("restored", result.attributes)
        self.assertEqual(result.attributes["source_entity_id"], source_id)
        self.assertEqual(calls, [(51.4, 6.6)])
        # A transient iCloud state without coordinates must not remove its sensor.
        self.hass.states.items[source_id] = state(source_id, {}, "unavailable")
        await manager.async_reconcile()
        self.assertEqual(len(added), 1)
        self.assertIn(source_id, manager._entities)

    async def test_sensor_mapping_respects_renamed_and_suffixed_registry_ids(self):
        source_id = "device_tracker.mo"
        self.hass.registry.entities[source_id] = entry(source_id)
        actual_id = "sensor.mos_adresse_2"
        self.hass.registry.entities[actual_id] = entry(
            actual_id, "geocoded_tracker", unique_id=source_id + "_geocoded_location"
        )
        manager = self.sensor.TrackerEntityManager(
            self.hass, lambda entities: None, None
        )
        manager.async_publish_sources()
        runtime = self.hass.states.get("geocoded_tracker.companion")
        self.assertEqual(runtime.attributes["sensors"], {source_id: actual_id})


class DisplayTests(unittest.TestCase):
    def test_source_membership_comes_from_running_companion(self):
        source = {
            "entity_id": "device_tracker.mo",
            "attributes": {"latitude": 51.4, "longitude": 6.6},
        }
        other = {
            "entity_id": "device_tracker.mo_2",
            "attributes": {
                "latitude": 51.4,
                "longitude": 6.6,
                "tracking_type": "position",
                "owner_fullname": "Mo",
                "battery_status": "charged",
            },
        }
        runtime = {
            "entity_id": app.RUNTIME_ENTITY_ID,
            "state": "loaded",
            "attributes": {
                "icloud_trackers": [source["entity_id"]],
                "sensors": {source["entity_id"]: "sensor.mos_adresse_2"},
            },
        }
        cloud, sensors = app.companion_sources([source, other, runtime])
        self.assertEqual(app.find_trackers([source, other], set(), cloud), [source])
        self.assertEqual(sensors[source["entity_id"]], "sensor.mos_adresse_2")
        self.assertEqual(app.companion_sources([source, other]), (set(), {}))

    def test_excluded_icloud_is_removed_from_overview_and_extra_candidates(self):
        hidden = "device_tracker.hidden"
        disabled = "device_tracker.disabled"
        visible = "device_tracker.visible"
        other = "device_tracker.other"
        states = [
            {"entity_id": source, "state": "not_home",
             "attributes": {"latitude": 51.4, "longitude": 6.6}}
            for source in (hidden, disabled, visible, other)
        ]
        runtime = {
            "entity_id": app.RUNTIME_ENTITY_ID,
            "state": "loaded",
            "attributes": {
                "icloud_trackers": [visible],
                "excluded_trackers": [hidden, disabled],
                "sensors": {hidden: "sensor.hidden", disabled: "sensor.disabled"},
            },
        }
        with patch.dict(app.STATUS, {"trackers": {hidden: {}, disabled: {}}}):
            app.refresh_overview(states + [runtime], {hidden, disabled})
            self.assertEqual(set(app.STATUS["trackers"]), {visible})
            self.assertEqual(
                {item["entity_id"] for item in app.STATUS["available_extra_trackers"]},
                {other},
            )

    def test_restored_placeholder_has_explicit_status(self):
        source = {"entity_id": "device_tracker.mo", "attributes": {}}
        target = {
            "entity_id": "sensor.mo_geocoded_location",
            "state": "unavailable",
            "attributes": {"restored": True},
        }
        app.update_ingress_status(source, target, target["entity_id"])
        self.assertEqual(
            app.STATUS["trackers"][source["entity_id"]]["sensor_status"],
            "Nicht geladen (wiederhergestellt)",
        )


if __name__ == "__main__":
    unittest.main()
