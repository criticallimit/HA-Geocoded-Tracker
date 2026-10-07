"""Supervisor acknowledgement and persistence regressions."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_companion as support

app = support.app


class OptionsTests(unittest.TestCase):
    def test_supervisor_rejection_is_not_success(self):
        for result in ({"result": "error"}, {}, None):
            with (
                patch.object(app, "core_headers", return_value={}),
                patch.object(app, "request_json", return_value=result),
                self.assertRaises(app.AppError),
            ):
                app.save_app_options({"extra_trackers": []})

    def test_ui_changes_selection_and_preserves_other_options(self):
        with patch.object(
            app,
            "load_options",
            return_value={
                "extra_trackers": ["device_tracker.old"],
                "log_level": "debug",
                "geocoding_url": "https://example.test/reverse",
            },
        ):
            options = app.validated_options(
                {"extra_trackers": ["device_tracker.new", "device_tracker.new"]}
            )
        self.assertEqual(options["extra_trackers"], ["device_tracker.new"])
        self.assertEqual(options["log_level"], "debug")
        self.assertEqual(options["geocoding_url"], "https://example.test/reverse")

    def test_invalid_entity_ids_are_rejected(self):
        for entity in (
            "sensor.mo",
            "device_tracker.",
            "device_tracker.foo/bar",
            None,
            42,
        ):
            with self.assertRaises(app.AppError):
                app.validated_options({"extra_trackers": [entity]})

    def test_malformed_saved_options_recover(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "options.json"
            path.write_text('{"extra_trackers":null,"geocoding_url":"file:///tmp"}')
            with patch.object(app, "OPTIONS_FILE", path):
                options = app.load_options()
        self.assertEqual(options["extra_trackers"], [])
        self.assertEqual(
            options["geocoding_url"], "https://nominatim.openstreetmap.org/reverse"
        )

    def test_status_poll_does_not_request_supervisor(self):
        with patch.object(app, "get_app_info") as metadata:
            app.status_snapshot()
        metadata.assert_not_called()
