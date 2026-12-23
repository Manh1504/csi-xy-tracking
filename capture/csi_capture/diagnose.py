"""Offline signal quality checks; no position labels required."""

import argparse
import csv
from pathlib import Path

import numpy as np

from .frame import LLTF47_INDICES
from .process import load_packets, phase_features, synchronized_grid


def phase_jump(phase, good):
    jump = np.abs(np.angle(np.exp(1j * np.diff(phase, axis=0))))
    return np.where(good, np.rad2deg(jump), np.nan)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packets")
    parser.add_argument("--tones-csv", type=Path)
    args = parser.parse_args()
    streams, counts = load_packets(args.packets)
    if set(streams) != {1, 2}:
        parser.error("recording must contain usable streams from both boards")
    print("Packet counts:", counts)
    bins = np.where(LLTF47_INDICES < 32, LLTF47_INDICES, LLTF47_INDICES - 64)
    order = np.argsort(bins)
    adjacent = np.flatnonzero(np.diff(bins[order]) == 1)
    left, right = order[adjacent], order[adjacent + 1]
    rows = []
    for node, s in streams.items():
        good = s.amplitude > 0
        dt = np.diff(s.t)
        if not len(dt):
            parser.error(f"at least two packets are required for board {node}")
        close = ((dt > 0) & (dt <= .020))[:, None]
        valid_pairs = close & good[1:] & good[:-1]
        raw = phase_jump(s.phase, valid_pairs)
        # A zero-I/Q tone has undefined phase and can also affect the fitted trend.
        full = good.all(axis=1)
        fair = valid_pairs & (full[1:] & full[:-1])[:, None]
        sin, cos = phase_features(s.phase)
        detrended = phase_jump(np.arctan2(sin, cos), fair)
        pair_ok = good[:, left] & good[:, right]
        diff = phase_jump(s.phase[:, right] - s.phase[:, left], close & pair_ok[1:] & pair_ok[:-1])
        zeros = 100 * (~good).mean(0)
        print(f"Board {node}: {s.rate_hz():.1f} Hz, RSSI median {np.median(s.rssi):.0f} dBm, "
              f"gap p99/max {1000*np.percentile(dt, 99):.1f}/{1000*dt.max():.0f} ms")
        print(f"  Zero I/Q: {(zeros > 0).sum()}/47 bins ever zero, "
              f"worst bin {bins[zeros.argmax()]:+d} ({zeros.max():.2f}%), "
              f"frames with any zero {100*(~full).mean():.2f}%")
        if fair.any():
            print(f"  Median phase change, matched valid pairs <=20 ms ({int((fair.any(1)).sum())} packet pairs): "
                  f"raw {np.median(raw[fair]):.1f} deg, current detrend {np.median(detrended[fair]):.1f} deg")
        if np.isfinite(diff).any():
            print(f"  Adjacent-tone phase difference: median change {np.nanmedian(diff):.1f} deg (different feature)")
        for i, tone in enumerate(bins):
            r, d = raw[fair[:, i], i], detrended[:, i]
            rows.append((node, tone, zeros[i], np.median(s.amplitude[:, i]),
                         np.nanmedian(r) if np.isfinite(r).any() else "",
                         np.nanmedian(d) if np.isfinite(d).any() else ""))

    for max_gap_ms in (20, 50, 100, 250):
        sync = synchronized_grid(streams, rate_hz=100, max_gap_s=max_gap_ms / 1000)
        valid = sync["valid"].all(axis=0)
        starts = np.arange(0, len(valid) - 99, 10)
        if not len(starts):
            parser.error("at least 1 second of overlapping streams is required")
        invalid_prefix = np.r_[0, np.cumsum(~valid)]
        accepted = starts[invalid_prefix[starts + 100] == invalid_prefix[starts]]
        print(f"Age limit {max_gap_ms:3d} ms: {100*valid.mean():5.1f}% grid points valid; "
              f"{len(accepted)}/{len(starts)} windows valid ({100*len(accepted)/len(starts):.1f}%)")
        if max_gap_ms == 50 and len(accepted):
            for node, s in streams.items():
                ids = np.searchsorted(s.t, sync["t"], side="right") - 1
                changes = np.r_[0, np.cumsum(np.diff(ids) != 0)]
                unique = 1 + changes[accepted + 99] - changes[accepted]
                print(f"  Board {node}: distinct packets per 100 grid points, "
                      f"median {np.median(unique):.0f}, p10 {np.percentile(unique, 10):.0f}")
    if args.tones_csv:
        with args.tones_csv.open("w", newline="", encoding="utf-8") as out:
            writer = csv.writer(out)
            writer.writerow(("board", "fft_bin", "zero_iq_pct", "median_amplitude",
                             "median_raw_jump_deg", "median_detrended_jump_deg"))
            writer.writerows(rows)


if __name__ == "__main__":
    main()
