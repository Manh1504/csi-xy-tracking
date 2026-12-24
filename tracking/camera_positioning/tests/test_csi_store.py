from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

import pytest

from backend.csi_store import Store


def batch(session_id, **changes):
    return {
        "session_id": session_id,
        "packets": [[123, "127.0.0.1", 65535, "AHJhdyE=", 5, "/4A="]],
        "predictions": [{"timestamp_ms": 10, "x_m": 0.25, "y_m": -2}],
        "ended_at_ms": None,
        **changes,
    }


def test_migrates_and_keeps_raw_packet_and_window_times(tmp_path, monkeypatch):
    path = tmp_path / "csi.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE sessions (id INTEGER PRIMARY KEY, started_at_ms INTEGER NOT NULL,
                                   ended_at_ms INTEGER);
            CREATE TABLE packets (id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES sessions(id),
                                  received_at_ns INTEGER NOT NULL, peer_ip TEXT NOT NULL,
                                  peer_port INTEGER NOT NULL, payload BLOB NOT NULL);
            INSERT INTO sessions VALUES (21, 1, 2);
            INSERT INTO packets VALUES (34, 21, 123, '127.0.0.1', 1000, X'6C6567616379');
        """)

    monkeypatch.setattr("backend.csi_store.time.time_ns", lambda: 9_000_000_000)
    store = Store(path)
    session_id = store.start({"started_at_ms": 3})["session_id"]
    assert session_id == 22
    body = batch(session_id, ended_at_ms=11)
    body["packets"].append([456, "::1", 0, "", None, None])
    assert store.batch(body) == {}
    with pytest.raises(ValueError, match="already ended"):
        Store(path).batch(batch(session_id))

    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM sessions ORDER BY id").fetchall() == [(21, 1, 2), (22, 3, 11)]
        assert db.execute("""
            SELECT id, session_id, received_at_ns, peer_ip, peer_port, payload,
                   board_id, subcarrier_iq, ingested_at_ns FROM packets ORDER BY id
        """).fetchall() == [
            (34, 21, 123, "127.0.0.1", 1000, b"legacy", None, None, None),
            (35, 22, 123, "127.0.0.1", 65535, b"\0raw!", 5, b"\xff\x80", 9_000_000_000),
            (36, 22, 456, "::1", 0, b"", None, None, 9_000_000_000),
        ]
        assert db.execute("""
            SELECT session_id, timestamp_ms, ingested_at_ns, x_m, y_m FROM predictions
        """).fetchall() == [(22, 10, 9_000_000_000, 0.25, -2.0)]


def test_rolls_back_on_storage_error(tmp_path):
    path = tmp_path / "results" / "csi.sqlite3"
    store = Store(path)
    session_id = store.start({"started_at_ms": 3})["session_id"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_prediction BEFORE INSERT ON predictions
            BEGIN SELECT RAISE(ABORT, 'test failure'); END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="test failure"):
        store.batch(batch(session_id, ended_at_ms=12))

    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM packets").fetchall() == []
        assert db.execute("SELECT * FROM predictions").fetchall() == []
        assert db.execute("SELECT ended_at_ms FROM sessions").fetchone() == (None,)
    assert store.batch(batch(session_id, packets=[], predictions=[], ended_at_ms=13)) == {}


@pytest.mark.parametrize("changes", [
    {"session_id": 2},
    {"session_id": True},
    {"ended_at_ms": -(1 << 63) - 1},
    {"packets": [None] * 129},
    {"predictions": [None] * 129},
    {"packets": [[1 << 63, "127.0.0.1", 0, "", None, None]]},
    {"packets": [[123, "localhost", 1000, "", None, None]]},
    {"packets": [[123, "127.0.0.1", 65536, "", None, None]]},
    {"packets": [[123, "127.0.0.1", 1000, "*", None, None]]},
    {"packets": [[123, "127.0.0.1", 1000, "", 1 << 63, None]]},
    {"packets": [[123, "127.0.0.1", 1000, "", None, "AA=="]]},
    {"predictions": [{"timestamp_ms": True, "x_m": 1, "y_m": 2}]},
    {"predictions": [{"timestamp_ms": 10, "x_m": float("nan"), "y_m": 2}]},
    {"predictions": [{"timestamp_ms": 10, "x_m": 1, "y_m": 10**500}]},
])
def test_invalid_batch_does_not_write_or_close_session(tmp_path, changes):
    path = tmp_path / "csi.sqlite3"
    store = Store(path)
    with pytest.raises(ValueError):
        store.start({"started_at_ms": True})
    session_id = store.start({"started_at_ms": 3})["session_id"]
    body = batch(session_id, ended_at_ms=11)
    body.update(changes)
    with pytest.raises(ValueError):
        store.batch(body)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM packets").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM predictions").fetchone() == (0,)
        assert db.execute("SELECT ended_at_ms FROM sessions").fetchone() == (None,)


def test_concurrent_end_writes_only_once(tmp_path):
    path = tmp_path / "csi.sqlite3"
    stores = [Store(path), Store(path)]
    session_id = stores[0].start({"started_at_ms": 3})["session_id"]

    def end(store):
        try:
            store.batch(batch(session_id, ended_at_ms=11))
        except ValueError as exc:
            assert str(exc) == "session has already ended"
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(end, stores * 2)) == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM packets").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM predictions").fetchone() == (1,)
