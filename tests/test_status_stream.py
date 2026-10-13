"""Event updates must avoid full scans and survive reconnects."""

import json
import threading
import types
import unittest
from unittest.mock import patch
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from aiohttp import WSMsgType

import test_companion as support

app = support.app


def state(entity_id, value="home", timestamp="2026-10-13T10:00:00+00:00", **attrs):
    return {"entity_id": entity_id, "state": value, "last_updated": timestamp, "attributes": attrs}


def event(entity_id, to_state):
    return {"variables": {"trigger": {"entity_id": entity_id, "to_state": to_state}}}


class StateStreamTests(unittest.TestCase):
    def setUp(self):
        app.STATES_CHANGED.clear()
        app.SCAN_REQUESTED.clear()
        self.addCleanup(app.STATES_CHANGED.clear)
        self.addCleanup(app.SCAN_REQUESTED.clear)
        self.stream = app.CoreStateStream()
        self.source = state("device_tracker.phone", latitude=52, longitude=13)
        self.target = state("sensor.phone_address", "Street", source_entity_id="device_tracker.phone")
        self.runtime = state(app.RUNTIME_ENTITY_ID, "loaded", trackers=[self.source["entity_id"]], sensors={self.source["entity_id"]: self.target["entity_id"]})

    def seed(self):
        with patch.object(app, "get_states", return_value=[self.source, self.target, self.runtime, state("light.unrelated")]):
            self.stream.refresh()

    def test_full_scan_retains_only_relevant_states(self):
        self.seed()
        self.assertNotIn("light.unrelated", self.stream.entity_ids)
        self.assertEqual(len(self.stream.snapshot()), 3)

    def test_live_update_and_removal_do_not_query_core(self):
        self.seed()
        moved = state(self.source["entity_id"], timestamp="2026-10-13T10:01:00+00:00", latitude=53, longitude=13)
        with patch.object(app, "request_json") as request:
            self.stream.apply_event(event(self.source["entity_id"], moved))
            app.refresh_overview(self.stream.snapshot(), set())
            self.assertEqual(app.STATUS["trackers"][self.source["entity_id"]]["latitude"], 53)
            self.assertTrue(app.STATES_CHANGED.is_set())
            self.stream.apply_event(event(self.source["entity_id"], None))
            self.assertNotIn(self.source["entity_id"], self.stream.states)
            request.assert_not_called()

    def test_queued_older_event_cannot_overwrite_new_scan(self):
        self.seed()
        self.stream.apply_event(event(self.source["entity_id"], state(self.source["entity_id"], timestamp="2026-10-13T09:00:00+00:00")))
        self.assertEqual(self.stream.states[self.source["entity_id"]], self.source)
        self.assertFalse(app.STATES_CHANGED.is_set())

    def test_queued_removal_cannot_delete_a_newer_recreated_state(self):
        self.seed()
        removal = event(self.source["entity_id"], None)
        removal["variables"]["trigger"]["from_state"] = state(self.source["entity_id"], timestamp="2026-10-13T09:00:00+00:00")
        self.stream.apply_event(removal)
        self.assertEqual(self.stream.states[self.source["entity_id"]], self.source)
        self.assertFalse(app.STATES_CHANGED.is_set())

    def test_unrelated_events_do_not_wake_overview(self):
        self.seed()
        self.stream.apply_event(event("light.unrelated", state("light.unrelated")))
        self.assertFalse(app.STATES_CHANGED.is_set())

    def test_new_companion_sensor_is_added_to_subscription(self):
        self.seed()
        runtime = state(app.RUNTIME_ENTITY_ID, "loaded", sensors={"device_tracker.new": "sensor.new_address"})
        self.stream.apply_event(event(app.RUNTIME_ENTITY_ID, runtime))
        self.assertIn("sensor.new_address", self.stream.entity_ids)
        self.assertIn("device_tracker.new", self.stream.entity_ids)
        self.assertTrue(app.SCAN_REQUESTED.is_set())

    def test_companion_version_change_requests_diagnostics_scan(self):
        self.seed()
        self.stream.apply_event(event(app.RUNTIME_ENTITY_ID, state(app.RUNTIME_ENTITY_ID, "loaded", version="1.0.1")))
        self.assertTrue(app.SCAN_REQUESTED.is_set())

    def test_new_registry_tracker_is_watched_before_its_first_state(self):
        self.seed()
        self.stream.apply_registry_event({"data": {"entity_id": "device_tracker.new", "action": "create"}})
        with patch.object(app, "get_states", return_value=[self.runtime]):
            self.stream.refresh()
        self.assertIn("device_tracker.new", self.stream.entity_ids)
        self.assertTrue(app.SCAN_REQUESTED.is_set())
        self.stream.apply_event(event("device_tracker.new", state("device_tracker.new", latitude=53)))
        self.assertIn("device_tracker.new", self.stream.states)

    def test_registry_removal_and_unrelated_entities(self):
        self.stream.apply_registry_event({"data": {"entity_id": "light.unrelated", "action": "create"}})
        self.assertFalse(app.SCAN_REQUESTED.is_set())
        self.stream.apply_registry_event({"data": {"entity_id": "device_tracker.new", "action": "create"}})
        self.stream.apply_registry_event({"data": {"entity_id": "device_tracker.new", "action": "remove"}})
        self.assertNotIn("device_tracker.new", self.stream.entity_ids)
        self.assertNotIn("device_tracker.new", self.stream.registry_trackers)

    def test_unchanged_control_does_not_post(self):
        options = {"extra_trackers": [], "geocoding_url": "https://example.test/reverse"}
        with patch.object(app, "set_state") as write:
            app.sync_control_state([], options, "")
            entity_id, value, attrs = write.call_args.args
            write.reset_mock()
            app.sync_control_state([state(entity_id, value, **attrs)], options, "")
            write.assert_not_called()
            app.sync_control_state([state(entity_id, value, **attrs)], {**options, "extra_trackers": ["device_tracker.new"]}, "")
            write.assert_called_once()


