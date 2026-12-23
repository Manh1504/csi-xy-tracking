import json
import struct
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
from django.test import TestCase
from django.utils import timezone

from tracking.models import CsiPacket, Position, TrackingControl
from tracking.worker import Streams, camera_page, flush_packets, poll_camera, save_wifi


def packet(board, seq):
    fixture = Path(__file__).resolve().parents[1] / "firmware/esp32-csi-node/tests/v2_frame.hex"
    head = bytearray(bytes.fromhex(fixture.read_text())[:96])
    head[4] = board
    head[34:40] = head[40:46]
    struct.pack_into("<H", head, 6, 64)
    struct.pack_into("<I", head, 12, seq)
    struct.pack_into("<Q", head, 56, seq * 10000)
    struct.pack_into("<H", head, 68, 128)
    return bytes(head) + bytes([1, 2] * 64)


class WorkerTest(TestCase):
    def test_camera_data_reads_next_page_using_bearer(self):
        stamp = int(time.time() * 1000) - 1000
        pages = [dict(run_id="camera-run", coordinate_unit="meter", has_more=more,
                      next_after_id=i, records=[dict(sample_id=i, timestamp_ms=stamp + i,
                                                    x_m=1., y_m=2.)])
                 for i, more in ((1, True), (2, False))]
        stop = MagicMock()
        stop.is_set.side_effect = [False, False, True]
        health = {}
        with patch("tracking.worker.urlopen") as fetch:
            fetch.return_value.__enter__.return_value.read.side_effect = [json.dumps(p).encode() for p in pages]
            poll_camera("http://camera.test/data", "test-key", "test", stop, health, "data")
        requests = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual([r.full_url for r in requests], ["http://camera.test/data?after_id=0&limit=256",
                                                         "http://camera.test/data?after_id=1&limit=256"])
        self.assertTrue(all(r.get_header("Authorization") == "Bearer test-key" for r in requests))
        self.assertEqual(Position.objects.filter(session="test", source="cam1").count(), 2)
        self.assertEqual(health["camera"], "ok")

    def test_latest_camera_uses_capture_time_and_deduplicates(self):
        stamp = int(time.time() * 1000) - 1000
        body = {"sample_id": 137, "camera_id": "usb01", "timestamp_ms": stamp,
                "recorded_at_ms": stamp + 43, "x_m": .975, "y_m": 2.547}
        stop = MagicMock()
        stop.is_set.side_effect = [False, False, True]
        health = {}
        with patch("tracking.worker.urlopen") as fetch:
            fetch.return_value.__enter__.return_value.read.return_value = json.dumps(body).encode()
            poll_camera("http://camera.test/tracking", "test-key", "test", stop, health, "latest")
        request = fetch.call_args.args[0]
        self.assertEqual(request.full_url, "http://camera.test/tracking")
        self.assertEqual(request.get_header("X-api-key"), "test-key")
        position = Position.objects.get(session="test", source="cam1")
        self.assertEqual(position.event_at.timestamp(), stamp / 1000)
        self.assertEqual(position.x_m, .975)
        self.assertEqual(health["camera"], "ok")

    def test_stop_keeps_packets_before_cutoff_but_prevents_new_writes(self):
        start = timezone.now()
        stop = start + timedelta(seconds=1)
        TrackingControl.objects.create(session="test", active=False, started_at=start, stopped_at=stop)
        packets = [CsiPacket(session="test", received_at=t, peer="test", node_id=1,
                             payload=b"bytes", accepted=True) for t in (start, stop)]
        flush_packets("test", start, packets)
        save_wifi("test", start, stop, valid=True, x_m=1., y_m=2.)
        self.assertEqual(CsiPacket.objects.count(), 1)
        self.assertFalse(Position.objects.exists())
        self.assertEqual(packets, [])

    def test_two_boards_build_model_input_and_ignore_stale_data(self):
        streams = Streams()
        self.assertIsNone(streams.window(1))
        for i in range(1, 103):
            for board in (1, 2):
                self.assertEqual(streams.ingest(packet(board, i), i / 100), (board, True))
        end, x = streams.window(1.02)
        self.assertEqual(end, 1.02)
        self.assertEqual(x.shape, (1, 6, 100, 47))
        self.assertTrue(np.isfinite(x).all())
        self.assertIsNone(streams.window(1.3))
        self.assertEqual(streams.ingest(packet(1, 102), 1.03), (1, False))

    def test_different_aps_only_with_explicit_window_override(self):
        streams = Streams()
        for i in range(1, 103):
            streams.ingest(packet(1, i), i / 100)
            second = bytearray(packet(2, i))
            second[39] ^= 1
            second[45] ^= 1
            self.assertEqual(streams.ingest(bytes(second), i / 100), (2, True))
        self.assertIsNone(streams.window(1.02))
        self.assertIsNotNone(streams.window(1.02, allow_different_aps=True))

    def test_camera_cursor_and_loss_marker(self):
        stamp = time.time()
        page = {"items": [{"id": 1, "source": "cam1", "timestamp_unix_s": stamp,
                           "valid": True, "x_m": 1.1, "y_m": 2.3},
                          {"id": 2, "source": "cam2", "timestamp_unix_s": stamp, "valid": True,
                           "x_m": 3.0, "y_m": 3.0},
                          {"id": 3, "source": "cam1", "timestamp_unix_s": stamp + .1, "valid": False}]}
        rows, cursor = camera_page(page, "test", 0)
        self.assertEqual(cursor, 3)
        Position.objects.bulk_create(rows)
        self.assertEqual(Position.objects.count(), 2)
        self.assertEqual(Position.objects.get(source="cam1", valid=True).x_m, 1.1)
        self.assertIsNone(Position.objects.get(source="cam1", valid=False).x_m)
        self.assertFalse(Position.objects.filter(source="cam2").exists())
        with self.assertRaises(ValueError):
            camera_page(page, "test", 1)
