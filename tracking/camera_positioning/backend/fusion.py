"""Join a camera frame to recent CSI in a confirmed shared floor frame."""
import math

MAX_GAP_MS = 150
CSI_MAX_AGE_MS = 1000
CAMERA_MAX_AGE_MS = 1500
CSI_STATES = {"running", "waiting_csi", "model_missing", "model_error", "source_unavailable", "disabled", "idle"}


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def xy(row):
    return isinstance(row, dict) and all(finite(row.get(axis)) for axis in ("x_m", "y_m"))


def fresh(timestamp, now, max_age):
    return type(timestamp) is int and 0 <= now - timestamp <= max_age


def combine(camera, csi, now, shared_frame):
    status = csi.get("status")
    status = status if isinstance(status, str) and status in CSI_STATES else "source_unavailable"
    recording = csi.get("recording")
    recording = recording if isinstance(recording, dict) else None
    if recording and recording.get("active") is False and not recording.get("error"):
        status = "idle"
    samples = csi.get("samples")
    recent = []
    if status == "running":
        if isinstance(samples, list):
            recent = [{k: row[k] for k in ("timestamp_ms", "x_m", "y_m")}
                      for row in samples if xy(row) and fresh(row.get("timestamp_ms"), now, CSI_MAX_AGE_MS)]
        if not recent:
            status = "stale"
    latest = max(recent, key=lambda p: p["timestamp_ms"], default=None)
    result = {**camera, "recording": recording, "csi": {"status": status, "position": latest, "aligned": shared_frame},
              "fusion": {"status": "csi_idle" if status == "idle" else "camera_unavailable", "position": None}}
    fused = result["fusion"]
    stamp = camera.get("timestamp_ms")
    if camera.get("status") in ("running", "uncalibrated", "calibration_mismatch") and not fresh(stamp, now, CAMERA_MAX_AGE_MS):
        result.update(status="stale", records=[], image_jpeg=None, unchanged=False)
        return result
    if camera.get("status") != "running" or status == "idle":
        return result
    rows = camera.get("records")
    if (camera.get("detected_people") != 1 or not isinstance(rows, list) or len(rows) != 1
            or not xy(rows[0]) or rows[0].get("timestamp_ms") != stamp
            or rows[0].get("frame_id") != camera.get("frame_id")):
        fused["status"] = "camera_ambiguous"
    elif not latest:
        fused["status"] = "csi_unavailable"
    elif not shared_frame:
        fused["status"] = "frame_unconfirmed"
    else:
        peer = min(recent, key=lambda p: (abs(p["timestamp_ms"] - stamp), -p["timestamp_ms"]))
        gap = abs(peer["timestamp_ms"] - stamp)
        if gap > MAX_GAP_MS:
            fused.update(status="out_of_sync", delta_ms=gap)
            return result
        cal = camera.get("calibration")
        if not isinstance(cal, dict):
            fused["status"] = "out_of_bounds"
            return result
        width, depth = cal.get("width_m"), cal.get("depth_m")
        cam = rows[0]
        if (not finite(width) or not finite(depth) or min(width, depth) <= 0 or not
                all(0 <= point["x_m"] <= width and 0 <= point["y_m"] <= depth for point in (cam, peer))):
            fused["status"] = "out_of_bounds"
            return result
        fused.update(status="merged", delta_ms=gap, csi_timestamp_ms=peer["timestamp_ms"],
                     distance_m=math.hypot(cam["x_m"] - peer["x_m"], cam["y_m"] - peer["y_m"]),
                     position={"timestamp_ms": stamp, "x_m": (cam["x_m"] + peer["x_m"]) / 2,
                               "y_m": (cam["y_m"] + peer["y_m"]) / 2})
    return result
