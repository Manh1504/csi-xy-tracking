"""Optional, standalone single-person camera tracker and local video player."""

import argparse
from collections import deque
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import os
from pathlib import Path
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import cv2
import numpy as np


class Calibration:
    def __init__(self, config):
        self.size = tuple(config["frame_size"])
        self.pixels = np.asarray(config["pixel_points"], dtype=np.float32)
        floor = np.asarray(config["floor_points_m"], dtype=np.float32)
        if (len(self.size) != 2 or any(type(n) is not int or n <= 0 for n in self.size)
                or any(p.shape != (4, 2) or not np.isfinite(p).all()
                       or not cv2.isContourConvex(p) or abs(cv2.contourArea(p)) == 0
                       for p in (self.pixels, floor))
                or np.any(self.pixels < 0) or np.any(self.pixels >= self.size)):
            raise ValueError("Expected four ordered convex point pairs inside the calibrated frame")
        self.matrix = cv2.getPerspectiveTransform(self.pixels, floor)
        if not np.isfinite(self.matrix).all() or np.linalg.matrix_rank(self.matrix) != 3:
            raise ValueError("Degenerate calibration")

    def project(self, frame_size, foot):
        if frame_size != self.size or cv2.pointPolygonTest(self.pixels, foot, False) < 0:
            return None
        point = np.asarray([foot[0], foot[1], 1.0])
        x, y, w = self.matrix @ point
        if abs(w) < 1e-9 or not np.isfinite([x, y, w]).all():
            return None
        return float(x / w), float(y / w)


class Feed:
    def __init__(self):
        self.changed = threading.Condition()
        self.rows = deque(maxlen=1800)
        self.run_id = uuid4().hex
        self.jpeg = None

    def publish(self, stamp, xy, jpeg=None):
        with self.changed:
            last = self.rows[-1] if self.rows else {"sample_id": 0, "timestamp_ms": 0}
            if stamp <= last["timestamp_ms"]:
                return
            row = {"sample_id": last["sample_id"] + 1, "camera_id": "cam1", "timestamp_ms": stamp,
                   "valid": xy is not None}
            if xy is not None:
                row.update(x_m=xy[0], y_m=xy[1])
            self.rows.append(row)
            self.jpeg = (row["sample_id"], jpeg) if jpeg is not None else None
            self.changed.notify_all()

    def page(self, after, limit):
        with self.changed:
            matches = [row for row in self.rows if row["sample_id"] > after][:limit + 1]
        rows = matches[:limit]
        return {"run_id": self.run_id, "camera_id": "cam1", "coordinate_unit": "meter",
                "records": rows, "has_more": len(matches) > limit,
                "next_after_id": rows[-1]["sample_id"] if rows else after}


def capture(source, calibration, feed, stop):
    detector = cv2.HOGDescriptor()
    detector.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
    while not stop.is_set():
        camera = cv2.VideoCapture(source)
        try:
            while not stop.is_set() and camera.isOpened():
                ok, frame = camera.read()
                stamp = time.time_ns() // 1_000_000
                if not ok:
                    break
                h, w = frame.shape[:2]
                scale = min(1, 640 / w)
                small = cv2.resize(frame, (round(w * scale), round(h * scale))) if scale < 1 else frame
                boxes = []
                if small.shape[0] >= 128 and small.shape[1] >= 64:
                    boxes, _ = detector.detectMultiScale(small, winStride=(8, 8), padding=(8, 8))
                xy = None
                if len(boxes) == 1:
                    x, y, width, height = boxes[0]
                    feet = float((x + width / 2) * w / small.shape[1]), float((y + height) * h / small.shape[0])
                    if calibration is not None:
                        xy = calibration.project((w, h), feet)
                    cv2.rectangle(small, (x, y), (x + width, y + height), (70, 220, 90), 2)
                label = f"X {xy[0]:.2f} m  Y {xy[1]:.2f} m" if xy else "No valid position"
                if calibration is None:
                    label = "Preview only - uncalibrated"
                cv2.putText(small, label, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, .65, (70, 220, 90), 2)
                encoded, jpeg = cv2.imencode(".jpg", small)
                feed.publish(stamp, xy, jpeg.tobytes() if encoded else None)
        finally:
            camera.release()
        if not stop.is_set():
            feed.publish(time.time_ns() // 1_000_000, None)
            stop.wait(1)


def handler(feed, token, stop, preview_only=False):
    class Handler(BaseHTTPRequestHandler):
        def send_content(self, kind, body):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.connection.settimeout(5)
            request = urlsplit(self.path)
            if request.path == "/data":
                if preview_only:
                    self.send_error(404)
                    return
                if token and not compare_digest(self.headers.get("Authorization", "").encode(), b"Bearer " + token):
                    self.send_error(401)
                    return
                params = parse_qs(request.query)
                try:
                    after, limit = (int(params.get(k, [d])[0]) for k, d in (("after_id", 0), ("limit", 256)))
                    if after < 0 or not 1 <= limit <= 256:
                        raise ValueError
                except ValueError:
                    self.send_error(400)
                    return
                self.send_content("application/json", json.dumps(feed.page(after, limit)).encode())
                return
            if not ip_address(self.client_address[0]).is_loopback:
                self.send_error(404)
                return
            if request.path == "/":
                self.send_content("text/html; charset=utf-8", b'<!doctype html><meta charset=utf-8><title>cam1</title>'
                                  b'<body style="margin:0;background:#172033"><img src="/video.mjpg" '
                                  b'alt="cam1 live video" style="width:100vw;height:100vh;object-fit:contain">')
            elif request.path == "/video.mjpg":
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last = 0
                while not stop.is_set():
                    with feed.changed:
                        ready = feed.changed.wait_for(lambda: stop.is_set() or
                                                      (feed.jpeg and feed.jpeg[0] != last), timeout=10)
                        if not ready or stop.is_set():
                            break
                        last, jpeg = feed.jpeg
                    self.wfile.write(f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n".encode())
                    self.wfile.write(jpeg + b"\r\n")
            else:
                self.send_error(404)

        def handle(self):
            try:
                super().handle()
            except (ConnectionError, TimeoutError):
                pass

        def log_message(self, *_):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--calibration", type=Path)
    mode.add_argument("--preview-only", action="store_true", help="Show video without publishing positions")
    parser.add_argument("--device", type=int, default=0, help="Local camera device index")
    parser.add_argument("--bind", default="127.0.0.1", help="IPv4 address for HTTP")
    parser.add_argument("--port", type=int, default=28765)
    args = parser.parse_args()
    token = os.environ.get("CAMERA_PRODUCER_TOKEN", "").encode()
    try:
        socket.inet_pton(socket.AF_INET, args.bind)
    except OSError:
        parser.error("Expected an IPv4 address for --bind")
    if not ip_address(args.bind).is_loopback and not token:
        parser.error("CAMERA_PRODUCER_TOKEN is required for a non-loopback bind")
    calibration = None if args.preview_only else Calibration(json.loads(args.calibration.read_text(encoding="utf-8")))
    stop, feed = threading.Event(), Feed()
    with ThreadingHTTPServer((args.bind, args.port), handler(feed, token, stop, args.preview_only)) as server:
        source = os.environ.get("CAMERA_CAPTURE_URL") or args.device
        threading.Thread(target=capture, args=(source, calibration, feed, stop), daemon=True).start()
        print(f"cam1 player on http://127.0.0.1:{server.server_port}/ (loopback only)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    main()
