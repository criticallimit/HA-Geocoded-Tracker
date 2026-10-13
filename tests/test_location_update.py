"""Exercise the actual Ingress endpoint without contacting Home Assistant."""

import json
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import test_companion as support

app = support.app


class LocationUpdateTests(unittest.TestCase):
    def setUp(self):
        app.SCAN_REQUESTED.clear()
        app.STATES_CHANGED.clear()
        self.addCleanup(app.SCAN_REQUESTED.clear)
        self.addCleanup(app.STATES_CHANGED.clear)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.IngressHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path):
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", path)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_refresh_all_accounts_via_core_proxy(self):
        for path in ("/api/location-update", "/ingress/session/api/location-update/"):
            with (
                patch.dict(app.os.environ, {"SUPERVISOR_TOKEN": "private-test-token"}),
                patch.object(app, "request_json", return_value=[]) as request,
                patch.object(app, "save_app_options") as save,
            ):
                self.assertEqual(self.post(path), (200, {"ok": True}))
                self.assertTrue(app.SCAN_REQUESTED.is_set(), "Manual iCloud update must request a one-off overview scan")
                request.assert_called_once_with(
                    "http://supervisor/core/api/services/icloud/update",
                    method="POST",
                    headers={"Authorization": "Bearer private-test-token"},
                    payload={},
                    timeout=30,
                )
                save.assert_not_called()

    def test_failure_is_sanitized(self):
        for message in ("HTTP 404 missing service", "HTTP 500 private-test-token", "timeout"):
            with (
                patch.object(app, "core_headers", return_value={}),
                patch.object(app, "request_json", side_effect=app.AppError(message)),
            ):
                status, body = self.post("/api/location-update")
                self.assertEqual(status, 502)
                self.assertFalse(body["ok"])
                self.assertFalse(app.SCAN_REQUESTED.is_set())
                self.assertNotIn(message, json.dumps(body))

    def test_missing_token_is_sanitized(self):
        with (
            patch.object(app, "core_headers", side_effect=app.AppError("no token")),
            patch.object(app, "request_json") as request,
        ):
            self.assertEqual(self.post("/api/location-update")[0], 502)
            request.assert_not_called()

    def test_unknown_endpoint_does_not_refresh(self):
        with patch.object(app, "request_json") as request:
            self.assertEqual(self.post("/api/unknown")[0], 404)
            request.assert_not_called()

