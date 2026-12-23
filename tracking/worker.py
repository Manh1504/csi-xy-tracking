"""Collect CSI and camera labels, and run a room-specific Wi-Fi model if configured."""

import json
import logging
import math
import os
import signal
import socket
import threading
import time
from collections import Counter, deque
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import numpy as np
from django.db import close_old_connections, transaction

from capture.csi_capture.frame import FrameError, lltf47, parse
from capture.csi_capture.pipeline import BOARDS, RATE, STEPS, window_features
from capture.csi_capture.receiver import Peers, PROBE_PAYLOAD

if __name__ == "__main__":
    import django

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tracking.settings")
    django.setup()

from tracking.models import CsiPacket, Position, TrackingControl, WorkerState


def flush_packets(session, started_at, packets):
    if not packets:
        return
    with transaction.atomic():
        control = TrackingControl.objects.select_for_update().filter(session=session).first()
        if control and control.started_at == started_at:
            eligible = [p for p in packets if p.received_at >= started_at and
                        (control.active or (control.stopped_at and p.received_at < control.stopped_at))]
            CsiPacket.objects.bulk_create(eligible, batch_size=256)
    packets.clear()


def save_wifi(session, started_at, event_at, **values):
    with transaction.atomic():
        if TrackingControl.objects.select_for_update().filter(
                session=session, active=True, started_at=started_at).first():
            Position.objects.get_or_create(session=session, source="wifi", event_at=event_at, defaults=values)

LOG = logging.getLogger(__name__)
FEATURE_VERSION = "lltf47-2board-amp-phase-detrended-v1"


