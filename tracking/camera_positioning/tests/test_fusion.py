import json
import threading
import unittest
from urllib.request import urlopen

from backend.fusion import combine
from backend.service import handler_for as backend_handler
from csi.service import handler_for as csi_handler
from shared.http import Handler, Server, authorized, now_ms


def position(ts, x, y):
    return dict(timestamp_ms=ts, x_m=x, y_m=y)


def view(ts):
    return dict(status="running", calibration={"width_m": 4, "depth_m": 3},
                detected_people=1, timestamp_ms=ts, frame_id=42, image_jpeg="dGVzdA==",
                records=[dict(position(ts, 1, 2), track_id=3, frame_id=42)])


class FusionTests(unittest.TestCase):
    def test_nearest_at_150_ms_not_the_latest(self):
        result = combine(view(1000), dict(status="running", samples=[position(850, 3, 2), position(1151, 4, 3)]),
                         1200, True)
        self.assertEqual(result["csi"]["position"], position(1151, 4, 3))
        self.assertEqual(result["fusion"]["position"], position(1000, 2, 2))
        self.assertEqual((result["fusion"]["delta_ms"], result["fusion"]["distance_m"]), (150, 2))

    def test_suppresses_invalid_fusion(self):
        def run(camera=None, sample=None, shared=True, now=1200):
            return combine(view(1000) if camera is None else camera,
                           dict(status="running", samples=[sample or position(1000, 2, 2)]), now, shared)

        for result, status in ((run(shared=False), "frame_unconfirmed"),
                               (run(camera=dict(view(1000), detected_people=2)), "camera_ambiguous"),
                               (run(sample=position(1151, 2, 2)), "out_of_sync"),
                               (run(sample=position(1000, 5, 2)), "out_of_bounds"),
                               (run(now=2100), "csi_unavailable")):
            self.assertEqual(result["fusion"]["status"], status)
            self.assertIsNone(result["fusion"]["position"])
        self.assertEqual(run(now=3000)["image_jpeg"], None)

    def test_combined_round_trip_and_independent_csi(self):
        token = "x" * 64
        stamp = now_ms()
        camera_lost = threading.Event()

        class Camera(Handler):
            def do_GET(self):
                if not authorized(self, token):
                    return self.json(401, {})
                if camera_lost.is_set():
                    return self.json(503, {})
                self.json(200, view(stamp))

        class CSI:
            def snapshot(self):
                return dict(status="running", samples=[position(stamp, 3, 2)])

        def start(handler):
            server = Server(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(thread.join, 1)
            self.addCleanup(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}"

        ai_url = start(Camera)
        csi_url = start(csi_handler(CSI(), token))
        backend = start(backend_handler(ai_url, token, csi_url, True))

        def request():
            with urlopen(backend + "/combined?after_frame_id=-1", timeout=3) as response:
                return json.load(response)

        result = request()
        self.assertEqual(result["records"][0]["frame_id"], result["frame_id"])
        self.assertEqual(result["image_jpeg"], "dGVzdA==")
        self.assertEqual(result["fusion"]["status"], "merged")
        camera_lost.set()
        result = request()
        self.assertEqual((result["status"], result["records"]), ("camera_unavailable", []))
        self.assertEqual(result["csi"]["position"], position(stamp, 3, 2))
        self.assertIsNone(result["fusion"]["position"])
