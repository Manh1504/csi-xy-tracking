"""Receive ESP32 CSI, with session-scoped recording and calibrated positions."""

import logging
import os
import signal
import socket
import threading
import time
from collections import Counter, deque
from pathlib import Path

import numpy as np

from capture.csi_capture.frame import try_parse
from capture.csi_capture.pipeline import BOARDS, RATE, STEPS, STRIDE, window_features
from capture.csi_capture.receiver import Peers, PROBE_PAYLOAD
from shared.http import BadRequest, Handler, Server, authorized, token_file

from .boards import usable_sample
from .recording import RemoteStore, SessionController

LOG = logging.getLogger(__name__)
FEATURE_VERSION = "lltf47-2board-amp-phase-detrended-v1"
SIGNAL_MAX_AGE = .100
PROBE_INTERVAL = .010
WINDOW_INTERVAL = .050
INFERENCE_INTERVAL = STRIDE / RATE
ESTIMATE_MAX_AGE = INFERENCE_INTERVAL + 2 * SIGNAL_MAX_AGE
HISTORY_AGE = 1.0
HISTORY_LIMIT = 5


def decode_sample(payload):
    return usable_sample(try_parse(payload))


class Streams:
    """Bounded LLTF histories in board order, using host monotonic receive time."""

    def __init__(self):
        self.rows = {board: deque(maxlen=512) for board in BOARDS}

    def ingest(self, payload, now):
        return self.ingest_sample(decode_sample(payload), now)

    def ingest_sample(self, sample, now):
        if sample is None:
            return False
        rows = self.rows[sample.node_id]
        if rows:
            when, previous = rows[-1]
            if sample.boot_id != previous.boot_id or now < when:
                rows.clear()
            elif (sample.capture_us <= previous.capture_us or
                  not 0 < (sample.sequence - previous.sequence) % (1 << 32) < (1 << 31)):
                return False
        rows.append((now, sample))
        return True

    def window(self, now):
        histories = []
        for rows in self.rows.values():
            if not rows or not 0 <= now - rows[-1][0] <= SIGNAL_MAX_AGE:
                return None
            recent = [(t, s) for t, s in rows if now - t <= 1.2]
            key = Counter(s.stream_key for _, s in recent).most_common(1)[0][0]
            chosen = [(t, s) for t, s in recent if s.stream_key == key]
            if now - chosen[-1][0] > SIGNAL_MAX_AGE:
                return None
            histories.append(chosen)
        if len({rows[-1][1].transmitter for rows in histories}) != 1:
            return None

        end = min(rows[-1][0] for rows in histories)
        grid = end - np.arange(STEPS - 1, -1, -1) / RATE
        amps, phases, masks = [], [], []
        for rows in histories:
            times = np.array([t for t, _ in rows])
            ids = np.searchsorted(times, grid, side="right") - 1
            safe = np.maximum(ids, 0)
            amp = np.stack([rows[i][1].amplitudes for i in safe]).astype(np.float32)
            valid = (ids >= 0) & (grid - times[safe] <= .050 + 1e-6) & ((amp > 0).sum(1) >= 2)
            if valid.mean() < .90 or not valid[-1]:
                return None
            amps.append(amp)
            phases.append(np.stack([rows[i][1].phases for i in safe]).astype(np.float32))
            masks.append(valid)
        return end, np.stack(amps), np.stack(phases), np.stack(masks)


def load_model(path):
    import onnxruntime as ort

    model = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    inputs, outputs = model.get_inputs(), model.get_outputs()
    metadata = model.get_modelmeta().custom_metadata_map
    if "experimental" in metadata:
        raise ValueError("Experimental CSI models are not supported")
    if (len(inputs) != 1 or len(outputs) != 1 or inputs[0].type != "tensor(float)" or
            not inputs[0].shape or list(inputs[0].shape[1:]) != [6, STEPS, 47] or
            (isinstance(inputs[0].shape[0], int) and inputs[0].shape[0] != 1) or
            metadata.get("feature_version") != FEATURE_VERSION):
        raise ValueError("Expected a calibrated two-board ONNX model matching the feature contract")

    def predict(features):
        result = np.asarray(model.run(None, {inputs[0].name: features})[0])
        if result.shape != (1, 2) or result.dtype.kind not in "fiu" or not np.isfinite(result).all():
            raise ValueError("Model must return one finite XY coordinate in meters")
        return tuple(map(float, result[0]))

    return predict


