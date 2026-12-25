"""Per-track shoulder height above a recently observed floor point, in pixels."""
from collections import deque
from dataclasses import dataclass, field
from math import isfinite, hypot
from statistics import median


def shoulders(pose):
    if not pose or len(pose) < 7:
        return None
    a, b = pose[5:7]
    if any(len(p) < 3 or not all(map(isfinite, p[:3])) or p[2] < .55 for p in (a, b)):
        return None
    span = hypot(a[0]-b[0], a[1]-b[1])
    if span < 8 or abs(a[1]-b[1]) > .4*span:
        return None
    return ((a[0]+b[0])/2, (a[1]+b[1])/2, span)


@dataclass
class HeightHistory:
    anchors: deque = field(default_factory=lambda: deque(maxlen=9))
    samples: deque = field(default_factory=lambda: deque(maxlen=9))
    votes: deque = field(default_factory=lambda: deque(maxlen=8))
    label: str = "unknown"

    def update(self, ob, ts):
        # Never learn from holds, predictions or the bottom of a cropped box.
        point = ob.get("shoulders")
        foot = ob.get("foot")
        observed = ob["posture"]
        raw = ob.get("pose_label", "unknown")
        # Keep a second, local shoulder baseline for confirmed poses where
        # only one leg was visible. It can confirm stability, never a transition.
        if raw not in ("unknown", self.label):
            self.samples.clear()
            self.anchors.clear()
            self.votes.clear()
        for history, lifetime in ((self.samples, 8000), (self.anchors, 30000)):
            while history and ts-history[0][0] > lifetime:
                history.popleft()
        if raw != "unknown" or ob.get("reason") != "ankles hidden" or not point:
            self.votes.clear()
            if observed != "unknown" and point and ob.get("position_source") == "ankles":
                self.label = observed
                if self.anchors and ts-self.anchors[-1][0] > 450:
                    self.anchors.clear()
                self.anchors.append((ts, *point))
                if foot and foot[1] > point[1]:
                    if self.samples and ts-self.samples[-1][0] > 450:
                        self.samples.clear()
                    self.samples.append((ts, *point, foot[1]))
            return
        vote = None
        cx, cy, width = point
        if len(self.samples) >= 3:
            _, x, y, span, floor = map(median, zip(*self.samples))
            height = floor-y
            if height >= span and abs(cx-x) <= 1.2*span and .75 <= width/span <= 1.25:
                ratio = (floor-cy)/height
                if .88 <= ratio <= 1.12:
                    vote = self.label
                elif self.label == "standing" and .52 <= ratio <= .78:
                    vote = "sitting"
                elif self.label == "sitting" and 1.28 <= ratio <= 1.85:
                    vote = "standing"
            reference = self.samples[-1][0]
        elif len(self.anchors) >= 3:
            _, x, y, span = map(median, zip(*self.anchors))
            if abs(cx-x) <= .65*span and abs(cy-y) <= .28*span and .80 <= width/span <= 1.2:
                vote = self.label
            reference = self.anchors[-1][0]
        if not vote or (vote == "standing" and ob.get("posture_hint") == "possibly_sitting"):
            self.votes.clear()
            return
        if self.votes and (self.votes[-1][1] != vote or ts-self.votes[-1][0] > 300):
            self.votes.clear()
        self.votes.append((ts, vote))
        if len(self.votes) >= 3 and ts-self.votes[0][0] >= 100:
            ob.update(display_posture=vote, posture_display_source="height",
                      posture_display_observed_at_ms=reference)