class FakeWebSocket:
    def __init__(self, messages):
        self.messages = iter(messages)
        self.sent = []
        self.closed = False

    async def receive_json(self, **kwargs):
        return next(self.messages)

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive(self, **kwargs):
        payload = next(self.messages, None)
        if payload is None:
            return types.SimpleNamespace(type=WSMsgType.CLOSE)
        return types.SimpleNamespace(type=WSMsgType.TEXT, data=json.dumps(payload))


class WebSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_auth_subscription_live_event_and_rescan_after_ack(self):
        stream = app.CoreStateStream()
        stream.entity_ids.add("device_tracker.phone")
        ws = FakeWebSocket([
            {"type": "auth_required"}, {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": True},
            {"id": 2, "type": "result", "success": True},
            {"id": 1, "type": "event", "event": event("device_tracker.phone", state("device_tracker.phone", latitude=53))},
        ])
        app.SCAN_REQUESTED.clear()
        with patch.object(app, "core_headers", return_value={"Authorization": "Bearer test-token"}):
            with self.assertRaises(app.AppError):
                await stream.listen(ws)
        self.assertEqual(ws.sent[0], {"type": "auth", "access_token": "test-token"})
        self.assertEqual(ws.sent[1]["type"], "subscribe_trigger")
        self.assertEqual(ws.sent[2], {"id": 2, "type": "subscribe_events", "event_type": "entity_registry_updated"})
        self.assertEqual(ws.sent[1]["trigger"]["entity_id"], sorted(stream.entity_ids))
        self.assertTrue(app.SCAN_REQUESTED.is_set())
        self.assertEqual(stream.states["device_tracker.phone"]["attributes"]["latitude"], 53)

    async def test_subscription_rejection_reconnects_instead_of_silent_stale_data(self):
        ws = FakeWebSocket([
            {"type": "auth_required"}, {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": False},
        ])
        with patch.object(app, "core_headers", return_value={"Authorization": "Bearer test-token"}):
            with self.assertRaisesRegex(app.AppError, "subscription rejected"):
                await app.CoreStateStream().listen(ws)

    async def test_new_subscription_is_acknowledged_before_old_one_is_removed(self):
        stream = app.CoreStateStream()
        ws = FakeWebSocket([
            {"type": "auth_required"}, {"type": "auth_ok"},
            {"id": 1, "type": "result", "success": True},
            {"id": 2, "type": "result", "success": True},
            {"id": 1, "type": "event", "event": event(app.RUNTIME_ENTITY_ID, state(app.RUNTIME_ENTITY_ID, "loaded", sensors={"device_tracker.new": "sensor.new"}))},
            {"id": 3, "type": "result", "success": True},
            {"id": 4, "type": "result", "success": True},
        ])
        with patch.object(app, "core_headers", return_value={"Authorization": "Bearer test-token"}):
            with self.assertRaises(app.AppError):
                await stream.listen(ws)
        self.assertEqual([message["type"] for message in ws.sent], ["auth", "subscribe_trigger", "subscribe_events", "subscribe_trigger", "unsubscribe_events"])
        self.assertIn("sensor.new", ws.sent[3]["trigger"]["entity_id"])
        self.assertEqual(ws.sent[4]["subscription"], 1)


class MainLoopTests(unittest.TestCase):
    def run_scenario(self, request_scan=False):
        now = 0
        waits = 0
        def wait(timeout):
            nonlocal now, waits
            self.assertIsNone(timeout, "Healthy state loop must have no polling deadline")
            waits += 1
            if waits == 1:
                now = 1  # A tracker event after one second.
                if request_scan:
                    app.SCAN_REQUESTED.set()
            elif waits == 2:
                now = 3600  # Even an hour later, events must use cached data.
            else:
                raise KeyboardInterrupt

        app.SCAN_REQUESTED.clear()
        with (
            patch.object(app, "start_ingress_server"),
            patch.object(app, "dismiss_legacy_restart_notification"),
            patch.object(app, "load_options", return_value={"extra_trackers": [], "geocoding_url": "https://example.test/reverse"}),
            patch.object(app, "get_ha_config", return_value={"state": "RUNNING"}) as config,
            patch.object(app, "ensure_supervisor_discovery", return_value=True),
            patch.object(app, "refresh_companion_diagnostics"),
            patch.object(app, "pending_companion_version", return_value=""),
            patch.object(app, "sync_control_state"),
            patch.object(app, "refresh_overview") as overview,
            patch.object(app.CoreStateStream, "start"),
            patch.object(app.CoreStateStream, "refresh", return_value=[]) as refresh,
            patch.object(app.CoreStateStream, "snapshot", return_value=[]) as snapshot,
            patch.object(app.time, "monotonic", side_effect=lambda: now),
            patch.object(app.STATES_CHANGED, "wait", side_effect=wait),
        ):
            with self.assertRaises(KeyboardInterrupt):
                app.main()
        self.assertEqual(config.call_count, 2 if request_scan else 1)
        self.assertEqual(refresh.call_count, 2 if request_scan else 1)
        self.assertEqual(snapshot.call_count, 1 if request_scan else 2)
        self.assertEqual(overview.call_count, 3)

    def test_elapsed_time_does_not_trigger_full_scans(self):
        self.run_scenario()

    def test_explicit_scan_request_is_applied_immediately(self):
        self.run_scenario(request_scan=True)

    def test_failed_discovery_retries_without_starting_idle_polling(self):
        app.SCAN_REQUESTED.clear()
        with (
            patch.object(app, "start_ingress_server"),
            patch.object(app, "dismiss_legacy_restart_notification"),
            patch.object(app, "get_ha_config", return_value={"state": "RUNNING"}),
            patch.object(app, "ensure_supervisor_discovery", return_value=False),
            patch.object(app.CoreStateStream, "start"),
            patch.object(app, "refresh_companion_diagnostics") as diagnostics,
            patch.object(app.STATES_CHANGED, "wait", side_effect=KeyboardInterrupt) as wait,
        ):
            with self.assertRaises(KeyboardInterrupt):
                app.main()
        wait.assert_called_once_with(app.CORE_RETRY_INTERVAL_SECONDS)
        self.assertTrue(app.SCAN_REQUESTED.is_set())
        diagnostics.assert_not_called()


class IngressStreamTests(unittest.TestCase):
    def test_initial_snapshot_changed_payload_and_tiny_unchanged_keepalive(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.IngressHandler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        connection = HTTPConnection(*server.server_address, timeout=2)
        self.addCleanup(connection.close)
        with (
            patch.object(app, "STATUS_HEARTBEAT_SECONDS", 0.05),
            patch.object(app, "status_snapshot", return_value={"trackers": {}, "error": None}) as snapshot,
            patch.object(app, "request_json") as upstream,
        ):
            connection.request("GET", "/ingress/session/api/events")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Type"), "text/event-stream; charset=utf-8")
            self.assertEqual(response.getheader("X-Accel-Buffering"), "no")
            initial = response.fp.readline()
            self.assertEqual(json.loads(initial.decode().removeprefix("data: ")), {"trackers": {}, "error": None})
            self.assertEqual(response.fp.readline(), b"\n")
            self.assertEqual(response.fp.readline(), b": keepalive\n")
            self.assertEqual(response.fp.readline(), b"\n")
            snapshot.return_value = {"trackers": {}, "error": "changed"}
            app.notify_status_changed()
            # A heartbeat can race the notification; skip comment-only frames.
            line = response.fp.readline()
            while line.startswith(b":"):
                response.fp.readline()
                line = response.fp.readline()
            self.assertEqual(json.loads(line.decode().removeprefix("data: "))["error"], "changed")
            upstream.assert_not_called()
            response.close()
