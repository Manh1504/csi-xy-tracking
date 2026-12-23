"""Session gate for UDP capture and inference."""

import logging
import sqlite3
import threading
import time
from pathlib import Path

LOG = logging.getLogger(__name__)
DEFAULT_DB_PATH = "results/csi.sqlite3"
BATCH_PACKETS = 128
FLUSH_INTERVAL = .250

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
"""


def now_ms():
    return time.time_ns() // 1_000_000


class SessionController:
    """Serialize UDP, inference, HTTP transitions and SQLite on one lock."""

    def __init__(self, inference, db_path, probe_eligible):
        self._inference = inference
        self._path = Path(db_path)
        self._probe_eligible = probe_eligible
        self._lock = threading.Lock()
        self._db = None
        self._closed = False
        self._pending = []
        self._committed = 0
        self._session_id = self._started_at_ms = self._ended_at_ms = self._error = None

    def _recording(self):
        return {"active": self._db is not None, "session_id": self._session_id,
                "packets": self._committed + len(self._pending),
                "started_at_ms": self._started_at_ms, "ended_at_ms": self._ended_at_ms,
                "error": self._error}

    def snapshot(self):
        with self._lock:
            result = (self._inference.snapshot() if self._db is not None
                      else {"status": "idle", "samples": []})
            return {**result, "recording": self._recording()}

    def change(self, action):
        with self._lock:
            if action == "start":
                if self._closed:
                    return {**self._recording(), "error": "CSI service is shutting down"}
                if self._db is None:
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
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self._path, timeout=.25, check_same_thread=False)
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.executescript(SCHEMA)
            started = now_ms()
            with self._db:
                cursor = self._db.execute("INSERT INTO sessions(started_at_ms) VALUES (?)", (started,))
            self._session_id, self._started_at_ms = cursor.lastrowid, started
            self._started_monotonic = time.monotonic()
            self._next_flush = self._started_monotonic + FLUSH_INTERVAL
        except (OSError, sqlite3.Error):
            self._fail()

    def _stop(self):
        if self._db is None:
            return
        self._ended_at_ms = now_ms()
        if self._flush(ending=True):
            self._release()

    def _release(self):
        if self._db is not None:
            self._db.close()
            self._db = None
        self._pending.clear()
        self._inference.reset()

    def _fail(self):
        LOG.exception("CSI recording failed")
        self._error = "Could not persist CSI recording"
        if self._session_id is not None and self._ended_at_ms is None:
            self._ended_at_ms = now_ms()
        self._release()

    def _flush(self, *, ending=False):
        try:
            with self._db:
                if self._pending:
                    self._db.executemany(
                        "INSERT INTO packets(session_id, received_at_ns, peer_ip, peer_port, payload) "
                        "VALUES (?, ?, ?, ?, ?)", self._pending)
                if ending:
                    self._db.execute("UPDATE sessions SET ended_at_ms = ? WHERE id = ?",
                                     (self._ended_at_ms, self._session_id))
        except sqlite3.Error:
            self._fail()
            return False
        self._committed += len(self._pending)
        self._pending.clear()
        self._next_flush = time.monotonic() + FLUSH_INTERVAL
        return True

    def ingest(self, payload, peer, now, received_at_ns):
        with self._lock:
            # recvfrom may return before Start, while lock acquisition is delayed until after it.
            if self._db is not None and now >= self._started_monotonic:
                self._pending.append((self._session_id, received_at_ns, peer[0], peer[1], payload))
                if len(self._pending) < BATCH_PACKETS or self._flush():
                    return self._inference.ingest(payload, peer, now, received_at_ns)
        return self._probe_eligible(payload)

    def update(self, now):
        with self._lock:
            if self._db is None or now < self._started_monotonic:
                return
            if self._pending and now >= self._next_flush and not self._flush():
                return
            self._inference.update(now)
