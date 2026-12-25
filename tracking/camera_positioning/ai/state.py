"""One source, latest-frame snapshots, and durable per-run coordinate history."""
import base64
from ai.storage import Recorder, INSERT
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from ai.geometry import Geometry
from ai.activity import PREDICTION_MS, POSTURE_HOLD_MS
from shared.http import now_ms

STALE_MS = 2000

def iso(ts):
    return datetime.fromtimestamp(ts/1000, timezone.utc).isoformat(timespec="milliseconds") if ts is not None else None

class State:
    def __init__(self, results_dir, calibration_file):
        self.cv = threading.Condition(threading.RLock())
        self.stop = threading.Event()
        self.run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        self.dir = Path(results_dir)/self.run_id
        self.dir.mkdir(parents=True)
        self.path = self.dir/"coordinates.sqlite3"
        self.calibration_file = Path(calibration_file)
        self.geom = None
        if self.calibration_file.exists():
            self.geom = Geometry.from_document(json.loads(self.calibration_file.read_text()))
        self.raw = None  # (frame ID, receive timestamp, epoch, frame)
        self.epoch = 0
        self.frame_id = -1
        self.packet = None  # (metadata, JPEG bytes)
        self.status = "starting"
        self.model_error = False
        self.processed_frames = 0
        self.recorded_rows = 0
        self.issued = 0
        self.recorder = None
        self.timings = {}
        with closing(self.connect()) as db:
            db.executescript("""PRAGMA journal_mode=WAL;
              CREATE TABLE coordinates (
                sample_id INTEGER PRIMARY KEY, camera_id TEXT NOT NULL, frame_id INTEGER NOT NULL,
                timestamp_ms INTEGER NOT NULL, recorded_at_ms INTEGER NOT NULL,
                track_id INTEGER NOT NULL, x_m REAL NOT NULL, y_m REAL NOT NULL,
                calibration_id TEXT NOT NULL, source_epoch INTEGER NOT NULL,
                posture TEXT NOT NULL, motion TEXT NOT NULL, position_source TEXT NOT NULL);
              CREATE TABLE calibrations (calibration_id TEXT PRIMARY KEY, document TEXT NOT NULL);
            """)
            if self.geom:
                self._save_calib_db(db,self.geom)
            db.commit()
    def start_recorder(self):
        with self.cv:
            if self.recorder is not None:
                raise RuntimeError("Recorder already running")
            self.recorder = Recorder(self)
            self.recorder.thread.start()

    def diagnostics(self):
        with self.cv:
            w = self.recorder
            return dict(self.timings, raw_frame_id=self.frame_id,
                        raw_age_ms=max(0, now_ms()-self.raw[1]) if self.raw else None,
                        pending_rows=self.issued-self.recorded_rows,
                        pending_frames=len(w.frames) if w else 0,
                        oldest_pending_ms=round((time.monotonic()-w.frames[0][0])*1000) if w and w.frames else 0,
                        storage_error=w.error if w else None, write_ms=w.last_ms if w else None,
                        max_write_ms=w.max_ms if w else None, slow_batches=w.slow if w else 0,
                        queue_waits=w.waits if w else 0, version="camera-v4")

    def connect(self):
        db=sqlite3.connect(self.path,timeout=5)
        db.row_factory=sqlite3.Row
        return db
    def _save_calib_db(self,db,geom):
        db.execute("INSERT OR IGNORE INTO calibrations VALUES (?,?)",(geom.id,json.dumps(geom.document())))
    def new_source(self):
        with self.cv:
            self.epoch+=1
            self.raw=self.packet=None
            self.status="starting"
            self.cv.notify_all()
            return self.epoch
    def lost(self):
        with self.cv:
            self.raw=self.packet=None
            self.status="source_lost"
            self.cv.notify_all()
    def raw_frame(self, frame, epoch, timestamp=None):
        with self.cv:
            if epoch!=self.epoch:
                return
            self.frame_id+=1
            self.raw=(self.frame_id, timestamp if timestamp is not None else now_ms(), epoch, frame)
            self.cv.notify_all()
    def next_frame(self, last_id):
        with self.cv:
            self.cv.wait_for(lambda:self.stop.is_set() or (self.raw is not None and self.raw[0]!=last_id),timeout=.5)
            if self.stop.is_set() or self.raw is None or self.raw[0]==last_id:
                return None
            return self.raw,self.geom
    def current_raw(self):
        with self.cv:
            if self.raw is None or now_ms()-self.raw[1]>STALE_MS:
                return None
            return self.raw
    def base(self):
        return dict(run_id=self.run_id,camera_id="usb01",coordinate_unit="meter",
                    calibration_status="test" if self.geom else "missing",
                    calibration_id=self.geom.id if self.geom else None,
                    calibration=self.geom.document() if self.geom else None,
                    source_epoch=self.epoch,
                    timestamp_definition="UTC USB frame read completion, not sensor exposure",
                    processed_frames=self.processed_frames,recorded_rows=self.recorded_rows)
    def snapshot(self):
        with self.cv:
            state=self.base()
            if self.packet is not None:
                state.update(self.packet[0])
            else:
                state.update(status=self.status,frame_id=None,timestamp_ms=None,captured_at=None,records=[],people=[],predicted_tracks=[])
            state["processed_frames"]=self.processed_frames
            state["recorded_rows"]=self.recorded_rows
            ts=state["timestamp_ms"]
            state["frame_age_ms"]=max(0,now_ms()-ts) if ts is not None else None
            if self.current_raw() is None or (ts is not None and state["frame_age_ms"]>STALE_MS):
                if self.status not in ("starting","source_lost","model_error"):
                    state["status"]="stale"
                else:
                    state["status"]=self.status
                state.update(records=[],people=[],predicted_tracks=[])
            # A stalled inference loop must not display a prediction beyond its TTL,
            # even while the last measured frame is still considered fresh.
            state["predicted_tracks"]=[p for p in state.get("predicted_tracks",[])
                if 0<=now_ms()-p["last_observed_at_ms"]<=PREDICTION_MS]
            # Do not extend a held label if inference stalls on an old frame.
            current=now_ms()
            state["people"]=[
                dict(p, display_posture="unknown", posture_display_source="unknown",
                     posture_display_observed_at_ms=None)
                if p.get("posture_display_source")=="held" and
                   (p.get("posture_display_observed_at_ms") is None or
                    not 0<=current-p["posture_display_observed_at_ms"]<=POSTURE_HOLD_MS)
                else p for p in state.get("people",[])
            ]
            if self.model_error:
                state.update(status="model_error",records=[],people=[],predicted_tracks=[])
            if self.recorder and self.recorder.error:
                state.update(status="storage_error", records=[], people=[], predicted_tracks=[])
            return state
    def set_model_error(self):
        with self.cv:
            self.model_error=True
            self.packet=None
            self.status="model_error"
            self.cv.notify_all()
    def calibrate(self, body):
        with self.cv:
            raw=self.current_raw()
            if (raw is None or body.get("run_id")!=self.run_id or body.get("source_epoch")!=self.epoch):
                raise ValueError("Camera changed or unavailable; freeze a new frame")
            h,w=raw[3].shape[:2]
            if body.get("image_size")!=[w,h]:
                raise ValueError("Camera resolution changed; freeze a new frame")
            g=Geometry([w,h],body["points"],body["width_m"],body["depth_m"],uuid.uuid4().hex)
            self.calibration_file.parent.mkdir(parents=True,exist_ok=True)
            temp=self.calibration_file.with_suffix(".tmp")
            temp.write_text(json.dumps(g.document(),indent=2),encoding="utf-8")
            with closing(self.connect()) as db:
                self._save_calib_db(db,g)
                db.commit()
            temp.replace(self.calibration_file)
            self.geom=g
            self.packet=None
            self.status="starting"
            self.cv.notify_all()
            return g.document()
    def publish(self, db, raw, geom, observations, jpeg, status, predicted=()):
        fid,ts,epoch,frame=raw
        with self.cv:
            if self.recorder and not self.recorder.room():
                return False
            # Reject an inference that completed after source/calibration change.
            if self.raw is None or self.epoch!=epoch or self.geom is not geom or now_ms()-ts>STALE_MS:
                return False
            rows=[]
            recorded=now_ms()
            if status=="running" and geom:
                for obs in observations:
                    if obs["xy"] is None or obs["track_id"] is None or obs.get("position_source")=="prediction":
                        continue
                    x,y=obs["xy"]
                    record=dict(camera_id="usb01",frame_id=fid,timestamp_ms=ts,
                       recorded_at_ms=recorded,track_id=obs["track_id"],x_m=x,y_m=y,
                       calibration_id=geom.id,source_epoch=epoch,
                       posture=obs.get("posture","unknown"),motion=obs.get("motion","unknown"),
                       position_source=obs.get("position_source","unknown"))
                    rows.append(dict(sample_id=self.issued+len(rows)+1,captured_at=iso(ts),**record))
            if rows:
                if self.recorder:
                    self.recorder.frames.append((time.monotonic(), [r.copy() for r in rows]))
                else:
                    with db:
                        db.executemany(INSERT, rows)
                    self.recorded_rows+=len(rows)
                self.issued+=len(rows)
            self.processed_frames+=1
            self.status=status
            h,w=frame.shape[:2]
            people=[dict(track_id=o["track_id"],posture=o.get("posture","unknown"),
                         display_posture=o.get("display_posture",o.get("posture","unknown")),
                         posture_display_source=o.get("posture_display_source","unknown"),
                         posture_display_observed_at_ms=o.get("posture_display_observed_at_ms"),
                         motion=o.get("motion","unknown"),confidence=o.get("confidence"),
                         posture_hint=o.get("posture_hint") if o.get("posture","unknown")=="unknown" else None,
                         x_m=o["xy"][0] if o["xy"] is not None else None,
                         y_m=o["xy"][1] if o["xy"] is not None else None,
                         position_source=o.get("position_source","unknown") if o["xy"] is not None else None,
                         reason=o.get("reason","")) for o in observations]
            self.packet=(dict(self.base(),status=status,frame_id=fid,timestamp_ms=ts,captured_at=iso(ts),
                              image_size=[w,h],records=rows,people=people,
                              predicted_tracks=list(predicted) if status=="running" else [],detected_people=len(observations)),jpeg)
            self.cv.notify_all()
            return True
    def view(self, after, wait):
        with self.cv:
            self.cv.wait_for(lambda:self.stop.is_set() or self.packet is None or
                             self.packet[0]["frame_id"]!=after or self.snapshot()["status"]=="stale",timeout=wait)
            snap=self.snapshot()
            if self.packet is None or snap["status"] not in ("running","uncalibrated","calibration_mismatch"):
                return dict(snap,image_jpeg=None)
            if snap["frame_id"]==after:
                return dict(snap,image_jpeg=None,unchanged=True)
            jpeg=self.packet[1]
        return dict(snap,image_jpeg=base64.b64encode(jpeg).decode("ascii"))
    def image(self):
        with self.cv:
            snap=self.snapshot()
            if self.packet is None or snap["status"] not in ("running","uncalibrated","calibration_mismatch"):
                return None
            return snap,self.packet[1]
    def history(self,after,limit):
        with closing(self.connect()) as db:
            rows=[dict(row, captured_at=iso(row["timestamp_ms"])) for row in db.execute(
                "SELECT * FROM coordinates WHERE sample_id>? ORDER BY sample_id LIMIT ?",(after,limit+1))]
        more=len(rows)>limit
        rows=rows[:limit]
        snap=self.snapshot()
        return dict(run_id=self.run_id,camera_id="usb01",coordinate_unit="meter",status=snap["status"],
                   calibration_status=snap["calibration_status"],calibration_id=snap["calibration_id"],
                   records=rows,has_more=more,next_after_id=rows[-1]["sample_id"] if rows else after)
