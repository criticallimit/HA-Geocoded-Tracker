"""Offline regressions. HA boundary doubles are not a running Core instance."""

import ast
import asyncio
import importlib.util
import json
import re
import sys
import tempfile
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


app = load_module("tracker_app", ROOT / "geocoded_tracker/rootfs/app.py")


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        marker = Path(self.temp.name) / "pending"
        marker.write_text("0.1.24")
        self.marker = marker
        patcher = patch.object(app, "COMPANION_RESTART_FILE", marker)
        patcher.start()
        self.addCleanup(patcher.stop)
        app.STATUS.update(config_entry_state=None, companion_status="unknown")

    def runtime(self, version="0.1.24"):
        return [
            {
                "entity_id": app.RUNTIME_ENTITY_ID,
                "state": "loaded",
                "attributes": {"version": version},
            }
        ]

    def test_restart_not_acknowledged_without_live_companion(self):
        app.STATUS["config_entry_state"] = "loaded"
        self.assertEqual(app.pending_companion_version([]), "0.1.24")
        self.assertTrue(self.marker.exists())

    def test_restart_not_acknowledged_on_setup_error(self):
        app.STATUS["config_entry_state"] = "setup_error"
        self.assertEqual(app.pending_companion_version(self.runtime()), "0.1.24")

    def test_old_runtime_requires_restart(self):
        app.STATUS["config_entry_state"] = "loaded"
        self.assertEqual(
            app.pending_companion_version(self.runtime("0.1.22")), "0.1.24"
        )

    def test_loaded_current_runtime_acknowledges_restart(self):
        app.STATUS["config_entry_state"] = "loaded"
        self.assertEqual(app.pending_companion_version(self.runtime()), "")
        self.assertFalse(self.marker.exists())
        self.assertEqual(app.pending_companion_version(self.runtime()), "")
        self.assertEqual(app.STATUS["loaded_companion_version"], "0.1.24")

    def test_diagnostics_failure_is_not_missing_entry(self):
        with patch.object(
            app, "get_companion_config_entries", side_effect=app.AppError("HTTP 503")
        ):
            app.refresh_companion_diagnostics()
        self.assertEqual(app.STATUS["companion_status"], "diagnostics_unavailable")
        self.assertEqual(app.STATUS["companion_error"], "HTTP 503")
        with patch.object(app, "get_companion_config_entries", return_value=[]):
            app.refresh_companion_diagnostics()
        self.assertEqual(app.STATUS["companion_status"], "not_configured")
        self.assertIsNone(app.STATUS["companion_error"])

    def test_discovery_requires_acknowledgement(self):
        with (
            patch.object(app, "core_headers", return_value={}),
            patch.object(app, "request_json") as request,
        ):
            for response in (
                None,
                {},
                {"result": "error"},
                {"result": "ok", "data": {}},
            ):
                request.return_value = response
                self.assertFalse(app.ensure_supervisor_discovery())
            request.return_value = {"result": "ok", "data": {"uuid": "abc"}}
            self.assertTrue(app.ensure_supervisor_discovery())
            self.assertEqual(app.STATUS["discovery_uuid"], "abc")
            self.assertEqual(request.call_args.kwargs["method"], "POST")
            self.assertIn(
                "companion_version", request.call_args.kwargs["payload"]["config"]
            )

    def test_config_entries_reject_invalid_response(self):
        with (
            patch.object(app, "core_headers", return_value={}),
            patch.object(app, "request_json", return_value={}),
        ):
            with self.assertRaises(app.AppError):
                app.get_companion_config_entries()

    def test_connection_reset_is_retryable_app_error(self):
        with patch.object(
            app.urllib.request, "urlopen", side_effect=ConnectionResetError("reset")
        ):
            with self.assertRaises(app.AppError):
                app.request_json("http://supervisor/core/api/config")

    def test_startup_waits_for_running_core(self):
        # Stop the infinite loop at its wait; no discovery may be sent yet.
        with (
            patch.object(app, "start_ingress_server"),
            patch.object(app, "dismiss_legacy_restart_notification"),
            patch.object(app, "get_ha_config", return_value={"state": "STARTING"}),
            patch.object(app, "ensure_supervisor_discovery") as discovery,
            patch.object(app.CoreStateStream, "start"),
            patch.object(app.STATES_CHANGED, "wait", side_effect=KeyboardInterrupt),
        ):
            with self.assertRaises(KeyboardInterrupt):
                app.main()
            discovery.assert_not_called()


class AbortFlow(Exception):
    pass


class FlowDouble:
    """Minimal public ConfigFlow boundary for executing companion decisions."""

    def __init_subclass__(cls, **kwargs):
        pass

    def __init__(self):
        self.entries = []
        self.unique_id = None

    async def async_set_unique_id(self, unique_id):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self):
        if any(entry.get("unique_id") == self.unique_id for entry in self.entries):
            raise AbortFlow("already_configured")

    def _async_current_entries(self):
        return self.entries

    def async_abort(self, **kwargs):
        return {"type": "abort", **kwargs}

    def async_create_entry(self, **kwargs):
        return {"type": "create_entry", **kwargs}

    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}


class FlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        names = [
            "homeassistant",
            "homeassistant.config_entries",
            "homeassistant.core",
            "homeassistant.helpers",
            "homeassistant.helpers.service_info",
            "homeassistant.helpers.service_info.hassio",
            "homeassistant.components",
            "homeassistant.components.repairs",
            "companion_test",
        ]
        modules = {name: types.ModuleType(name) for name in names}
        modules["homeassistant"].config_entries = modules[
            "homeassistant.config_entries"
        ]
        modules["homeassistant.config_entries"].ConfigFlow = FlowDouble
        modules["homeassistant.config_entries"].ConfigFlowResult = dict
        modules["homeassistant.helpers.service_info.hassio"].HassioServiceInfo = object
        modules["homeassistant.core"].HomeAssistant = object
        modules["homeassistant.components.repairs"].RepairsFlow = FlowDouble
        modules["homeassistant.components.repairs"].RepairsFlowResult = dict
        modules["companion_test"].__path__ = [str(COMPONENT)]
        cls.module_patch = patch.dict(sys.modules, modules)
        cls.module_patch.start()
        cls.flow = load_module(
            "companion_test.config_flow", COMPONENT / "config_flow.py"
        )
        cls.repairs = load_module("companion_test.repairs", COMPONENT / "repairs.py")

    @classmethod
    def tearDownClass(cls):
        cls.module_patch.stop()

    def test_discovery_creates_entry_without_confirmation(self):
        flow = self.flow.GeocodedTrackerConfigFlow()
        result = asyncio.run(
            flow.async_step_hassio(
                types.SimpleNamespace(uuid="abc", slug="repo_tracker")
            )
        )
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(flow.unique_id, "abc")
        self.assertEqual(result["data"]["app_slug"], "repo_tracker")

    def test_existing_manual_or_legacy_entry_prevents_duplicate(self):
        for unique_id in (None, "default_discovery_unique_id"):
            flow = self.flow.GeocodedTrackerConfigFlow()
            flow.entries = [{"unique_id": unique_id}]
            result = asyncio.run(
                flow.async_step_hassio(types.SimpleNamespace(uuid="abc", slug="app"))
            )
            self.assertEqual(result["type"], "abort")

    def test_repeated_discovery_deduplicates_by_supervisor_uuid(self):
        flow = self.flow.GeocodedTrackerConfigFlow()
        flow.entries = [{"unique_id": "abc"}]
        with self.assertRaises(AbortFlow):
            asyncio.run(
                flow.async_step_hassio(types.SimpleNamespace(uuid="abc", slug="app"))
            )

    def test_manual_setup(self):
        flow = self.flow.GeocodedTrackerConfigFlow()
        self.assertEqual(asyncio.run(flow.async_step_user())["type"], "form")
        self.assertEqual(asyncio.run(flow.async_step_user({}))["type"], "create_entry")

    def test_repair_requires_confirmation_before_restart(self):
        flow = self.repairs.RestartRequiredFixFlow()
        self.assertEqual(asyncio.run(flow.async_step_init())["type"], "form")
        calls = []

        async def service_call(*args):
            calls.append(args)

        flow.hass = types.SimpleNamespace(
            services=types.SimpleNamespace(async_call=service_call)
        )
        self.assertEqual(
            asyncio.run(flow.async_step_confirm_restart({}))["type"], "create_entry"
        )
        self.assertEqual(calls, [("homeassistant", "restart")])


class StaticTests(unittest.TestCase):
    def test_all_python_and_json_parse(self):
        for path in (ROOT / "geocoded_tracker").rglob("*.py"):
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for path in COMPONENT.rglob("*.json"):
            json.loads(path.read_text(encoding="utf-8"))

    def test_manifest_visible_in_integrations_and_versions_match(self):
        manifest = json.loads((COMPONENT / "manifest.json").read_text())
        # Frontend's Integrations tab explicitly excludes helper.
        self.assertIn(
            manifest["integration_type"], ["device", "hub", "service", "hardware"]
        )
        self.assertTrue(manifest["config_flow"])
        self.assertTrue(manifest["single_config_entry"])
        constants = load_module("tracker_constants", COMPONENT / "const.py")
        self.assertEqual(constants.VERSION, manifest["version"])
        config = (ROOT / "geocoded_tracker/config.yaml").read_text()
        app_version = re.search(r'version: "([^\"]+)"', config).group(1)
        # UI/documentation-only App updates do not require a new Core bundle.
        self.assertGreaterEqual(
            tuple(map(int, app_version.split("."))),
            tuple(map(int, constants.VERSION.split("."))),
        )


if __name__ == "__main__":
    unittest.main()

