"""Single-producer, ordered SQLite batches. State.cv protects the queue and counters."""
from collections import deque
from contextlib import closing
import sqlite3
import threading
import time

INSERT = """INSERT INTO coordinates
(sample_id,camera_id,frame_id,timestamp_ms,recorded_at_ms,track_id,x_m,y_m,calibration_id,source_epoch,posture,motion,position_source)
VALUES (:sample_id,:camera_id,:frame_id,:timestamp_ms,:recorded_at_ms,:track_id,:x_m,:y_m,:calibration_id,:source_epoch,:posture,:motion,:position_source)"""


class Recorder:
    capacity = 256  # frames, including the in-flight batch

    def __init__(self, state):
        self.state = state
        self.frames = deque()
        self.error = None
        self.closing = False
        self.last_ms = self.max_ms = self.slow = self.waits = 0
        self.thread = threading.Thread(target=self.run, name="coordinate-writer", daemon=True)

    def room(self):
        # Called with cv held. Release it while applying backpressure.
        s = self.state
        if len(self.frames) >= self.capacity:
            self.waits += 1
        while len(self.frames) >= self.capacity and not (self.error or self.closing or s.stop.is_set()):
            s.cv.wait(.1)
        if self.error:
            raise RuntimeError("Coordinate storage failed: " + self.error)
        return not (self.closing or s.stop.is_set())

    def write(self, db, batch):
        with db:
            db.executemany(INSERT, batch)

    def run(self):
        s = self.state
        try:
            with closing(s.connect()) as db:
                db.execute("PRAGMA synchronous=FULL")
                while True:
                    with s.cv:
                        s.cv.wait_for(lambda: self.frames or self.closing)
                        if not self.frames:
                            return
                        deadline = self.frames[0][0] + .08
                        s.cv.wait_for(lambda: self.closing or len(self.frames) >= 16,
                                      timeout=max(0, deadline-time.monotonic()))
                        n = min(32, len(self.frames))
                        batch = [r for i in range(n) for r in self.frames[i][1]]
                    start = time.monotonic()
                    for attempt in range(3):
                        try:
                            self.write(db, batch)
                            break
                        except sqlite3.OperationalError as exc:
                            if getattr(exc, 'sqlite_errorcode', None) not in (5, 6) or attempt == 2:
                                raise
                            time.sleep(.05 * (attempt+1))
                    elapsed = round((time.monotonic()-start)*1000)
                    with s.cv:
                        for _ in range(n):
                            self.frames.popleft()
                        s.recorded_rows += len(batch)
                        self.last_ms = elapsed
                        self.max_ms = max(elapsed, self.max_ms)
                        self.slow += int(elapsed >= 100)
                        s.cv.notify_all()
                    if elapsed >= 100:
                        print(f"SLOW_SQLITE frame={batch[-1]['frame_id']} ms={elapsed} rows={len(batch)}",flush=True)
        except Exception as exc:
            with s.cv:
                self.error = type(exc).__name__ + ": " + str(exc)[:120]
                s.status = "storage_error"
                s.packet = None
                s.cv.notify_all()
            print("STORAGE_ERROR", self.error, flush=True)

    def close(self):
        with self.state.cv:
            self.closing = True
            self.state.cv.notify_all()
        self.thread.join(7)
        if self.thread.is_alive() or self.error:
            raise RuntimeError(f"Unflushed coordinate frames: {len(self.frames)} ({self.error})")
