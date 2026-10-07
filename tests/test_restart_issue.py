"""Restart Repairs must run on Core's event-loop thread, including updates."""

import asyncio
import importlib.util
import sys
import threading
import types
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

COMPONENT = (
    Path(__file__).resolve().parents[1]
    / "geocoded_tracker/rootfs/component/geocoded_tracker"
)


class RestartIssueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        names = [
            "homeassistant",
            "homeassistant.config_entries",
            "homeassistant.const",
            "homeassistant.core",
            "homeassistant.helpers",
            "homeassistant.helpers.issue_registry",
            "homeassistant.helpers.aiohttp_client",
            "homeassistant.helpers.event",
            "restart_component",
        ]
        modules = {name: types.ModuleType(name) for name in names}
        modules["homeassistant.config_entries"].ConfigEntry = object
        modules["homeassistant.const"].Platform = types.SimpleNamespace(SENSOR="sensor")
        modules["homeassistant.core"].Event = object
        modules["homeassistant.core"].HomeAssistant = object

        def callback(function):
            # Same marker used by homeassistant.core.callback.
            function._hass_callback = True
            return function

        modules["homeassistant.core"].callback = callback
        self.thread_id = threading.get_ident()
        self.issues = {}

        def verify_thread():
            if threading.get_ident() != self.thread_id:
                raise RuntimeError("Repair called outside the event-loop thread")

        def create_issue(*, domain, issue_id, **kwargs):
            verify_thread()
            self.issues[(domain, issue_id)] = kwargs

        def delete_issue(hass, domain, issue_id):
            verify_thread()
            self.issues.pop((domain, issue_id), None)

        issues = modules["homeassistant.helpers.issue_registry"]
        issues.async_create_issue = create_issue
        issues.async_delete_issue = delete_issue
        issues.IssueSeverity = types.SimpleNamespace(WARNING="warning")
        modules["homeassistant.helpers"].issue_registry = issues
        modules["homeassistant.helpers.aiohttp_client"].async_get_clientsession = (
            lambda hass: None
        )
        self.listeners = []

        def track(hass, entity_ids, action):
            self.listeners.append(action)
            return lambda: self.listeners.remove(action)

        modules["homeassistant.helpers.event"].async_track_state_change_event = track
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location(
            "restart_component",
            COMPONENT / "__init__.py",
            submodule_search_locations=[str(COMPONENT)],
        )
        self.component = importlib.util.module_from_spec(spec)
        sys.modules["restart_component"] = self.component
        spec.loader.exec_module(self.component)
        self.states = {}
        self.unload_callbacks = []

        async def forward(*args):
            pass

        async def unload(*args):
            return True

        self.hass = types.SimpleNamespace(
            data={},
            states=types.SimpleNamespace(
                get=self.states.get,
                async_set=lambda entity_id, value, attributes: self.states.update(
                    {
                        entity_id: types.SimpleNamespace(
                            state=value, attributes=attributes
                        )
                    }
                ),
                async_remove=lambda entity_id: self.states.pop(entity_id, None),
            ),
            config=types.SimpleNamespace(language="de"),
            config_entries=types.SimpleNamespace(
                async_forward_entry_setups=forward, async_unload_platforms=unload
            ),
        )
        self.entry = types.SimpleNamespace(
            entry_id="companion", async_on_unload=self.unload_callbacks.append
        )

    def control(self, version):
        self.states[self.component.CONTROL_ENTITY_ID] = types.SimpleNamespace(
            attributes={"required_companion_version": version}
        )

    async def fire_control_change(self):
        # Core unwraps partials before classifying callback vs executor jobs.
        for action in self.listeners:
            target = action
            while isinstance(target, partial):
                target = target.func
            event = types.SimpleNamespace(data={})
            if getattr(target, "_hass_callback", False):
                action(event)
            else:
                await asyncio.to_thread(action, event)

    async def test_update_creates_repair_on_event_loop_and_acknowledgement_removes_it(
        self,
    ):
        self.control("")
        self.assertTrue(await self.component.async_setup_entry(self.hass, self.entry))
        self.assertFalse(self.issues)
        self.control("99.0.0")
        await self.fire_control_change()
        issue = self.issues[(self.component.DOMAIN, self.component.RESTART_ISSUE_ID)]
        self.assertTrue(issue["is_fixable"])
        self.assertEqual(issue["translation_key"], "restart_required")
        self.assertEqual(issue["translation_placeholders"], {"version": "99.0.0"})
        self.control("")
        await self.fire_control_change()
        self.assertFalse(self.issues)

    async def test_pending_update_at_setup_creates_repair(self):
        self.control("99.0.0")
        await self.component.async_setup_entry(self.hass, self.entry)
        self.assertIn(
            (self.component.DOMAIN, self.component.RESTART_ISSUE_ID), self.issues
        )

    async def test_loaded_version_requires_no_repair(self):
        self.control(self.component.VERSION)
        await self.component.async_setup_entry(self.hass, self.entry)
        self.assertFalse(self.issues)


if __name__ == "__main__":
    unittest.main()
