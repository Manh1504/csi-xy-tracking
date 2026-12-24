"""SQLite persistence for CSI recording batches received by the backend."""

import base64
import binascii
from contextlib import closing, contextmanager
import ipaddress
import math
from pathlib import Path
import sqlite3
import threading
import time


_MAX_BATCH_ITEMS = 128
_PACKET_COLUMNS = (
    ("board_id", "INTEGER"),
    ("subcarrier_iq", "BLOB"),
    ("ingested_at_ns", "INTEGER"),
)


def _integer(value, field):
    if type(value) is not int or not -(1 << 63) <= value < (1 << 63):
        raise ValueError(f"{field} must be a signed 64-bit integer")
    return value


def _decode(value, field):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a base64 string")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(f"{field} must be a base64 string") from exc


def _coordinate(value, field):
    if type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError:
            pass
        else:
            if math.isfinite(number):
                return number
    raise ValueError(f"{field} must be a finite number")


def _packet(row):
    if not isinstance(row, list) or len(row) != 6:
        raise ValueError("each packet must be a six-element array")
    received_at_ns, peer_ip, peer_port, raw_b64, board_id, iq_b64 = row
    received_at_ns = _integer(received_at_ns, "received_at_ns")
    if not isinstance(peer_ip, str) or not peer_ip.isascii() or not peer_ip.isprintable():
        raise ValueError("peer_ip must be an IP address")
    ipaddress.ip_address(peer_ip)
    peer_port = _integer(peer_port, "peer_port")
    if not 0 <= peer_port <= 65535:
        raise ValueError("peer_port must be in 0..65535")
    payload = _decode(raw_b64, "raw_b64")
    if board_id is not None:
        board_id = _integer(board_id, "board_id")
    iq = None if iq_b64 is None else _decode(iq_b64, "iq_b64")
    if iq is not None and len(iq) % 2:
        raise ValueError("subcarrier I/Q must contain complete imag/real byte pairs")
    return received_at_ns, peer_ip, peer_port, payload, board_id, iq


def _prediction(row):
    if not isinstance(row, dict):
        raise ValueError("each prediction must be an object")
    return (
        _integer(row.get("timestamp_ms"), "timestamp_ms"),
        _coordinate(row.get("x_m"), "x_m"),
        _coordinate(row.get("y_m"), "y_m"),
    )


def _migrate(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY,
            started_at_ms INTEGER NOT NULL,
            ended_at_ms INTEGER
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS packets (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES sessions(id),
            received_at_ns INTEGER NOT NULL,
            peer_ip TEXT NOT NULL,
            peer_port INTEGER NOT NULL,
            payload BLOB NOT NULL
        )
    """)
    existing = {row[1].lower() for row in db.execute("PRAGMA table_info(packets)")}
    for column, sql_type in _PACKET_COLUMNS:
        if column not in existing:
            db.execute(f"ALTER TABLE packets ADD COLUMN {column} {sql_type}")
    db.execute("CREATE INDEX IF NOT EXISTS packets_by_session ON packets(session_id, id)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS predictions (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES sessions(id),
            timestamp_ms INTEGER NOT NULL,
            ingested_at_ns INTEGER NOT NULL,
            x_m REAL NOT NULL,
            y_m REAL NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS predictions_by_session ON predictions(session_id, id)")


class Store:
    def __init__(self, path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._ready = False

    @contextmanager
    def _transaction(self):
        with self._lock:
            if not self._ready:
                try:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise sqlite3.OperationalError(str(exc)) from exc
            with closing(sqlite3.connect(self._path, timeout=.25)) as db:
                db.execute("PRAGMA foreign_keys = ON")
                with db:
                    # Lock before reading the session state or schema, even across Store instances.
                    db.execute("BEGIN IMMEDIATE")
                    if not self._ready:
                        _migrate(db)
                    yield db
                self._ready = True

    def start(self, body):
        if not isinstance(body, dict):
            raise ValueError("start body must be an object")
        started_at_ms = _integer(body.get("started_at_ms"), "started_at_ms")
        with self._transaction() as db:
            session_id = db.execute(
                "INSERT INTO sessions(started_at_ms) VALUES (?)", (started_at_ms,)
            ).lastrowid
        return {"session_id": session_id}

    def batch(self, body):
        ingested_at_ns = time.time_ns()
        if not isinstance(body, dict):
            raise ValueError("batch body must be an object")
        session_id = _integer(body.get("session_id"), "session_id")
        packets = body.get("packets")
        predictions = body.get("predictions")
        for field, rows in (("packets", packets), ("predictions", predictions)):
            if not isinstance(rows, list) or len(rows) > _MAX_BATCH_ITEMS:
                raise ValueError(f"{field} must be an array of at most {_MAX_BATCH_ITEMS} items")
        if "ended_at_ms" not in body:
            raise ValueError("ended_at_ms is required (use null to keep the session open)")
        ended_at_ms = body["ended_at_ms"]
        if ended_at_ms is not None:
            ended_at_ms = _integer(ended_at_ms, "ended_at_ms")
        packet_rows = [_packet(row) for row in packets]
        prediction_rows = [_prediction(row) for row in predictions]

        with self._transaction() as db:
            session = db.execute("SELECT ended_at_ms FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if session is None:
                raise ValueError("unknown session_id")
            if session[0] is not None:
                raise ValueError("session has already ended")
            db.executemany(
                "INSERT INTO packets(session_id, received_at_ns, peer_ip, peer_port, payload, "
                "board_id, subcarrier_iq, ingested_at_ns) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ((session_id, *row, ingested_at_ns) for row in packet_rows),
            )
            db.executemany(
                "INSERT INTO predictions(session_id, timestamp_ms, x_m, y_m, ingested_at_ns) "
                "VALUES (?, ?, ?, ?, ?)",
                ((session_id, *row, ingested_at_ns) for row in prediction_rows),
            )
            if ended_at_ms is not None:
                db.execute("UPDATE sessions SET ended_at_ms = ? WHERE id = ?", (ended_at_ms, session_id))
        return {}
