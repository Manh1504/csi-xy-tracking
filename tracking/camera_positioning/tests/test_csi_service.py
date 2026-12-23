import json
import socket
import struct
import sys
import threading
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import pytest

from capture.csi_capture.frame import CSI_V2_MAGIC, lltf47, parse
from capture.csi_capture.pipeline import window_features
from capture.csi_capture.receiver import PROBE_PAYLOAD
from csi import service
from shared.http import Server

AP = bytes.fromhex("102030405060")


def packet(board, seq, *, boot=1, capture=None, ap=AP, tx=None, zero=False):
    header = bytearray(96)
    struct.pack_into("<IBBHIIbbH", header, 0, CSI_V2_MAGIC, board, 1, 64, 2437, seq, -42, -95, 96)
    header[20], header[26], header[27] = 2, 6, 1
    header[28:34] = bytes([2, 3, 4, 5, 6, board])
    header[34:40], header[40:46] = tx or ap, ap
    struct.pack_into("<QQIHH", header, 48, boot, seq + 1 if capture is None else capture, 0, 128, 1)
    iq = bytes(128) if zero else bytes(v for i in range(64) for v in ((i * board + seq) % 80, i))
    return bytes(header) + iq


def fill(streams, *, second_ap=AP, second_start=0, step=1, zero_last=False):
    for i in range(0, 100, step):
        assert streams.ingest(packet(1, i), (i - 99) / 100)
        if i >= second_start:
            assert streams.ingest(packet(2, i, ap=second_ap, zero=zero_last and i == 99), (i - 99) / 100)


def test_ingest_deduplicates_and_resets_on_boot():
    streams = service.Streams()
    assert not streams.ingest(b"bad", 0)
    assert not streams.ingest(packet(3, 1), 0)
    assert not streams.ingest(packet(1, 1, tx=b"123456"), 0)
    assert streams.ingest(packet(1, 0xFFFFFFFF, capture=7), 0)
    assert not streams.ingest(packet(1, 0xFFFFFFFF, capture=8), .01)
    assert not streams.ingest(packet(1, 0, capture=7), .01)
    assert streams.ingest(packet(1, 0, capture=8), .01)
    assert not streams.ingest(packet(1, 0xFFFFFFFF, capture=9), .02)
    assert streams.ingest(packet(1, 0, boot=2), .02)
    assert len(streams.rows[1]) == 1


@pytest.mark.parametrize("kwargs", [
    {"second_ap": b"123456"}, {"second_start": 11}, {"step": 10}, {"zero_last": True},
])
def test_insufficient_windows(kwargs):
    streams = service.Streams()
    fill(streams, **kwargs)
    assert streams.window(0) is None


def test_window_accepts_exactly_90_percent_and_rejects_old_signal():
    streams = service.Streams()
    fill(streams, second_start=10)
    end, _, _, valid = streams.window(0)
    assert end == 0 and valid.sum(axis=-1).tolist() == [100, 90]
    assert streams.window(.101) is None


def test_feature_contract_history_and_expiry(tmp_path, monkeypatch):
    clock = SimpleNamespace(monotonic=lambda: clock.now, time=lambda: 1_700_000_000 + clock.now, now=0)
    monkeypatch.setattr(service, "time", clock)
    tensors = []

    def predict(x):
        tensors.append(x)
        return 1.25, 2.5

    model = tmp_path / "configured.onnx"
    model.touch()
    monkeypatch.setattr(service, "load_model", lambda _: predict)
    state = service.Inference(model)
    assert state.snapshot() == {"status": "waiting_csi", "samples": []}
    fill(state.streams)
    state.update(clock.now)
    rows = [[lltf47(parse(packet(b, i))) for i in range(100)] for b in (1, 2)]
    amps = np.array([[s.amplitudes for s in board] for board in rows], dtype=np.float32)
    phases = np.array([[s.phases for s in board] for board in rows], dtype=np.float32)
    expected, _ = window_features(amps, phases, np.ones((2, 100), dtype=bool))
    tensor, = tensors
    assert tensor.shape == (1, 6, 100, 47) and tensor.dtype == np.float32 and tensor.flags.c_contiguous
    np.testing.assert_array_equal(tensor[0], expected.transpose(1, 0, 2))
    assert state.snapshot() == {"status": "running", "samples": [
        {"timestamp_ms": 1_700_000_000_000, "x_m": 1.25, "y_m": 2.5},
    ]}
    state.update(clock.now)
    assert len(tensors) == 1

    for i in range(1, 151):
        clock.now = i / 100
        for board in (1, 2):
            assert state.streams.ingest(packet(board, 99 + i), clock.now)
        state.update(clock.now)
    samples = state.snapshot()["samples"]
    stamps = [s["timestamp_ms"] for s in samples]
    assert len(stamps) == service.HISTORY_LIMIT
    assert stamps == sorted(set(stamps)) and stamps[0] >= 1_700_000_000_500

    clock.now += .01
    state.streams.ingest(packet(1, 0, boot=2), clock.now)
    state.update(clock.now)
    assert state.snapshot() == {"status": "waiting_csi", "samples": []}
    state.streams.rows[1].clear()
    state.streams.rows[2].clear()
    for i in range(100):
        for board in (1, 2):
            state.streams.ingest(packet(board, i), 2 + (i - 99) / 100)
    clock.now = 2
    state.update(clock.now)
    assert state.snapshot()["status"] == "running"
    clock.now += .101  # HTTP must expire the last result even before the UDP loop ticks.
    assert state.snapshot() == {"status": "waiting_csi", "samples": []}


