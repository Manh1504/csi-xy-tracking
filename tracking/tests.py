import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.db import IntegrityError, OperationalError, transaction
from django.test import TestCase, override_settings

from .cameras.models import CameraFeed
from .models import CsiPacket, Position, WorkerState

EVENT = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=timezone.utc)
AUTH = {"Authorization": "Bearer test-token"}


@override_settings(API_TOKEN="test-token")
class TrackingTests(TestCase):
    @override_settings(TRACK_SESSION="run")
    def test_tracking_control_is_authenticated_idempotent_and_camera_independent(self):
        url = "/api/tracking?session=run&action=start"
        self.assertEqual(self.client.post(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=AUTH).status_code, 405)
        self.assertEqual(self.client.post("/api/tracking?session=other&action=start", headers=AUTH).status_code, 404)
        start = self.client.post(url, headers=AUTH).json()
        self.assertTrue(start["active"])
        self.assertEqual(start, self.client.post(url, headers=AUTH).json())
        self.position(source="cam1")
        stopped = self.client.post("/api/tracking?session=run&action=stop", headers=AUTH).json()
        self.assertFalse(stopped["active"])
        self.assertEqual(stopped["started_at"], start["started_at"])
        self.assertIsNotNone(stopped["stopped_at"])
        self.assertEqual(self.get("/api/positions/latest").json()["items"][0]["source"], "cam1")

    def test_dashboard_bundles_only_public_demo_assets(self):
        with closing(self.client.get("/")) as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'id="start"', response.content)
            self.assertNotIn(b'<footer', response.content)
        with closing(self.client.get("/dashboard/lofi.json")) as response:
            self.assertEqual(response.status_code, 200)
            sample = json.loads(b"".join(response.streaming_content))
            self.assertEqual(len(sample["frames"]), 130)
            self.assertTrue(all(len(frame) == 4 for frame in sample["frames"]))
        for asset in ("app.js", "style.css"):
            with closing(self.client.get(f"/dashboard/{asset}")) as response:
                self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/dashboard/settings.py").status_code, 404)
        self.assertEqual(self.client.get("/api/positions/latest?session=run").status_code, 401)

    @override_settings(TRACK_SESSION='<test "room">')
    def test_dashboard_renders_escaped_default_session(self):
        self.assertContains(self.client.get("/"), 'placeholder="&lt;test &quot;room&quot;&gt;"')

    def test_live_dashboard_places_player_before_positions(self):
        CameraFeed.objects.create(code="cam1", name="Test", player_url="http://127.0.0.1:8889/cam1/")
        response = self.client.get("/?mode=live")
        self.assertContains(response, 'data-player-url="http://127.0.0.1:8889/cam1/"')
        self.assertLess(response.content.index(b'id="camera-preview"'), response.content.index(b'id="camera-xy"'))
        self.assertLess(response.content.index(b'id="camera-xy"'), response.content.index(b'id="floor"'))
        self.assertNotContains(response, '<iframe')  # Only open the player when Live is selected.

    def test_live_dashboard_ignores_disabled_and_unassigned_feeds(self):
        for code in ("cam1", "cam2"):
            CameraFeed.objects.create(code=code, name="Test", player_url="http://127.0.0.1:8889/live/",
                                      enabled=code != "cam1")
        self.assertContains(self.client.get("/"), 'data-player-url=""')

    def get(self, path, **params):
        return self.client.get(path, {"session": "run", **params}, headers=AUTH)

    def position(self, **overrides):
        return Position.objects.create(**{
            "session": "run", "source": "camera", "event_at": EVENT,
            "x_m": 1.25, "y_m": 2.5, "valid": True, **overrides,
        })

    def packet(self, **overrides):
        return CsiPacket.objects.create(**{
            "session": "run", "received_at": EVENT, "peer": "192.0.2.1:1234",
            "node_id": 1, "payload": b"\x00\xa5\xff", "accepted": True, **overrides,
        })

    def test_health_needs_no_auth_and_hides_db_error(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        with patch("tracking.views.CsiPacket.objects.order_by", side_effect=OperationalError("secret")):
            response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})

    def test_data_endpoints_require_bearer_auth(self):
        for path in ("/api/status", "/api/positions", "/api/positions/latest", "/api/csi"):
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic test-token"}):
                with self.subTest(path=path, headers=headers):
                    response = self.client.get(path, {"session": "run"}, headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")
                    self.assertIn("no-store", response.headers["Cache-Control"])
            with override_settings(API_TOKEN=""):
                self.assertEqual(self.get(path).status_code, 401)

    def test_get_only(self):
        for path in ("/healthz", "/api/status", "/api/positions", "/api/positions/latest", "/api/csi"):
            with self.subTest(path=path):
                response = self.client.post(path, headers=AUTH)
                self.assertEqual(response.status_code, 405)
                self.assertEqual(response.headers["Allow"], "GET")

    def test_status_returns_one_session(self):
        WorkerState.objects.create(session="run", status="running", detail={"packets": 10})
        response = self.get("/api/status")
        self.assertEqual(response.status_code, 200)
        state = response.json()
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["session"], "run")
        self.assertEqual(state["detail"], {"packets": 10})
        self.assertIn("updated_at", state)
        self.assertEqual(self.get("/api/status", session="unknown").status_code, 404)

    def test_position_history_filters_and_pages_by_id(self):
        self.position(event_at=EVENT - timedelta(seconds=1))
        self.position(source="csi")
        self.position(session="other")
        final_time = EVENT + timedelta(seconds=1)
        first = self.position(event_at=final_time)
        second = self.position()
        self.position(event_at=EVENT + timedelta(seconds=2))
        filters = {"source": "camera", "from": EVENT.isoformat(), "to": final_time.isoformat(), "limit": 1}
        response = self.get("/api/positions", **filters)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["has_more"])
        self.assertEqual(data["items"][0]["id"], first.id)
        self.assertEqual(data["next_after_id"], first.id)

        data = self.get("/api/positions", after_id=data["next_after_id"], **filters).json()
        self.assertFalse(data["has_more"])
        self.assertEqual(data["items"][0]["event_at"], EVENT.isoformat())
        self.assertEqual(data["items"][0]["x_m"], 1.25)
        self.assertEqual(data["next_after_id"], second.id)
        self.assertEqual(self.get("/api/positions", after_id=second.id, **filters).json(), {
            "items": [], "next_after_id": second.id, "has_more": False,
        })

    def test_latest_keeps_invalid_newest_event_per_source(self):
        invalid = self.position(event_at=EVENT + timedelta(seconds=1), valid=False, x_m=None, y_m=None)
        self.position()  # Inserted later, but older by event time.
        csi = self.position(source="csi")
        self.position(session="other", event_at=EVENT + timedelta(seconds=2))
        rows = self.get("/api/positions/latest").json()["items"]
        self.assertEqual([row["id"] for row in rows], [invalid.id, csi.id])
        self.assertEqual([row["valid"] for row in rows], [False, True])
        self.assertIsNone(rows[0]["x_m"])
        with patch("tracking.views.MAX_LIMIT", 1):
            self.assertEqual(self.get("/api/positions/latest").status_code, 422)

    def test_csi_board_filter_cursor_and_payload_hex(self):
        first = self.packet()
        self.packet(node_id=2)
        unknown = self.packet(node_id=None, accepted=False)
        last = self.packet(payload=b"\xde\xad", accepted=False)
        self.packet(session="other")

        data = self.get("/api/csi", board=1, limit=1).json()
        self.assertEqual(data["next_after_id"], first.id)
        self.assertTrue(data["has_more"])
        self.assertEqual(data["items"][0]["payload_hex"], "00a5ff")
        self.assertNotIn("payload", data["items"][0])
        data = self.get("/api/csi", board=1, after_id=first.id).json()
        self.assertEqual([row["id"] for row in data["items"]], [last.id])
        self.assertFalse(data["items"][0]["accepted"])
        self.assertEqual(data["items"][0]["payload_hex"], "dead")
        rows = self.get("/api/csi").json()["items"]
        self.assertEqual([row["id"] for row in rows if row["node_id"] is None], [unknown.id])

    def test_invalid_query_parameters(self):
        for query in (
            {}, {"session": ""}, {"session": "\x00"}, {"session": "x" * 256},
            {"session": ["run", "other"]}, {"source": ""}, {"limit": "0"},
            {"limit": "501"}, {"after_id": "-1"}, {"after_id": str(2**63)},
            {"from": "not-a-date"}, {"from": "2026-01-01"},
            {"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
            {"unknown": 1},
        ):
            params = query if not query else {"session": "run", **query}
            with self.subTest(params=params):
                response = self.client.get("/api/positions", params, headers=AUTH)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.get("/api/csi", board="one").status_code, 400)

    def test_position_uniqueness_is_enforced_in_database(self):
        self.position()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.position(valid=False)
        self.position(source="csi")
        self.position(session="other")
        self.assertEqual(Position.objects.count(), 3)
