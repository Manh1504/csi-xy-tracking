import csv
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from csi_capture import pipeline
from csi_capture.process import BoardStream


def camera_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(("timestamp_unix_s", "x_m", "y_m"))
        writer.writerows(rows)


def test_match_labels_handles_gaps_and_missing_frames(tmp_path):
    path = tmp_path / "camera.csv"
    camera_csv(path, [(10, 0, 0), (10.1, 1, 2), (10.15, "", ""), (10.2, 2, 4), (11, 3, 6)])
    xy = pipeline.match_labels(path, np.array([9, 10, 10.05, 10.125, 10.15, 10.175, 10.5, 12]))
    assert np.allclose(xy[1:3], [[0, 0], [0.5, 1]])
    assert np.isnan(xy[[0, 3, 4, 5, 6, 7]]).all()


def test_prepare_exports_masks_and_endpoint_labels(tmp_path, monkeypatch):
    grid = 100 + np.arange(140) / 100
    amp = np.ones((2, 140, 47), np.float32)
    amp[0, 3, 0] = 0
    valid = np.ones((2, 140), bool)
    valid[1, 5] = False
    streams = {b: BoardStream(b, str(b), grid, None, None, None, None, None) for b in (1, 2)}
    monkeypatch.setattr(pipeline, "load_packets", lambda path: (streams, {}))
    sync = dict(t=grid, amplitude=amp, phase=np.zeros_like(amp), valid=valid)
    monkeypatch.setattr(pipeline, "synchronized_grid", lambda *a, **kw: sync)
    cam = tmp_path / "camera.csv"
    camera_csv(cam, [(grid[99], 1, 2), (grid[139], 3, 4)])
    output = pipeline.prepare(tmp_path / "packets.jsonl", cam)
    with np.load(output) as data:
        assert data["x"].shape == (2, 6, 100, 47)
        assert np.isfinite(data["x"]).all()
        assert np.allclose(data["y_xy_m"], [[1, 2], [3, 4]])
        assert not data["tone_valid"][0, 0, 3, 0]
        assert not data["sample_valid"][0, 1, 5]
        assert not data["x"][0, :3, 3, 0].any()
        assert not data["x"][0, 3:, 5].any()
    assert json.loads(output.with_suffix(".json").read_text())["usable_csi_windows"] == 3
