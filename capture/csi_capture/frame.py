"""ESP32 CSI wire parser - Python port of csi-room-sensing/src/esp32.rs.

Same validation rules as the Rust original (see capture/rust_reference/esp32.rs):
- v1 (magic 0xC5110001, 20-byte header) and v2 (magic 0xC5110002, 96-byte header)
- total length must equal header + 2 * n_pairs exactly
- each pair is [int8 imag, int8 real] (ESP-IDF order)

`lltf47` mirrors `motion_sample`: only verified v2 LLTF 20 MHz layouts are accepted and
the same 47 tones are kept. Unlike the Rust original it also returns the phases of
those tones (phase is the feature that carried location information on LoFi data).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

import numpy as np

CSI_MAGIC = 0xC5110001
CSI_HEADER_SIZE = 20
CSI_MAX_FRAME_SIZE = CSI_HEADER_SIZE + 4 * 256 * 2  # matches csi_collector.h
CSI_V2_MAGIC = 0xC5110002
CSI_V2_HEADER_SIZE = 96

# Raw-pair indices kept by esp32.rs::motion_sample (FFT order 0..31, -32..-1).
LLTF47_INDICES = np.array([
    i for i in range(64)
    if i > 1 and abs(i if i < 32 else i - 64) <= 26 and abs(i if i < 32 else i - 64) not in (7, 21)
])
assert len(LLTF47_INDICES) == 47


class FrameError(ValueError):
    pass


@dataclass
class Metadata:
    header_len: int
    version: int
    first_word_invalid: bool
    sig_mode: int
    cwb: int
    secondary_channel: int
    stbc: int
    channel: int
    ltf_mask: int
    node_mac: bytes
    tx_mac: bytes
    associated_ap_mac: bytes
    metadata_flags: int
    boot_id: int
    capture_us: int  # monotonic callback entry time, not the RF timestamp
    rx_timestamp: int
    csi_buffer_len: int
    firmware_dropped: int
    send_errors: int
    received: int
    enqueued: int

    @property
    def ap_bssid_valid(self) -> bool:
        return bool(self.metadata_flags & 1)


@dataclass
class Frame:
    magic: int
    node_id: int
    n_antennas: int
    n_subcarriers: int  # raw pair count on the wire
    freq_mhz: int
    sequence: int
    rssi: int
    noise_floor: int
    metadata: Optional[Metadata]
    imag: np.ndarray  # int8 per raw pair
    real: np.ndarray

    @property
    def amplitudes(self) -> np.ndarray:
        return np.hypot(self.real.astype(np.float64), self.imag.astype(np.float64))

    @property
    def phases(self) -> np.ndarray:
        """Radians, atan2(imag, real), wire order."""
        return np.arctan2(self.imag.astype(np.float64), self.real.astype(np.float64))

    @property
    def from_associated_ap(self) -> bool:
        m = self.metadata
        return m is not None and m.ap_bssid_valid and m.tx_mac == m.associated_ap_mac


def mac_str(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def parse(buf: bytes) -> Frame:
    """Strict parse; raises FrameError with the same reasons as esp32.rs."""
    if len(buf) < CSI_HEADER_SIZE:
        raise FrameError("truncated base header")
    magic, node_id, n_ant, n_sub, freq, seq, rssi, noise = struct.unpack_from("<IBBHIIbb", buf, 0)
    if magic not in (CSI_MAGIC, CSI_V2_MAGIC):
        raise FrameError("unsupported CSI magic/version")
    if n_ant == 0 or n_sub == 0:
        raise FrameError("empty antenna/pair count")
    header = CSI_HEADER_SIZE if magic == CSI_MAGIC else CSI_V2_HEADER_SIZE
    if len(buf) < header:
        raise FrameError("truncated v2 header")
    n_pairs = n_sub
    if n_pairs * 2 > CSI_MAX_FRAME_SIZE - CSI_HEADER_SIZE or len(buf) != header + 2 * n_pairs:
        raise FrameError("payload length/count mismatch or payload exceeds 2048 bytes")

    if magic == CSI_MAGIC:
        if n_ant != 1 or buf[18:20] != b"\x00\x00":
            raise FrameError("invalid legacy antenna count or reserved bytes")
        meta = None
    else:
        u16 = lambda i: struct.unpack_from("<H", buf, i)[0]  # noqa: E731
        u32 = lambda i: struct.unpack_from("<I", buf, i)[0]  # noqa: E731
        u64 = lambda i: struct.unpack_from("<Q", buf, i)[0]  # noqa: E731
        if u16(18) != 96 or buf[20] != 2:
            raise FrameError("unsupported v2 header length/version")
        if buf[21] & ~1 & 0xFF or u16(70) & ~1 & 0xFFFF or buf[46:48] != b"\x00\x00" or any(buf[88:96]):
            raise FrameError("unknown flags or nonzero reserved bytes")
        if u16(68) != n_pairs * 2:
            raise FrameError("CSI buffer length disagrees with raw pair count")
        meta = Metadata(
            header_len=u16(18), version=buf[20], first_word_invalid=bool(buf[21] & 1),
            sig_mode=buf[22], cwb=buf[23], secondary_channel=buf[24], stbc=buf[25],
            channel=buf[26], ltf_mask=buf[27], node_mac=bytes(buf[28:34]),
            tx_mac=bytes(buf[34:40]), associated_ap_mac=bytes(buf[40:46]),
            boot_id=u64(48), capture_us=u64(56), rx_timestamp=u32(64),
            csi_buffer_len=u16(68), metadata_flags=u16(70),
            firmware_dropped=u32(72), send_errors=u32(76), received=u32(80), enqueued=u32(84),
        )

    payload = np.frombuffer(bytes(buf[header:]), dtype=np.int8).reshape(-1, 2)
    return Frame(magic, node_id, n_ant, n_sub, freq, seq, rssi, noise, meta,
                 imag=payload[:, 0].copy(), real=payload[:, 1].copy())


def try_parse(buf: bytes) -> Optional[Frame]:
    try:
        return parse(buf)
    except FrameError:
        return None


@dataclass
class Lltf47:
    """47-tone LLTF sample (same tones and stream key as esp32.rs::motion_sample)."""
    stream_key: str
    node_id: int
    node_mac: str
    transmitter: str
    boot_id: int
    capture_us: int
    sequence: int
    rssi: int
    amplitudes: np.ndarray  # (47,)
    phases: np.ndarray      # (47,) radians
    firmware_dropped: int
    send_errors: int


def lltf47(f: Frame) -> Lltf47:
    m = f.metadata
    if m is None:
        raise FrameError("legacy v1 lacks layout/identity metadata")
    if (m.version != 2 or m.header_len != 96 or f.magic != CSI_V2_MAGIC or f.n_antennas != 1
            or f.n_subcarriers != 64 or m.csi_buffer_len != 128 or m.ltf_mask != 1 or m.cwb != 0
            or m.sig_mode > 1 or m.stbc > 1 or (m.sig_mode == 0 and m.stbc != 0)
            or m.secondary_channel != 0 or not 1 <= m.channel <= 14):
        raise FrameError(
            f"unsupported LLTF layout: ant={f.n_antennas} pairs={f.n_subcarriers} len={m.csi_buffer_len} "
            f"sig={m.sig_mode} cwb={m.cwb} secondary={m.secondary_channel} stbc={m.stbc} "
            f"channel={m.channel} ltf={m.ltf_mask}")
    expected = 2484 if m.channel == 14 else 2407 + m.channel * 5
    if f.freq_mhz != expected or len(f.imag) != 64:
        raise FrameError("inconsistent LLTF frequency or raw vector length")
    amp = f.amplitudes[LLTF47_INDICES]
    node_mac, tx = mac_str(m.node_mac), mac_str(m.tx_mac)
    return Lltf47(
        stream_key=(f"node={f.node_id}:{node_mac};tx={tx};channel={m.channel};sig={m.sig_mode};"
                    f"cwb={m.cwb};secondary={m.secondary_channel};stbc={m.stbc};ltf={m.ltf_mask};"
                    f"len={m.csi_buffer_len}"),
        node_id=f.node_id, node_mac=node_mac, transmitter=tx, boot_id=m.boot_id,
        capture_us=m.capture_us, sequence=f.sequence, rssi=f.rssi,
        amplitudes=amp, phases=f.phases[LLTF47_INDICES],
        firmware_dropped=m.firmware_dropped, send_errors=m.send_errors,
    )
