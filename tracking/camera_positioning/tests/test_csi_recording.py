import json
import socket
import sqlite3
import struct
import threading
import time
from contextlib import closing
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from backend.fusion import combine
from capture.csi_capture.frame import CSI_V2_MAGIC
from capture.csi_capture.receiver import PROBE_PAYLOAD
from csi import recording, service
from shared.http import Server


PEER = ("192.0.2.1", 51000)
TOKEN = "a" * 64
EMPTY = dict(active=False, session_id=None, packets=0, started_at_ms=None,
             ended_at_ms=None, error=None)


def controller(path, inference=None):
    return recording.SessionController(
        inference if inference is not None else service.Inference(None),
        path, lambda payload: service.decode_sample(payload) is not None,
    )


def packet(board, seq):
    header = bytearray(96)
    struct.pack_into("<IBBHIIbbH", header, 0, CSI_V2_MAGIC, board, 1, 64, 2437, seq, -42, -95, 96)
    header[20], header[26], header[27] = 2, 6, 1
    header[28:34] = bytes([2, 3, 4, 5, 6, board])
    header[34:46] = bytes.fromhex("102030405060") * 2
    struct.pack_into("<QQIHH", header, 48, 1, seq + 1, 0, 128, 1)
    return bytes(header) + bytes(range(128))


def query(path, sql):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def test_session_gates_inference_and_clears_fusion(tmp_path, monkeypatch):
    clock = [1.0]
    monkeypatch.setattr(service.time, "monotonic", lambda: clock[0])
    model = tmp_path / "model.onnx"
    model.touch()
    predictions = []

    def predict(features):
        predictions.append(features.shape)
        return 1., 2.

    monkeypatch.setattr(service, "load_model", lambda _: predict)
    inference = service.Inference(model)
    db = tmp_path / "csi.sqlite3"
    state = controller(db, inference)

    def feed(first, last):
        for i in range(first, last):
            clock[0] = 1 + i / 100
            for board in (1, 2):
                assert state.ingest(packet(board, i), PEER, clock[0], time.time_ns())
            state.update(clock[0])

    feed(0, 100)
    assert state.snapshot() == {"status": "idle", "samples": [], "recording": EMPTY}
    assert not db.exists() and not predictions
    assert not any(inference.streams.rows.values())

    first = state.change("start")
    # A recvfrom result from before Start must not enter the new session.
    assert state.ingest(packet(1, 99), PEER, clock[0] - .01, time.time_ns())
    assert state.snapshot()["recording"]["packets"] == 0
    feed(100, 101)
    assert state.snapshot()["status"] == "waiting_csi"
    assert not predictions
    feed(101, 200)
    latest = state.snapshot()
    assert latest["status"] == "running" and predictions
    stamp = latest["samples"][-1]["timestamp_ms"]
    row = dict(x_m=1., y_m=2., timestamp_ms=stamp, frame_id=1)
    camera = dict(status="running", records=[row], timestamp_ms=stamp, frame_id=1,
                  detected_people=1, calibration=dict(width_m=4., depth_m=4.))
    assert combine(camera, latest, stamp, True)["fusion"]["status"] == "merged"

    ended = state.change("stop")
    calls = len(predictions)
    feed(200, 300)
    assert state.snapshot() == {"status": "idle", "samples": [], "recording": ended}
    combined = combine(camera, state.snapshot(), stamp, True)
    assert combined["records"] == [row]
    assert combined["csi"]["position"] is combined["fusion"]["position"] is None
    assert not any(inference.streams.rows.values()) and len(predictions) == calls
    assert query(db, "SELECT count(*) FROM packets") == [(200,)]

    assert state.change("start")["session_id"] != first["session_id"]
    feed(300, 301)
    assert state.snapshot()["status"] == "waiting_csi" and len(predictions) == calls
    state.close()


