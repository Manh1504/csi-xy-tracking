"""Ported from csi-room-sensing/src/esp32.rs tests; uses the shared C serializer fixture."""
import math
import socket
import struct
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "capture"))
from csi_capture.frame import (CSI_HEADER_SIZE, CSI_MAX_FRAME_SIZE, FrameError,  # noqa: E402
                               LLTF47_INDICES, lltf47, parse, try_parse)

FIXTURE = ROOT / "firmware" / "esp32-csi-node" / "tests" / "v2_frame.hex"


def v2_fixture():
    return bytearray(int(b, 16) for b in FIXTURE.read_text().split())


def motion_bytes(pairs=None):
    buf = v2_fixture()[:96]
    buf[6:8] = struct.pack("<H", 64)
    buf[68:70] = struct.pack("<H", 128)
    for i in range(64):
        buf += bytes(pairs[i]) if pairs else bytes([0, i])
    return buf


def firmware_frame(pairs):
    buf = bytearray([0x01, 0x00, 0x11, 0xc5, 7, 1, 0, 0, 0x85, 0x09, 0, 0, 0x78, 0x56, 0x34, 0x12,
                     0xc7, 0xa0, 0, 0])
    buf[6:8] = struct.pack("<H", len(pairs))
    for im, re in pairs:
        buf += struct.pack("<bb", im, re)
    return buf


def test_shared_c_serializer_fixture_and_metadata():
    f = parse(bytes(v2_fixture()))
    assert f.rssi == -42 and f.noise_floor == -95
    assert np.allclose(f.amplitudes, [math.sqrt(5), 5.0])
    assert abs(f.phases[0] - math.atan2(1, 2)) < 1e-12
    m = f.metadata
    assert m.first_word_invalid
    assert m.node_mac == bytes([2, 3, 4, 5, 6, 7])
    assert m.tx_mac == bytes(range(16, 22))
    assert m.associated_ap_mac == bytes(range(32, 38))
    assert m.boot_id == 0x0102030405060708
    assert m.capture_us == 0x1122334455667788
    assert m.rx_timestamp == 0xaabbccdd
    assert m.metadata_flags == 1 and m.csi_buffer_len == 4


def test_v2_rejects_truncation_padding_flags_versions_and_lengths():
    buf = v2_fixture()
    for n in range(len(buf)):
        assert try_parse(bytes(buf[:n])) is None
    for off in [6, 18, 19, 20, 46, 47, 68, 69, 88, 95]:
        bad = bytearray(buf); bad[off] ^= 1
        assert try_parse(bytes(bad)) is None, off
    for off in [21, 70]:
        bad = bytearray(buf); bad[off] |= 2
        assert try_parse(bytes(bad)) is None
    assert try_parse(bytes(buf + b"\x00\x00")) is None


def test_stable_lltf_mask_preserves_fft_order():
    s = lltf47(parse(bytes(motion_bytes())))
    expected = [i for i in list(range(2, 27)) + list(range(38, 64)) if i not in (7, 21, 43, 57)]
    assert list(LLTF47_INDICES) == expected
    assert s.amplitudes.tolist() == [float(i) for i in expected]
    assert len(s.amplitudes) == 47 and len(s.phases) == 47
    assert s.stream_key.startswith("node=7:02:03:04:05:06:07;tx=10:11:12:13:14:15;channel=6;")


def test_lltf_phase_matches_atan2_imag_real():
    pairs = [((i - 32) & 0xFF, 40) for i in range(64)]
    s = lltf47(parse(bytes(motion_bytes(pairs))))
    want = [math.atan2(i - 32, 40) for i in LLTF47_INDICES]
    assert np.allclose(s.phases, want, atol=1e-12)


@pytest.mark.parametrize("off,val", [(22, 2), (23, 1), (24, 1), (25, 1), (26, 0), (26, 15), (27, 3)])
def test_unsupported_layouts_are_rejected(off, val):
    buf = motion_bytes(); buf[off] = val
    with pytest.raises(FrameError, match="unsupported"):
        lltf47(parse(bytes(buf)))


def test_legacy_v1_rejected_for_lltf():
    with pytest.raises(FrameError, match="legacy"):
        lltf47(parse(bytes(firmware_frame([(0, 0)] * 64))))


def test_parses_v1_header_and_quadrants():
    f = parse(bytes(firmware_frame([(3, 4)])))
    assert (f.node_id, f.n_antennas, f.n_subcarriers, f.freq_mhz, f.sequence, f.rssi, f.noise_floor) == \
        (7, 1, 1, 2437, 0x12345678, -57, -96)
    pairs = [(3, 4), (3, -4), (-3, -4), (-3, 4), (-128, 127), (0, 0)]
    f = parse(bytes(firmware_frame(pairs)))
    for i, (im, re) in enumerate(pairs):
        assert abs(f.amplitudes[i] - math.hypot(re, im)) < 1e-12
        assert abs(f.phases[i] - math.atan2(im, re)) < 1e-12


def test_buffer_limit_and_trailing_bytes():
    max_pairs = (CSI_MAX_FRAME_SIZE - CSI_HEADER_SIZE) // 2
    buf = firmware_frame([(3, 4)] * max_pairs)
    assert len(buf) == 2068 and try_parse(bytes(buf)) is not None
    assert try_parse(bytes(firmware_frame([(3, 4)] * (max_pairs + 1)))) is None
    assert try_parse(bytes(firmware_frame([(3, 4)] * 3) + b"\x00")) is None
    assert try_parse(bytes(firmware_frame([]))) is None


def test_receiver_records_and_probes_back(tmp_path):
    """End-to-end over localhost: send v2 LLTF frames, expect recording + probe replies."""
    from csi_capture import receiver
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_port:
        probe_port.bind(("127.0.0.1", 0))
        port = probe_port.getsockname()[1]
    t = threading.Thread(target=receiver.run, kwargs=dict(port=port, record_dir=str(tmp_path), probe_ms=20,
                                                          report_s=100, duration_s=1.0, bind="127.0.0.1"))
    t.start(); time.sleep(0.2)
    board = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); board.settimeout(0.5)
    frame = motion_bytes()
    frame[34:40] = frame[40:46]  # tx == associated AP
    for _ in range(5):
        board.sendto(bytes(frame), ("127.0.0.1", port)); time.sleep(0.02)
    got, _ = board.recvfrom(64)
    board.close(); t.join()
    assert got == receiver.PROBE_PAYLOAD
    rec = list(tmp_path.glob("csi-*/packets.jsonl"))
    assert len(rec) == 1 and len(rec[0].read_text().splitlines()) == 5
