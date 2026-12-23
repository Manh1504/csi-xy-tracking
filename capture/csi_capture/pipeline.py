"""Capture CSI and export labeled or unlabeled windows for XY training."""

import argparse
import csv
import json
from pathlib import Path

import numpy as np

from .frame import LLTF47_INDICES
from .process import load_packets, phase_features, synchronized_grid
from .receiver import run

RATE = 100
STEPS = 100
STRIDE = 20
BOARDS = (1, 2)


def match_labels(path, ends, max_gap=0.1):
    """Interpolate only between two nearby, valid camera observations."""
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        columns = ("timestamp_unix_s", "x_m", "y_m")
        if not set(columns).issubset(reader.fieldnames or []):
            raise ValueError("camera CSV must contain timestamp_unix_s,x_m,y_m")
        rows = np.array([[float(row[k]) if (row[k] or "").strip() else np.nan
                          for k in columns] for row in reader], dtype=np.float64)
    if not len(rows):
        raise ValueError("camera CSV is empty")
    t, xy = rows[:, 0], rows[:, 1:]
    if not np.isfinite(t).all() or (np.diff(t) <= 0).any():
        raise ValueError("camera timestamps must be finite and strictly increasing")
    right = np.minimum(np.searchsorted(t, ends), len(t) - 1)
    left = np.maximum(right - 1, 0)
    exact = t[right] == ends
    span = t[right] - t[left]
    valid_xy = np.isfinite(xy).all(axis=1)
    between = ((t[left] < ends) & (ends < t[right]) & (span <= max_gap + 1e-6)
               & valid_xy[left] & valid_xy[right])
    labels = np.full((len(ends), 2), np.nan, dtype=np.float32)
    labels[exact] = xy[right[exact]]
    weight = ((ends[between] - t[left[between]]) / span[between])[:, None]
    labels[between] = xy[left[between]] * (1 - weight) + xy[right[between]] * weight
    return labels


def prepare(packets, labels=None, max_age_ms=50, min_valid=0.90, phase_mode="detrended"):
    packets = Path(packets)
    streams, counts = load_packets(packets)
    sync = synchronized_grid(streams, rate_hz=RATE, max_gap_s=max_age_ms / 1000)
    grid = sync["t"]
    sample_ids = np.stack([np.searchsorted(streams[b].t, grid, side="right") - 1 for b in BOARDS])
    ages = np.stack([1000 * (grid - streams[b].t[sample_ids[i]]) for i, b in enumerate(BOARDS)])
    good_iq = sync["amplitude"] > 0
    valid = sync["valid"] & (good_iq.sum(axis=-1) >= 2)
    starts = np.arange(0, len(grid) - STEPS + 1, STRIDE)
    idx = starts[:, None] + np.arange(STEPS)
    keep = (valid[:, idx].mean(axis=-1) >= min_valid).all(axis=0)
    idx = idx[keep]
    if not len(idx):
        raise ValueError("no usable CSI windows; check both boards and packet age limits")
    ends = grid[idx[:, -1]]
    usable_csi = len(ends)
    y = None
    if labels is not None:
        y = match_labels(labels, ends)
        matched = np.isfinite(y).all(axis=1)
        if not matched.any():
            raise ValueError("no camera labels matched; use capture timestamps in Unix seconds on the CSI host clock")
        idx, ends, y = idx[matched], ends[matched], y[matched]

    features, tone_valid = window_features(sync["amplitude"], sync["phase"], valid, phase_mode)
    payload = dict(
        x=features[idx].transpose(0, 2, 1, 3).astype(np.float32),
        window_end_unix_s=ends,
        age_ms=ages[:, idx].transpose(1, 0, 2).astype(np.float32),
        sample_valid=valid[:, idx].transpose(1, 0, 2),
        tone_valid=tone_valid[:, idx].transpose(1, 0, 2, 3),
        board_ids=np.array(BOARDS),
        fft_bins=np.where(LLTF47_INDICES < 32, LLTF47_INDICES, LLTF47_INDICES - 64),
        session_id=np.array(packets.parent.name),
    )
    if y is not None:
        payload["y_xy_m"] = y
    out = packets.with_name("xy_windows.npz" if y is not None else "csi_windows.npz")
    np.savez_compressed(out, **payload)
    report = dict(packet_counts=counts, hz={b: streams[b].rate_hz() for b in BOARDS},
                  candidate_windows=len(starts), usable_csi_windows=usable_csi,
                  exported_windows=len(ends), labeled=y is not None, phase_mode=phase_mode,
                  rate_hz=RATE, stride_frames=STRIDE, max_age_ms=max_age_ms, min_valid=min_valid,
                  strict_50ms_grid_pct=100 * np.mean((ages <= 50).all(axis=0)),
                  stream_keys={b: streams[b].stream_key for b in BOARDS})
    out.with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"{out}: {len(ends)}/{len(starts)} windows, labeled={y is not None}")
    return out


def window_features(amplitude, phases, valid, phase_mode="detrended"):
    channels = []
    good_iq = amplitude > 0
    tone_valid = valid[..., None] & good_iq
    for b in range(len(amplitude)):
        amp, phase = amplitude[b], phases[b].copy()
        # Exclude zero I/Q from the amplitude baseline; fill only for phase detrending.
        iq = good_iq[b]
        log_amp = np.log1p(amp)
        has_signal = iq.any(axis=1)
        center = np.zeros(len(amp), dtype=np.float32)
        center[has_signal] = np.nanmedian(np.where(iq[has_signal], log_amp[has_signal], np.nan), axis=1)
        log_amp -= center[:, None]
        if phase_mode == "detrended":
            for i in np.flatnonzero(valid[b] & ~iq.all(axis=1)):
                measured = np.flatnonzero(iq[i])
                phase[i] = np.interp(np.arange(phase.shape[1]), measured, np.unwrap(phase[i, measured]))
            sin, cos = phase_features(phase)
        else:
            sin, cos = np.sin(phase), np.cos(phase)
        features = np.stack((log_amp, sin, cos), axis=1)
        channels.append(np.where(tone_valid[b][:, None, :], features, 0))
    return np.concatenate(channels, axis=1), tone_valid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--packets", type=Path, help="process an existing packets.jsonl")
    mode.add_argument("--collect", type=float, metavar="SECONDS", help="capture then process")
    parser.add_argument("--port", type=int, default=5005)
    parser.add_argument("--record-dir", type=Path, default=Path("data/raw"))
    parser.add_argument("--labels", type=Path, help="camera CSV on the same host clock")
    parser.add_argument("--max-age-ms", type=float, default=50)
    parser.add_argument("--min-valid", type=float, default=0.90, help="minimum valid fraction per board")
    parser.add_argument("--phase", choices=("detrended", "raw"), default="detrended")
    args = parser.parse_args()
    if not (0 < args.min_valid <= 1 and 0 < args.max_age_ms <= 250):
        parser.error("min-valid must be in (0, 1], and max-age-ms in (0, 250]")
    packets = args.packets
    try:
        if packets is None:
            if not np.isfinite(args.collect) or args.collect < 1:
                parser.error("collect duration must be at least one second")
            session = run(args.port, args.record_dir, probe_ms=10, duration_s=args.collect)
            packets = session / "packets.jsonl"
        prepare(packets, args.labels, args.max_age_ms, args.min_valid, args.phase)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
