"""Turn recorded packets.jsonl into per-board arrays and synchronized windows.

Filtering follows csi-room-sensing (localization_export.rs + ml/csi_localization/data.py):
only v2 LLTF frames from the associated AP, one stream per board, duplicates / reordered
sequences / capture_us going backwards dropped, no interpolation across gaps > max_gap_s.

Differences from the original, chosen for this project:
- phase is kept (LoFi experiment: phase carried location, amplitude alone did not)
- the resample rate is a parameter (original fixed 20 Hz; LoFi used 100 Hz)
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .frame import FrameError, lltf47, parse


@dataclass
class BoardStream:
    node_id: int
    stream_key: str
    t: np.ndarray          # host receive time, unix seconds (N,)
    capture_us: np.ndarray  # board monotonic time (N,)
    sequence: np.ndarray
    rssi: np.ndarray
    amplitude: np.ndarray  # (N, 47)
    phase: np.ndarray      # (N, 47) radians

    def rate_hz(self) -> float:
        return (len(self.t) - 1) / (self.t[-1] - self.t[0]) if len(self.t) > 1 else 0.0


def load_packets(path, boards=(1, 2)) -> tuple[dict[int, BoardStream], dict]:
    """Read packets.jsonl -> {node_id: BoardStream}; also returns counters of what was dropped."""
    per_key = defaultdict(list)
    drop = Counter()
    with Path(path).open(encoding="utf-8") as src:
        for line in src:
            row = json.loads(line)
            drop["datagrams"] += 1
            try:
                f = parse(bytes.fromhex(row["bytes_hex"]))
            except (FrameError, ValueError):
                drop["malformed"] += 1
                continue
            if f.node_id not in boards:
                drop["other_node"] += 1
                continue
            if not f.from_associated_ap:
                drop["not_associated_ap"] += 1
                continue
            try:
                s = lltf47(f)
            except FrameError:
                drop["unsupported_layout"] += 1
                continue
            per_key[(f.node_id, s.stream_key)].append((row["received_unix_s"], s))

    streams = {}
    for node in boards:
        keys = [k for k in per_key if k[0] == node]
        if not keys:
            continue
        key = max(keys, key=lambda k: len(per_key[k]))  # dominant AP stream for this board
        drop[f"node{node}_other_streams"] += sum(len(per_key[k]) for k in keys if k != key)
        rows = sorted(per_key[key], key=lambda r: r[0])
        kept, prev = [], None
        for t, s in rows:
            if prev is not None:
                if s.boot_id != prev.boot_id:
                    drop[f"node{node}_reboot_rows_dropped"] += len(kept)
                    kept = []  # keep only the last boot
                else:
                    d = (s.sequence - prev.sequence) % (1 << 32)
                    if not 0 < d < (1 << 31) or s.capture_us <= prev.capture_us:
                        drop[f"node{node}_dup_or_reordered"] += 1
                        continue
            kept.append((t, s))
            prev = s
        streams[node] = BoardStream(
            node_id=node, stream_key=key[1],
            t=np.array([t for t, _ in kept]),
            capture_us=np.array([s.capture_us for _, s in kept], dtype=np.int64),
            sequence=np.array([s.sequence for _, s in kept], dtype=np.int64),
            rssi=np.array([s.rssi for _, s in kept]),
            amplitude=np.stack([s.amplitudes for _, s in kept]).astype(np.float32),
            phase=np.stack([s.phases for _, s in kept]).astype(np.float32),
        )
    return streams, dict(drop)


def resample_hold(stream: BoardStream, grid: np.ndarray, max_gap_s: float):
    """Causal zero-order hold onto `grid` (host time). Returns (amp, phase, valid_mask)."""
    idx = np.searchsorted(stream.t, grid, side="right") - 1
    ok = idx >= 0
    safe = np.maximum(idx, 0)
    ok &= (grid - stream.t[safe]) <= max_gap_s
    return stream.amplitude[safe], stream.phase[safe], ok


def phase_features(phase: np.ndarray) -> np.ndarray:
    """sin/cos of the phase after removing the per-frame linear trend across tones.

    The linear term (sampling-time offset + common phase offset) changes per packet on
    commodity Wi-Fi and carries no location information; the residual does. LoFi data was
    used as sin/cos of raw phase - keep `sanitize=False` paths in mind when comparing.
    """
    un = np.unwrap(phase.astype(np.float64), axis=-1)
    k = np.arange(un.shape[-1], dtype=np.float64)
    k = k - k.mean()
    slope = (un * k).sum(-1, keepdims=True) / (k * k).sum()
    resid = un - slope * k - un.mean(-1, keepdims=True)
    return np.stack([np.sin(resid), np.cos(resid)], 0).astype(np.float32)


def synchronized_grid(streams: dict[int, BoardStream], rate_hz: float, max_gap_s: float = 0.25,
                      boards=(1, 2)):
    """Put all boards on one host-time grid (PLAN.md stage 6: sync by host receive time).

    Returns dict with t (T,), amplitude (B, T, 47), phase (B, T, 47), valid (B, T).
    """
    missing = [b for b in boards if b not in streams]
    if missing:
        raise ValueError(f"no usable stream for boards {missing}")
    start = max(streams[b].t[0] for b in boards)
    stop = min(streams[b].t[-1] for b in boards)
    if stop <= start:
        raise ValueError("boards do not overlap in time")
    grid = np.arange(start, stop, 1.0 / rate_hz)
    amp, ph, ok = zip(*(resample_hold(streams[b], grid, max_gap_s) for b in boards))
    return dict(t=grid, amplitude=np.stack(amp), phase=np.stack(ph), valid=np.stack(ok), boards=tuple(boards))


def windows(sync: dict, window_s: float, stride_s: float, rate_hz: float):
    """Yield (t_end, x) with x = (channels, steps, 47) for windows where every board is valid.

    Channels per board: log-amplitude with per-frame median removed (same as
    csi-room-sensing data.py), then sin/cos of sanitized phase -> 3 per board.
    """
    steps = int(round(window_s * rate_hz))
    stride = max(1, int(round(stride_s * rate_hz)))
    T = len(sync["t"])
    for end in range(steps, T + 1, stride):
        sl = slice(end - steps, end)
        if not sync["valid"][:, sl].all():
            continue
        chans = []
        for b in range(len(sync["boards"])):
            la = np.log1p(sync["amplitude"][b, sl].astype(np.float64))
            la -= np.median(la, axis=1, keepdims=True)
            chans.append(la.astype(np.float32)[None])
            chans.append(phase_features(sync["phase"][b, sl]))
        yield sync["t"][end - 1], np.concatenate(chans, 0)


def summarize(path, boards=(1, 2)):
    streams, drop = load_packets(path, boards)
    print("dropped/filtered:", drop)
    for b, s in streams.items():
        dt = np.diff(s.t)
        print(f"node {b}: {len(s.t)} samples over {s.t[-1] - s.t[0]:.1f} s -> {s.rate_hz():.1f} Hz | "
              f"gap median {1000 * np.median(dt):.1f} ms, p99 {1000 * np.percentile(dt, 99):.1f} ms, "
              f"max {1000 * dt.max():.0f} ms | key {s.stream_key}")
    return streams


if __name__ == "__main__":
    import sys
    summarize(sys.argv[1])