def utc(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


class Streams:
    def __init__(self):
        self.rows = {board: deque(maxlen=512) for board in BOARDS}

    def ingest(self, payload, now):
        try:
            frame = parse(payload)
        except FrameError:
            return None, False
        board = frame.node_id
        if board not in self.rows or not frame.from_associated_ap:
            return board, False
        try:
            sample = lltf47(frame)
        except FrameError:
            return board, False
        rows = self.rows[board]
        if rows:
            when, previous = rows[-1]
            if sample.boot_id != previous.boot_id or now < when:
                rows.clear()
            elif (sample.capture_us <= previous.capture_us or
                  not 0 < (sample.sequence - previous.sequence) % (1 << 32) < (1 << 31)):
                return board, False
        rows.append((now, sample))
        return board, True

    def window(self, now, *, allow_different_aps=False):
        histories = []
        for rows in self.rows.values():
            if not rows or now - rows[-1][0] > .100 or rows[-1][0] > now:
                return None
            recent = [(t, s) for t, s in rows if now - t <= 1.2]
            counts = Counter(s.stream_key for _, s in recent)
            key = max(counts, key=counts.get)
            chosen = [(t, s) for t, s in recent if s.stream_key == key]
            if now - chosen[-1][0] > .100:
                return None
            histories.append(chosen)
        if not allow_different_aps and len({r[-1][1].transmitter for r in histories}) != 1:
            return None
        end = min(r[-1][0] for r in histories)
        grid = end - np.arange(STEPS - 1, -1, -1) / RATE
        amps, phases, masks = [], [], []
        for rows in histories:
            times = np.array([t for t, _ in rows])
            ids = np.searchsorted(times, grid, side="right") - 1
            safe = np.maximum(ids, 0)
            amp = np.stack([rows[i][1].amplitudes for i in safe]).astype(np.float32)
            phase = np.stack([rows[i][1].phases for i in safe]).astype(np.float32)
            valid = (ids >= 0) & (grid - times[safe] <= .050 + 1e-6) & ((amp > 0).sum(1) >= 2)
            if valid.mean() < .90 or not valid[-1]:
                return None
            amps.append(amp)
            phases.append(phase)
            masks.append(valid)
        x, _ = window_features(np.stack(amps), np.stack(phases), np.stack(masks))
        return end, np.ascontiguousarray(x.transpose(1, 0, 2)[None], dtype=np.float32)


def load_model(path):
    import onnxruntime as ort

    model = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    inputs, outputs = model.get_inputs(), model.get_outputs()
    if (len(inputs) != 1 or len(outputs) != 1 or inputs[0].type != "tensor(float)" or
            list(inputs[0].shape[1:]) != [6, STEPS, 47] or
            model.get_modelmeta().custom_metadata_map.get("feature_version") != FEATURE_VERSION):
        raise ValueError("Expected a calibrated two-board ONNX model matching the feature contract")

    def predict(x):
        result = np.asarray(model.run(None, {inputs[0].name: x})[0])
        if result.shape != (1, 2) or not np.isfinite(result).all():
            raise ValueError("Model must return one finite XY coordinate in meters")
        return map(float, result[0])

    predict.experimental = model.get_modelmeta().custom_metadata_map.get("experimental") == "lofi-smoke"
    return predict


def camera_page(data, session, after):
    rows = data["items"]
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("Invalid camera page size")
    positions = []
    for row in rows:
        if type(row["id"]) is not int or row["id"] <= after or row["source"] not in ("cam1", "cam2"):
            raise ValueError("Invalid camera ID or source")
        after = row["id"]
        if row["source"] != "cam1":
            continue
        stamp = float(row["timestamp_unix_s"])
        valid = row["valid"]
        if type(valid) is not bool or not math.isfinite(stamp) or not 946684800 <= stamp <= time.time() + 60:
            raise ValueError("Invalid camera status or timestamp")
        x, y = (float(row[k]) for k in ("x_m", "y_m")) if valid else (None, None)
        if valid and not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("Camera coordinates must be finite")
        positions.append(Position(session=session, source=row["source"], event_at=utc(stamp),
                                  valid=valid, x_m=x, y_m=y))
    return positions, after


def camera_latest(data, session):
    if data is None:
        return []
    if not isinstance(data, dict) or type(data.get("sample_id")) is not int or not data.get("camera_id"):
        raise ValueError("Invalid camera sample")
    if type(data.get("timestamp_ms")) is not int:
        raise ValueError("Expected camera capture time in milliseconds")
    rows, _ = camera_page({"items": [{"id": 1, "source": "cam1",
        "timestamp_unix_s": data["timestamp_ms"] / 1000,
        "valid": data.get("valid", True), "x_m": data.get("x_m"), "y_m": data.get("y_m")}]}, session, 0)
    return rows


def camera_data(page, session, after):
    records = page["records"]
    if (page.get("coordinate_unit") != "meter" or not isinstance(records, list)
            or len(records) > 256 or type(page.get("has_more")) is not bool):
        raise ValueError("Invalid camera data page")
    items = []
    for row in records:
        if type(row.get("timestamp_ms")) is not int:
            raise ValueError("Expected camera capture time in milliseconds")
        items.append({"id": row["sample_id"], "source": "cam1",
                      "timestamp_unix_s": row["timestamp_ms"] / 1000,
                      "valid": row.get("valid", True), "x_m": row.get("x_m"), "y_m": row.get("y_m")})
    positions, cursor = camera_page({"items": items}, session, after)
    if (type(page.get("next_after_id")) is not int or page["next_after_id"] != cursor
            or (page["has_more"] and cursor == after)):
        raise ValueError("Invalid camera data cursor")
    return positions, cursor


def poll_camera(url, token, session, stop, health, mode="paged"):
    after = 0
    run_id = None
    while not stop.is_set():
        try:
            close_old_connections()
            if mode == "latest":
                req = Request(url, headers={"X-API-Key": token} if token else {})
            else:
                params = {"after_id": after, "limit": 256}
                if mode == "paged":
                    params["session"] = session
                query = urlencode(params)
                req = Request(f"{url}?{query}", headers={"Authorization": f"Bearer {token}"} if token else {})
            with urlopen(req, timeout=3) as response:
                page = json.loads(response.read(262145))
            if mode == "latest":
                positions, new_after = camera_latest(page, session), after
                more = False
            elif mode == "data":
                current_run = page["run_id"]
                if not current_run:
                    raise ValueError("Missing camera run ID")
                if run_id is not None and run_id != current_run and after:
                    # Sample IDs can restart when the camera opens a new run.
                    run_id, after = current_run, 0
                    continue
                positions, new_after = camera_data(page, session, after)
                run_id = current_run
                more = page["has_more"]
            else:
                positions, new_after = camera_page(page, session, after)
                more = len(page["items"]) == 256
            if positions:
                Position.objects.bulk_create(positions, ignore_conflicts=True)
            after = new_after
            health["camera"] = "ok"
            stop.wait(.05 if more else .125)
        except HTTPError as exc:
            health["camera"] = "access_denied" if exc.code in (401, 403) else "poll_error"
            LOG.warning("Camera poll failed (HTTP %s)", exc.code)
            stop.wait(2)
        except Exception as exc:
            health["camera"] = "poll_error"
            LOG.warning("Camera poll failed (%s)", type(exc).__name__)
            stop.wait(2)
    close_old_connections()


def run():
    session = os.environ.get("TRACK_SESSION", "room-demo")
    if not 0 < len(session) <= 255:
        raise ValueError("Invalid TRACK_SESSION")
    port = int(os.environ.get("CSI_PORT", "5005"))
    allowed = set(os.environ.get("CSI_ALLOWED_IPS", "").split())
    path = os.environ.get("WIFI_MODEL_PATH", "")
    predict, model_status = None, "model_missing"
    if path:
        try:
            predict = load_model(path)
            model_status = "waiting_csi"
        except Exception:
            LOG.exception("Could not load the Wi-Fi model; continuing capture")
            model_status = "model_error"
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    health = {"camera": "disabled"}
    url = os.environ.get("CAMERA_API_URL", "")
    camera_mode = os.environ.get("CAMERA_API_MODE", "paged")
    if camera_mode not in ("paged", "latest", "data"):
        raise ValueError("CAMERA_API_MODE must be paged, latest or data")
    if url and (urlsplit(url).scheme not in ("http", "https") or urlsplit(url).query or urlsplit(url).fragment):
        raise ValueError("CAMERA_API_URL must be a base HTTP(S) endpoint with no query or fragment")
    camera = None
    streams, peers, packets = Streams(), Peers(), []
    accepted = {b: 0 for b in BOARDS}
    last_end = None
    started_at = None
    next_control = next_flush = next_probe = next_position = next_status = time.monotonic()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        sock.bind(("0.0.0.0", port))
        sock.settimeout(.01)
        if url:
            health["camera"] = "connecting"
            camera = threading.Thread(target=poll_camera, args=(url, os.environ.get("CAMERA_API_TOKEN", ""),
                                      session, stop, health, camera_mode), daemon=True)
            camera.start()
        try:
            while not stop.is_set():
                if time.monotonic() >= next_control:
                    ctrl = TrackingControl.objects.filter(session=session, active=True).first()
                    wanted = ctrl.started_at if ctrl else None
                    if wanted != started_at:
                        flush_packets(session, started_at, packets)
                        started_at = wanted
                        streams, peers = Streams(), Peers()
                        accepted = {b: 0 for b in BOARDS}
                        last_end = None
                        if predict:
                            model_status = "waiting_csi"
                        next_status = 0
                    next_control = time.monotonic() + .100
                try:
                    payload, peer = sock.recvfrom(65535)
                    if started_at and (not allowed or peer[0] in allowed):
                        now = time.time()
                        board, ok = streams.ingest(payload, now)
                        if ok:
                            peers.observe(peer, time.monotonic())
                            accepted[board] += 1
                        packets.append(CsiPacket(session=session, received_at=utc(now), node_id=board,
                                                 peer=f"{peer[0]}:{peer[1]}", payload=payload, accepted=ok))
                except (socket.timeout, ConnectionResetError):
                    pass
                mono = time.monotonic()
                if started_at and mono >= next_probe:
                    for peer in peers.recent(mono):
                        try:
                            sock.sendto(PROBE_PAYLOAD, peer)
                        except OSError:
                            pass
                    next_probe = mono + .010
                if mono >= next_flush or len(packets) >= 256:
                    flush_packets(session, started_at, packets)
                    next_flush = mono + .200
                if started_at and predict and mono >= next_position:
                    next_position = mono + .200
                    window = streams.window(time.time(), allow_different_aps=predict.experimental)
                    if window and (last_end is None or window[0] > last_end):
                        end, features = window
                        try:
                            x, y = predict(features)
                        except Exception:
                            LOG.exception("Wi-Fi inference failed; continuing capture")
                            predict, model_status = None, "model_error"
                            save_wifi(session, started_at, utc(end), valid=False, detail="model_error")
                        else:
                            save_wifi(session, started_at, utc(end), valid=True, x_m=x, y_m=y,
                                      detail="lofi-smoke" if predict.experimental else FEATURE_VERSION)
                            last_end, model_status = end, "experimental" if predict.experimental else "running"
                    elif not window and model_status in ("running", "experimental"):
                        save_wifi(session, started_at, utc(time.time()), valid=False, detail="insufficient_csi")
                        model_status = "waiting_csi"
                if mono >= next_status:
                    WorkerState.objects.update_or_create(session=session, defaults={"status": model_status if started_at else "idle",
                        "detail": {**health, "accepted_since_start": accepted}})
                    next_status = mono + 1
        finally:
            stop.set()
            flush_packets(session, started_at, packets)
            if camera:
                camera.join(timeout=4)
            WorkerState.objects.update_or_create(session=session, defaults={"status": "stopped"})


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