def test_batch_time_stop_and_shutdown_persist_raw_without_model(tmp_path, monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(service.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(recording, "BATCH_PACKETS", 2)
    db = tmp_path / "results" / "csi.sqlite3"
    state = controller(db)
    started = state.change("start")
    assert state.change("start") == started
    assert state.snapshot()["status"] == "model_missing"

    payloads = [b"\x00\xff" * 30000, packet(1, 1), b"", b"pending at stop"]
    received = 1_700_000_000_123_456_789
    state.ingest(payloads[0], PEER, clock[0], received)
    assert query(db, "SELECT count(*) FROM packets") == [(0,)]
    state.ingest(payloads[1], PEER, clock[0], received + 1)
    assert query(db, "SELECT count(*) FROM packets") == [(2,)]
    state.ingest(payloads[2], PEER, clock[0], received + 2)
    clock[0] += recording.FLUSH_INTERVAL
    state.update(clock[0])
    assert query(db, "SELECT count(*) FROM packets") == [(3,)]
    state.ingest(payloads[3], PEER, clock[0], received + 3)
    ended = state.change("stop")
    assert state.change("stop") == ended
    assert not ended["active"] and ended["packets"] == 4 and ended["error"] is None
    assert query(db, "SELECT * FROM sessions") == [
        (started["session_id"], started["started_at_ms"], ended["ended_at_ms"]),
    ]
    assert query(db, "SELECT session_id, received_at_ns, peer_ip, peer_port, payload, "
                     "typeof(payload) FROM packets ORDER BY id") == [
        (started["session_id"], received + i, *PEER, payload, "blob")
        for i, payload in enumerate(payloads)
    ]

    # An interrupted on-disk session is not resumed on process startup.
    with closing(sqlite3.connect(db)) as conn, conn:
        interrupted = conn.execute("INSERT INTO sessions(started_at_ms) VALUES (100)").lastrowid
    restarted = controller(db)
    assert restarted.snapshot() == {"status": "idle", "samples": [], "recording": EMPTY}
    restarted.ingest(b"idle", PEER, clock[0], received)
    new = restarted.change("start")
    assert new["session_id"] > interrupted and new["packets"] == 0
    restarted.ingest(b"shutdown", PEER, clock[0], received)
    restarted.close()
    assert restarted.snapshot()["recording"]["ended_at_ms"] is not None
    assert query(db, f"SELECT payload FROM packets WHERE session_id = {new['session_id']}") == [(b"shutdown",)]
    assert query(db, "SELECT id FROM sessions WHERE ended_at_ms IS NULL") == [(interrupted,)]


def test_udp_probes_idle_and_records_only_in_session(tmp_path):
    path = tmp_path / "csi.sqlite3"
    state = controller(path)
    stop = threading.Event()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as node:
        udp.bind(("127.0.0.1", 0))
        node.bind(("127.0.0.1", 0))
        udp.settimeout(.01)
        node.settimeout(2)
        thread = threading.Thread(target=service.receive, args=(udp, state, {"127.0.0.1"}, stop))
        thread.start()
        try:
            node.sendto(packet(1, 0), udp.getsockname())
            assert node.recvfrom(128) == (PROBE_PAYLOAD, udp.getsockname())
            assert not path.exists()
            state.change("start")
            payload = packet(1, 1)
            before = time.time_ns()
            node.sendto(payload, udp.getsockname())
            deadline = time.monotonic() + 2
            while state.snapshot()["recording"]["packets"] == 0 and time.monotonic() < deadline:
                time.sleep(.005)
            assert state.change("stop")["packets"] == 1
            node.sendto(packet(1, 2), udp.getsockname())
            assert node.recvfrom(128) == (PROBE_PAYLOAD, udp.getsockname())
            [(received, ip, port, raw)] = query(path, "SELECT received_at_ns, peer_ip, peer_port, payload FROM packets")
            assert before <= received <= time.time_ns()
            assert (ip, port, raw) == (*node.getsockname(), payload)
        finally:
            stop.set()
            thread.join(timeout=2)
            state.close()
        assert not thread.is_alive()


def test_authenticated_routes_and_db_failure(tmp_path):
    parent = tmp_path / "blocked"
    parent.touch()
    path = parent / "csi.sqlite3"
    state = controller(path)
    with Server(("127.0.0.1", 0), service.handler_for(state, TOKEN)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()

        def request(route, raw=None, authenticated=True):
            headers = {"Content-Type": "application/json"}
            if authenticated:
                headers["Authorization"] = f"Bearer {TOKEN}"
            req = Request(f"http://127.0.0.1:{server.server_port}{route}", data=raw, headers=headers)
            try:
                response = urlopen(req, timeout=2)
            except HTTPError as exc:
                response = exc
            with response:
                assert response.headers["Cache-Control"] == "no-store"
                return response.code, json.load(response)

        try:
            start, stop = b'{"action":"start"}', b'{"action":"stop"}'
            assert request("/latest", authenticated=False)[0] == 401
            assert request("/recording", start, authenticated=False)[0] == 401
            assert request("/recording")[0] == request("/latest", start)[0] == 404
            for invalid in (b'{', b'[]', b'{"action":true}', b'{"action":"start","extra":1}', b'{}'):
                assert request("/recording", invalid)[0] == 400
            assert request("/latest") == (200, {"status": "idle", "samples": [], "recording": EMPTY})
            assert request("/recording", stop) == (200, {"recording": EMPTY})

            code, failure = request("/recording", start)
            assert code == 503 and failure["error"] == "recording_failed"
            assert failure["recording"]["error"] and not failure["recording"]["active"]
            assert request("/latest") == (503, failure)
            parent.unlink()
            code, started = request("/recording", start)
            assert code == 200 and started["recording"]["active"]
            assert request("/latest") == (200, {"status": "model_missing", "samples": [], **started})
            assert request("/recording", stop)[0] == 200
            assert request("/latest")[1]["status"] == "idle"

            assert request("/recording", start)[0] == 200
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TRIGGER fail_packets BEFORE INSERT ON packets "
                           "BEGIN SELECT RAISE(ABORT, 'write failed'); END")
            state.ingest(b"pending", PEER, time.monotonic(), time.time_ns())
            code, failure = request("/recording", stop)
            assert code == 503 and failure["error"] == "recording_failed"
            assert not failure["recording"]["active"] and failure["recording"]["packets"] == 0
            assert request("/latest") == (503, failure)
            assert state.snapshot()["samples"] == []
        finally:
            state.close()
            server.shutdown()
            thread.join(timeout=2)