def test_onnx_contract_without_a_model_artifact(monkeypatch):
    # Stub the runtime boundary, not a usable model or model file.
    metadata = {"feature_version": service.FEATURE_VERSION}
    inp = SimpleNamespace(name="csi", shape=["batch", 6, 100, 47], type="tensor(float)")
    result = [np.array([[3., 4.]], dtype=np.float32)]
    tensor = np.zeros((1, 6, 100, 47), dtype=np.float32)

    def run(outputs, feed):
        assert outputs is None and feed["csi"] is tensor
        return result

    def session(path, providers):
        assert path == "calibrated.onnx" and providers == ["CPUExecutionProvider"]
        return SimpleNamespace(get_inputs=lambda: [inp], get_outputs=lambda: [object()],
                               get_modelmeta=lambda: SimpleNamespace(custom_metadata_map=metadata), run=run)

    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(InferenceSession=session))
    predict = service.load_model("calibrated.onnx")
    assert predict(tensor) == (3., 4.)
    for invalid in (np.zeros((2,)), np.array([[np.nan, 0.]]), np.array([[np.inf, 0.]])):
        result[0] = invalid
        with pytest.raises(ValueError, match="finite XY"):
            predict(tensor)
    metadata["experimental"] = "lofi-smoke"
    with pytest.raises(ValueError, match="Experimental"):
        service.load_model("calibrated.onnx")
    del metadata["experimental"]
    metadata["feature_version"] = "old"
    with pytest.raises(ValueError, match="feature contract"):
        service.load_model("calibrated.onnx")
    metadata["feature_version"] = service.FEATURE_VERSION
    inp.shape = [1, 6, 99, 47]
    with pytest.raises(ValueError, match="feature contract"):
        service.load_model("calibrated.onnx")


def test_model_statuses(tmp_path, monkeypatch):
    def fail(*_):
        raise RuntimeError("bad model")

    monkeypatch.setattr(service, "load_model", fail)
    path = tmp_path / "model.onnx"
    assert service.Inference(None).snapshot() == {"status": "model_missing", "samples": []}
    assert service.Inference(path).snapshot() == {"status": "model_missing", "samples": []}
    path.touch()
    assert service.Inference(path).snapshot() == {"status": "model_error", "samples": []}

    monkeypatch.setattr(service, "load_model", lambda _: fail)
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: 0, time=lambda: 1000))
    state = service.Inference(path)
    fill(state.streams)
    state.update(0)
    assert state.snapshot() == {"status": "model_error", "samples": []}


@pytest.mark.parametrize("allowed", [{"127.0.0.1"}, {"192.0.2.1"}])
def test_udp_probes_only_allowed_valid_frames_without_model(allowed):
    state = service.Inference(None)
    stop = threading.Event()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as board:
        udp.bind(("127.0.0.1", 0))
        udp.settimeout(.01)
        board.settimeout(.2)
        thread = threading.Thread(target=service.receive, args=(udp, state, allowed, stop))
        thread.start()
        try:
            board.sendto(b"invalid", udp.getsockname())
            with pytest.raises(socket.timeout):
                board.recvfrom(128)
            board.sendto(packet(1, 1), udp.getsockname())
            if "127.0.0.1" in allowed:
                assert board.recvfrom(128) == (PROBE_PAYLOAD, udp.getsockname())
            else:
                with pytest.raises(socket.timeout):
                    board.recvfrom(128)
        finally:
            stop.set()
            thread.join(timeout=2)
        assert not thread.is_alive()
        assert state.snapshot() == {"status": "model_missing", "samples": []}


def test_latest_requires_shared_bearer_token():
    token = "a" * 64
    with Server(("127.0.0.1", 0), service.handler_for(service.Inference(None), token)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with pytest.raises(HTTPError) as error:
                urlopen(base + "/latest", timeout=2)
            assert error.value.code == 401
            headers = {"Authorization": f"Bearer {token}"}
            with urlopen(Request(base + "/latest", headers=headers), timeout=2) as response:
                assert response.headers["Cache-Control"] == "no-store"
                assert json.load(response) == {"status": "model_missing", "samples": []}
            with pytest.raises(HTTPError) as error:
                urlopen(Request(base + "/raw", headers=headers), timeout=2)
            assert error.value.code == 404
        finally:
            server.shutdown()
            thread.join()