class Inference:
    """One UDP writer; HTTP readers only access the locked snapshot state."""

    def __init__(self, path):
        self.streams = Streams()
        self.predict = None
        self.status = "model_missing"
        self.samples = deque(maxlen=HISTORY_LIMIT)
        self.lock = threading.Lock()
        self.signal_until = self.next_inference = float("-inf")
        self.last_end = float("-inf")
        if path:
            try:
                Path(path).stat()
            except FileNotFoundError:
                return
            except OSError:
                self.status = "model_error"
                LOG.exception("Could not access the CSI model")
                return
            try:
                self.predict = load_model(path)
                self.status = "waiting_csi"
            except Exception:
                self.status = "model_error"
                LOG.exception("Could not load the CSI model; continuing to receive CSI")

    def ingest(self, payload, _peer, now, _received_at_ns):
        return self.streams.ingest(payload, now)

    def ingest_sample(self, sample, now):
        return self.streams.ingest_sample(sample, now)

    def reset(self):
        """Reset session history; callers must serialize this with UDP ingest and update."""
        with self.lock:
            self.streams = Streams()
            self.samples.clear()
            self.signal_until = self.next_inference = self.last_end = float("-inf")
            if self.predict is not None:
                self.status = "waiting_csi"

    def update(self, now):
        if self.predict is None:
            return
        window = self.streams.window(now)
        if window is None:
            with self.lock:
                self.signal_until = float("-inf")
                self.samples.clear()
                self.status = "waiting_csi"
            return

        end, amp, phase, valid = window
        with self.lock:
            self._expire(now)
            self.signal_until = end + SIGNAL_MAX_AGE
        if now < self.next_inference or end <= self.last_end:
            return
        self.next_inference = now + INFERENCE_INTERVAL
        self.last_end = end
        timestamp_ms = int((time.time() - (time.monotonic() - end)) * 1000)
        try:
            features, _ = window_features(amp, phase, valid)
            tensor = np.ascontiguousarray(features.transpose(1, 0, 2)[None], dtype=np.float32)
            x, y = self.predict(tensor)
        except Exception:
            LOG.exception("CSI inference failed; continuing to receive CSI")
            self.predict = None
            with self.lock:
                self.samples.clear()
                self.status = "model_error"
            return

        with self.lock:
            finished = time.monotonic()
            self._expire(finished)
            if finished > self.signal_until:
                return
            if self.samples and timestamp_ms <= self.samples[-1][1]["timestamp_ms"]:
                self.samples.clear()  # Wall clock stepped backward; do not mix time bases.
            sample = {"timestamp_ms": timestamp_ms, "x_m": x, "y_m": y}
            self.samples.append((end, sample))
            self.status = "running"
            return sample

    def _expire(self, now):
        if self.status != "running":
            return
        if now > self.signal_until or now - self.samples[-1][0] > ESTIMATE_MAX_AGE:
            self.samples.clear()
            self.status = "waiting_csi"
        while self.samples and now - self.samples[0][0] > HISTORY_AGE:
            self.samples.popleft()

    def snapshot(self):
        with self.lock:
            self._expire(time.monotonic())
            return {"status": self.status, "samples": [sample for _, sample in self.samples]}


def handler_for(state, token):
    class CSIHandler(Handler):
        def do_GET(self):
            if not authorized(self, token):
                return self.json(401, {"error": "unauthorized"})
            path = self.route().path
            if path == "/boards":
                return self.json(200, state.boards.snapshot())
            if path != "/latest":
                return self.json(404, {"error": "not_found"})
            payload = state.snapshot()
            recording = payload.get("recording")
            if recording is not None and recording["error"] is not None:
                return self.json(503, {"error": "recording_failed", "recording": recording})
            return self.json(200, payload)

        def do_POST(self):
            if not authorized(self, token):
                return self.json(401, {"error": "unauthorized"})
            if self.route().path != "/recording":
                return self.json(404, {"error": "not_found"})
            try:
                body = self.read_json()
            except (BadRequest, RecursionError):
                return self.json(400, {"error": "invalid_json"})
            if not isinstance(body, dict) or body.keys() != {"action"} or body["action"] not in ("start", "stop"):
                return self.json(400, {"error": "invalid_action"})
            recording = state.change(body["action"])
            if recording["error"] is not None:
                return self.json(503, {"error": "recording_failed", "recording": recording})
            return self.json(200, {"recording": recording})

    return CSIHandler


def receive(sock, state, allowed, stop):
    peers = Peers()
    next_probe = next_window = time.monotonic()
    while not stop.is_set():
        try:
            payload, peer = sock.recvfrom(65535)
            now = time.monotonic()
            received_at_ns = time.time_ns()
            if not allowed or peer[0] in allowed:
                if state.ingest(payload, peer, now, received_at_ns):
                    peers.observe(peer, now)
        except (socket.timeout, ConnectionResetError):
            pass
        now = time.monotonic()
        if now >= next_probe:
            for peer in peers.recent(now):
                try:
                    sock.sendto(PROBE_PAYLOAD, peer)
                except OSError:
                    pass
            next_probe = now + PROBE_INTERVAL
        if now >= next_window:
            state.update(now)
            next_window = now + WINDOW_INTERVAL


def main():
    logging.basicConfig(level=logging.INFO)
    token = token_file(os.environ["AI_TOKEN_FILE"])
    store = RemoteStore(os.environ["CSI_STORE_URL"], token)
    udp_address = (os.getenv("CSI_BIND", "0.0.0.0"), int(os.getenv("CSI_PORT", "5005")))
    http_address = (os.getenv("CSI_HTTP_BIND", "127.0.0.1"), int(os.getenv("CSI_HTTP_PORT", "8002")))
    allowed = set(os.getenv("CSI_ALLOWED_IPS", "").replace(",", " ").split())
    state = SessionController(Inference(os.getenv("CSI_MODEL_PATH")), store)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        sock.bind(udp_address)
        if hasattr(socket, "SIO_UDP_CONNRESET"):
            sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        sock.settimeout(PROBE_INTERVAL)
        with Server(http_address, handler_for(state, token)) as server:
            http = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .1})
            http.start()
            try:
                LOG.info("CSI UDP listening on %s; HTTP on %s", sock.getsockname(), server.server_address)
                receive(sock, state, allowed, stop)
            finally:
                state.close()
                server.shutdown()
                http.join()


if __name__ == "__main__":
    main()
