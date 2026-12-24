"""Board presence is independent of recording and inference history."""

import threading
import time

from capture.csi_capture.frame import FrameError, lltf47
from capture.csi_capture.pipeline import BOARDS

WINDOW_MS = 2000


def usable_sample(frame):
    if frame is not None and frame.node_id in BOARDS and frame.from_associated_ap:
        try:
            return lltf47(frame)
        except FrameError:
            pass
    return None


class BoardStatus:
    def __init__(self):
        self._lock = threading.Lock()
        self._rows = {
            board: dict(board_id=board, packets=0, usable_packets=0, last_seen_ms=None,
                        last_usable_ms=None, peer_ip=None)
            for board in BOARDS
        }
        self._last_seen = {}

    def observe(self, board, usable, now, received_at_ns, peer_ip):
        if board not in self._rows:
            return
        stamp = received_at_ns // 1_000_000
        with self._lock:
            row = self._rows[board]
            row.update(packets=row["packets"] + 1, last_seen_ms=stamp, peer_ip=peer_ip)
            self._last_seen[board] = now
            if usable:
                row.update(usable_packets=row["usable_packets"] + 1, last_usable_ms=stamp)

    def snapshot(self):
        with self._lock:
            now = time.monotonic()
            boards = []
            for board, row in self._rows.items():
                seen = self._last_seen.get(board)
                age = None if seen is None else max(0., now - seen)
                boards.append({**row, "age_ms": None if age is None else int(age * 1000),
                               "online": age is not None and age < WINDOW_MS / 1000})
        return {"both_online": all(row["online"] for row in boards),
                "window_ms": WINDOW_MS, "boards": boards}
