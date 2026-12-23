import importlib.util
import json
import threading
import time
from http.server import ThreadingHTTPServer
from unittest import TestCase, skipUnless
from urllib.error import HTTPError
from urllib.request import Request, urlopen


@skipUnless(importlib.util.find_spec("cv2"), "optional OpenCV dependency is not installed")
class CameraProducerTests(TestCase):
    def test_floor_projection_and_out_of_bounds(self):
        from .camera_producer import Calibration

        config = {"frame_size": [640, 480], "pixel_points": [[100, 100], [500, 100], [500, 400], [100, 400]],
                  "floor_points_m": [[0, 0], [4, 0], [4, 3], [0, 3]]}
        calibration = Calibration(config)
        for result, expected in zip(calibration.project((640, 480), (300, 250)), (2, 1.5)):
            self.assertAlmostEqual(result, expected)
        self.assertIsNone(calibration.project((640, 480), (5, 5)))
        self.assertIsNone(calibration.project((320, 240), (300, 150)))
        with self.assertRaises(ValueError):
            Calibration({**config, "floor_points_m": [[0, 0]] * 4})

    def test_http_positions_and_video_match_existing_worker_contract(self):
        from .camera_producer import Feed, handler

        feed, stop = Feed(), threading.Event()
        now = time.time_ns() // 1_000_000
        feed.publish(now, (1.2, 3.4))
        feed.publish(now + 1, None, b"frame")
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(feed, b"test", stop))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.addCleanup(stop.set)
        url = f"http://127.0.0.1:{server.server_port}"
        with self.assertRaises(HTTPError) as bad:
            urlopen(f"{url}/data", timeout=2)
        self.assertEqual(bad.exception.code, 401)
        bad.exception.close()
        with urlopen(Request(f"{url}/data?limit=1", headers={"Authorization": "Bearer test"}), timeout=2) as r:
            page = json.load(r)
        self.assertTrue(page["has_more"])
        from .worker import camera_data
        rows, cursor = camera_data(page, "test", 0)
        self.assertEqual((rows[0].x_m, rows[0].y_m, cursor), (1.2, 3.4, 1))
        rows, cursor = camera_data(feed.page(cursor, 1), "test", cursor)
        self.assertEqual((rows[0].valid, rows[0].x_m, cursor), (False, None, 2))
        with urlopen(f"{url}/video.mjpg", timeout=2) as r:
            self.assertEqual(r.readline(), b"--frame\r\n")
