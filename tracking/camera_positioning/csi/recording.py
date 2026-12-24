"""Session gate for UDP capture and inference."""

import base64
import json
import logging
import sqlite3
import threading
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from capture.csi_capture.frame import try_parse

from .boards import BoardStatus, usable_sample

LOG = logging.getLogger(__name__)
BATCH_PACKETS = 128
BATCH_RAW_BYTES = 96 * 1024  # Includes wire I/Q; leaves room for base64 and JSON metadata.
FLUSH_INTERVAL = .250
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 4096
STORE_TIMEOUT = 1.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    started_at_ms INTEGER NOT NULL,
    ended_at_ms INTEGER
);
CREATE TABLE IF NOT EXISTS packets (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    received_at_ns INTEGER NOT NULL,
    peer_ip TEXT NOT NULL,
    peer_port INTEGER NOT NULL,
    payload BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS packets_by_session ON packets(session_id, id);
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    timestamp_ms INTEGER NOT NULL,
    x_m REAL NOT NULL,
    y_m REAL NOT NULL
);
"""


def now_ms():
    return time.time_ns() // 1_000_000


class StoreError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class RemoteStore:
    def __init__(self, url, token):
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.query or parsed.fragment):
            raise ValueError("CSI_STORE_URL must be an HTTP(S) backend URL")
        self._url = url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self._opener = build_opener(ProxyHandler({}), NoRedirect())

    def _post(self, route, body):
        data = json.dumps(body, allow_nan=False, separators=(",", ":")).encode()
        if len(data) > MAX_REQUEST_BYTES:
            raise StoreError("CSI store request is too large")
        req = Request(self._url + "/internal/csi/" + route, data, self._headers, method="POST")
        try:
            with self._opener.open(req, timeout=STORE_TIMEOUT) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            exc.close()
            raise StoreError(f"CSI store {route} returned HTTP {exc.code}") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise StoreError("CSI store response is too large")
        return json.loads(raw)

    def start(self, started_at_ms):
        reply = self._post("start", {"started_at_ms": started_at_ms})
        if not isinstance(reply, dict) or type(reply.get("session_id")) is not int:
            raise StoreError("Invalid CSI store session response")
        return reply["session_id"]

    def batch(self, session_id, packets, predictions, ended_at_ms):
        def b64(raw):
            return base64.b64encode(raw).decode("ascii")

        rows = [[stamp, ip, port, b64(raw), board, None if iq is None else b64(iq)]
                for stamp, ip, port, raw, board, iq in packets]
        if self._post("batch", dict(session_id=session_id, packets=rows, predictions=predictions,
                                    ended_at_ms=ended_at_ms)) != {}:
            raise StoreError("Invalid CSI store batch response")

    def close(self):
        pass


class LocalStore:
    """Explicit standalone SQLite store; never selected by the service entry point."""

    def __init__(self, path):
        self._path = Path(path)
        self._db = None

    def start(self, started_at_ms):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self._path, timeout=.25, check_same_thread=False)
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(SCHEMA)
        with self._db:
            cursor = self._db.execute("INSERT INTO sessions(started_at_ms) VALUES (?)", (started_at_ms,))
        return cursor.lastrowid

    def batch(self, session_id, packets, predictions, ended_at_ms):
        with self._db:
            self._db.executemany(
                "INSERT INTO packets(session_id, received_at_ns, peer_ip, peer_port, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                ((session_id, *row[:4]) for row in packets))
            self._db.executemany(
                "INSERT INTO predictions(session_id, timestamp_ms, x_m, y_m) VALUES (?, ?, ?, ?)",
                ((session_id, p["timestamp_ms"], p["x_m"], p["y_m"]) for p in predictions))
            if ended_at_ms is not None:
                self._db.execute("UPDATE sessions SET ended_at_ms = ? WHERE id = ?",
                                 (ended_at_ms, session_id))

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None


STORE_ERRORS = (StoreError, OSError, HTTPException, ValueError, RecursionError, sqlite3.Error)


class SessionController:
    """Serialize UDP recording, inference, HTTP transitions and store writes."""

    def __init__(self, inference, db_path, probe_eligible=None):
        self._inference = inference
        self._store = LocalStore(db_path) if isinstance(db_path, (str, Path)) else db_path
        self._probe_eligible = probe_eligible
        self.boards = BoardStatus()
        self._lock = threading.Lock()
        self._active = False
        self._closed = False
        self._pending = []
        self._pending_bytes = 0
        self._predictions = []
        self._committed = 0
        self._session_id = self._started_at_ms = self._ended_at_ms = self._error = None

    def _recording(self):
        return {"active": self._active, "session_id": self._session_id,
                "packets": self._committed + len(self._pending),
                "started_at_ms": self._started_at_ms, "ended_at_ms": self._ended_at_ms,
                "error": self._error}

    def snapshot(self):
        with self._lock:
            result = (self._inference.snapshot() if self._active
                      else {"status": "idle", "samples": []})
            return {**result, "recording": self._recording()}

    def change(self, action):
        with self._lock:
            if action == "start":
                if self._closed:
                    return {**self._recording(), "error": "CSI service is shutting down"}
                if not self._active:
                    self._start()
            elif action == "stop":
                self._stop()
            else:
                raise ValueError("invalid recording action")
            return self._recording()

    def close(self):
        with self._lock:
            self._closed = True
            self._stop()

    def _start(self):
        self._session_id = self._started_at_ms = self._ended_at_ms = self._error = None
        self._committed = 0
        self._inference.reset()
        try:
            started = now_ms()
            self._session_id = self._store.start(started)
            self._started_at_ms = started
            self._started_monotonic = time.monotonic()
            self._next_flush = self._started_monotonic + FLUSH_INTERVAL
            self._active = True
        except STORE_ERRORS:
            self._fail()

    def _stop(self):
        if not self._active:
            return
        self._ended_at_ms = now_ms()
        if self._flush():
            self._release()

    def _release(self):
        self._active = False
        self._store.close()
        self._clear_batch()
        self._inference.reset()

    def _clear_batch(self):
        self._pending.clear()
        self._pending_bytes = 0
        self._predictions.clear()

    def _fail(self):
        # A timed-out write may already have committed. Do not retry it or send a final batch.
        LOG.exception("CSI recording failed (session=%s, unconfirmed packets=%d, predictions=%d)",
                      self._session_id, len(self._pending), len(self._predictions))
        self._error = "Could not persist CSI recording"
        if self._session_id is not None and self._ended_at_ms is None:
            self._ended_at_ms = now_ms()
        self._release()

    def _flush(self):
        try:
            self._store.batch(self._session_id, self._pending, self._predictions, self._ended_at_ms)
        except STORE_ERRORS:
            self._fail()
            return False
        self._committed += len(self._pending)
        self._clear_batch()
        self._next_flush = time.monotonic() + FLUSH_INTERVAL
        return True

    def ingest(self, payload, peer, now, received_at_ns):
        frame = try_parse(payload)
        sample = usable_sample(frame)
        if frame is not None:
            self.boards.observe(frame.node_id, sample is not None, now, received_at_ns, peer[0])
        with self._lock:
            # recvfrom may return before Start, while lock acquisition is delayed until after it.
            if self._active and now >= self._started_monotonic:
                board = None if frame is None else frame.node_id
                # Preserve ESP32 wire order [imag, real], without normalizing to LLTF tones.
                iq = None if frame is None else payload[-2 * frame.n_subcarriers:]
                size = len(payload) + (len(iq) if iq is not None else 0)
                if self._pending and self._pending_bytes + size > BATCH_RAW_BYTES and not self._flush():
                    return sample is not None
                self._pending.append((received_at_ns, peer[0], peer[1], payload, board, iq))
                self._pending_bytes += size
                if len(self._pending) < BATCH_PACKETS or self._flush():
                    return self._inference.ingest_sample(sample, now)
        return sample is not None if self._probe_eligible is None else self._probe_eligible(payload)

    def update(self, now):
        with self._lock:
            if not self._active or now < self._started_monotonic:
                return
            prediction = self._inference.update(now)
            if prediction is not None:
                self._predictions.append(prediction)
            if ((self._pending or self._predictions) and now >= self._next_flush
                    or len(self._predictions) >= BATCH_PACKETS):
                self._flush()
