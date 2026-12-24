import base64
import json
import struct
import threading
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import pytest

from capture.csi_capture.frame import CSI_MAGIC, CSI_V2_MAGIC
from csi import recording, service
from shared.http import Handler, Server

TOKEN = "a" * 64
AUTH = {"Authorization": "Bearer " + TOKEN}
PEER = ("192.0.2.1", 51000)
STAMP = 1_700_000_000_123_456_789
IQ = b"\x80\x7f\x12\xfe" * 32


def packet(board, *, legacy=False, ltf_mask=1):
    if legacy:
        return struct.pack("<IBBHIIbbH", CSI_MAGIC, board, 1, 64, 2437, 1, -42, -95, 0) + IQ
    header = bytearray(96)
    struct.pack_into("<IBBHIIbbH", header, 0, CSI_V2_MAGIC, board, 1, 64, 2437, 1, -42, -95, 96)
    header[20], header[26], header[27] = 2, 6, ltf_mask
    header[34:46] = bytes.fromhex("102030405060") * 2
    struct.pack_into("<QQIHH", header, 48, 1, 2, 0, len(IQ), 1)
    return bytes(header) + IQ


@contextmanager
def run_http(handler):
    with Server(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def test_private_boards_reports_valid_frames_while_idle(tmp_path, monkeypatch):
    clock = [10.]
    monkeypatch.setattr(recording.time, "monotonic", lambda: clock[0])
    path = tmp_path / "csi.sqlite3"
    state = recording.SessionController(service.Inference(None), path)
    with run_http(service.handler_for(state, TOKEN)) as base:
        def boards():
            with urlopen(Request(base + "/boards", headers=AUTH), timeout=2) as response:
                return json.load(response)

        with pytest.raises(HTTPError) as error:
            urlopen(base + "/boards", timeout=2)
        assert error.value.code == 401
        error.value.close()
        initial = boards()
        assert initial == {"both_online": False, "window_ms": 2000, "boards": [
            dict(board_id=board, online=False, packets=0, usable_packets=0, last_seen_ms=None,
                 last_usable_ms=None, age_ms=None, peer_ip=None) for board in (1, 2)
        ]}

        state.ingest(packet(1)[:-1], PEER, clock[0], STAMP)
        state.ingest(packet(3), PEER, clock[0], STAMP)
        assert boards() == initial
        state.ingest(packet(1, legacy=True), PEER, clock[0], STAMP)
        state.ingest(packet(1, ltf_mask=2), PEER, clock[0], STAMP)
        clock[0] += .25
        second_peer = ("192.0.2.2", 51000)
        state.ingest(packet(2), second_peer, clock[0], STAMP + 250_000_000)
        stamp_ms = STAMP // 1_000_000
        assert boards() == {"both_online": True, "window_ms": 2000, "boards": [
            dict(board_id=1, online=True, packets=2, usable_packets=0, last_seen_ms=stamp_ms,
                 last_usable_ms=None, age_ms=250, peer_ip=PEER[0]),
            dict(board_id=2, online=True, packets=1, usable_packets=1, last_seen_ms=stamp_ms + 250,
                 last_usable_ms=stamp_ms + 250, age_ms=0, peer_ip=second_peer[0]),
        ]}
        clock[0] = 12.
        stale = boards()
        assert not stale["both_online"]
        assert [row["online"] for row in stale["boards"]] == [False, True]
        assert stale["boards"][0]["age_ms"] == 2000
        assert not path.exists()


def test_remote_batches_wire_iq_and_fresh_inference_only(monkeypatch):
    clock = [10.]
    monkeypatch.setattr(recording.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "window_features", lambda *_: (np.zeros((100, 6, 47)), None))
    calls = []

    class StoreHandler(Handler):
        def do_POST(self):
            body = self.read_json()
            calls.append((self.path, self.headers.get("Authorization"), body))
            self.json(200, {"session_id": 42} if self.path.endswith("/start") else {})

    with run_http(StoreHandler) as base:
        inference = service.Inference(None)
        inference.predict = lambda _: (1.25, 2.5)
        state = recording.SessionController(inference, recording.RemoteStore(base, TOKEN))
        bad = b"\xff\x00not CSI"
        raw = packet(1, legacy=True)
        state.ingest(raw, PEER, clock[0], STAMP)
        state.update(clock[0])
        assert not calls

        started = state.change("start")
        assert started["active"] and started["session_id"] == 42
        monkeypatch.setattr(inference.streams, "window", lambda _: (10., None, None, None))
        state.ingest(raw, PEER, clock[0], STAMP)
        state.ingest(bad, PEER, clock[0], STAMP + 1)
        state.update(clock[0])
        estimate, = state.snapshot()["samples"]
        state.update(clock[0])
        clock[0] += max(recording.FLUSH_INTERVAL, service.INFERENCE_INTERVAL - .05)
        state.update(clock[0])

        # Another publication after the periodic flush must go out with the final batch.
        clock[0] = max(clock[0] + .01, 10. + service.INFERENCE_INTERVAL)
        monkeypatch.setattr(inference.streams, "window", lambda now: (now, None, None, None))
        state.update(clock[0])
        final_estimate = state.snapshot()["samples"][-1]
        assert final_estimate != estimate
        stopped = state.change("stop")
        assert state.change("stop") == stopped
        state.ingest(raw, PEER, clock[0], STAMP)
        assert stopped["packets"] == 2 and stopped["error"] is None
        assert [(path, auth) for path, auth, _ in calls] == [
            ("/internal/csi/start", AUTH["Authorization"]),
            ("/internal/csi/batch", AUTH["Authorization"]),
            ("/internal/csi/batch", AUTH["Authorization"]),
        ]
        assert calls[0][2] == {"started_at_ms": started["started_at_ms"]}
        periodic, final = calls[1][2], calls[2][2]
        assert periodic == dict(session_id=42, packets=[
            [STAMP, *PEER, base64.b64encode(raw).decode(), 1, base64.b64encode(IQ).decode()],
            [STAMP + 1, *PEER, base64.b64encode(bad).decode(), None, None],
        ], predictions=[estimate], ended_at_ms=None)
        assert final == dict(session_id=42, packets=[], predictions=[final_estimate],
                             ended_at_ms=stopped["ended_at_ms"])


def test_remote_failed_batch_is_not_replayed(monkeypatch):
    calls = []

    class StoreHandler(Handler):
        def do_POST(self):
            calls.append(self.path)
            if self.path.endswith("/start"):
                self.json(200, {"session_id": 1})
            else:
                self.json(503, {})

    monkeypatch.setattr(recording, "BATCH_PACKETS", 1)
    with run_http(StoreHandler) as base:
        state = recording.SessionController(service.Inference(None), recording.RemoteStore(base, TOKEN))
        assert state.change("start")["active"]
        state.ingest(packet(1), PEER, recording.time.monotonic(), STAMP)
        stopped = state.change("stop")
        state.close()
        assert not stopped["active"] and stopped["error"] and stopped["packets"] == 0
        assert state.snapshot()["recording"] == stopped
    assert calls == ["/internal/csi/start", "/internal/csi/batch"]
