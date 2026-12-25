"""Conservative pose labels and short-lived, display-only position estimates."""
from collections import deque
from dataclasses import dataclass, field
import math
from statistics import median
from ai.height import HeightHistory

KEYPOINT_CONFIDENCE = .55
PREDICTION_MS = 600
MEMORY_MS = 2500
POSTURE_HOLD_MS = 700

def angle(a,b,c):
    u=(a[0]-b[0],a[1]-b[1]); v=(c[0]-b[0],c[1]-b[1])
    n=math.hypot(*u)*math.hypot(*v)
    if n<1e-6:
        return None
    return math.degrees(math.acos(max(-1.,min(1.,(u[0]*v[0]+u[1]*v[1])/n))))

def posture_from_pose(points):
    if points is None or len(points)<17:
        return "unknown"
    votes=[]
    weak_sitting=0
    for indexes in ((5,11,13,15),(6,12,14,16)):
        joints=[points[i] for i in indexes]
        if any(len(p)<3 or not all(math.isfinite(float(v))
               for v in p[:3]) for p in joints):
            continue

        shoulder,hip,knee,ankle=joints

        if min(shoulder[2],hip[2],knee[2])<KEYPOINT_CONFIDENCE:
            continue
        if ankle[2]<.35:
            continue

        hip_a=angle(shoulder,hip,knee)
        knee_a=angle(hip,knee,ankle)

        if hip_a is None or knee_a is None:
            continue

        bent=55<=hip_a<=135 and 50<=knee_a<=135

        if ankle[2]<KEYPOINT_CONFIDENCE:
            if bent:
                weak_sitting+=1
            continue

        if hip_a>=145 and knee_a>=145:
            votes.append("standing")
        elif bent:
            votes.append("sitting")
        else:
            votes.append("unknown")

    if votes:
        if all(v=="sitting" for v in votes):
            return "sitting"
        if all(v=="standing" for v in votes) and not weak_sitting:
            return "standing"
        return "unknown"

    return "sitting" if weak_sitting==2 else "unknown"

def partial_pose_hint(points):
    """A bent hip with missing legs is only a hint, not a seated label."""
    if points is None or len(points)<17:
        return None
    votes=[]
    for indexes in ((5,11,13),(6,12,14)):
        joints=[points[i] for i in indexes]
        if any(len(p)<3 or not all(math.isfinite(float(v)) for v in p[:3])
               or p[2]<KEYPOINT_CONFIDENCE for p in joints):
            continue
        a=angle(*joints)
        if a is not None:
            votes.append(65<=a<=135)
    return "possibly_sitting" if votes and all(votes) else None

@dataclass
class Track:
    last_seen: int
    height: HeightHistory = field(default_factory=HeightHistory)
    posture: str = "unknown"
    candidate: str = "unknown"
    candidate_since: int = 0
    candidate_count: int = 0
    last_confirmed_posture: str = "unknown"
    last_confirmed_posture_ms: int | None = None
    samples: deque = field(default_factory=deque)
    motion: str = "unknown"
    last_xy: tuple | None = None
    last_measurement: int | None = None
    velocity: tuple = (0.,0.)
    prediction_blocked: bool = False

def velocity(samples):
    """Median of long-baseline slopes. Only the motion decision uses this filter."""
    points = list(samples)
    pairs = [(a,b) for a in points[:3] for b in points[-3:] if b[0]-a[0] >= 300]
    return tuple(median((b[1][i]-a[1][i])*1000/(b[0]-a[0]) for a,b in pairs)
                 for i in (0,1))


class Activity:
    def __init__(self):
        self.tracks={}

    def update(self, observations, ts, geom):
        """Mutates visible observations; returns only speculative display positions."""
        visible_by_id={o["track_id"]:o for o in observations}
        for ob in observations:
            tid=ob["track_id"]
            ob.update(posture="unknown",motion="unknown",display_posture="unknown",
                      posture_display_source="unknown",posture_display_observed_at_ms=None)
            if tid is None:
                continue
            t=self.tracks.get(tid)
            if t is None or ts<t.last_seen or ts-t.last_seen>MEMORY_MS:
                t=self.tracks[tid]=Track(ts)
            # Do not transfer a pose or velocity across a long absence or a jump.
            point = ob.get("xy")
            gap = ts-t.last_measurement if t.last_measurement is not None else None
            if (ts-t.last_seen > 700 or
                (point is not None and t.last_xy is not None and gap is not None and
                 0 <= gap <= 700 and math.dist(point,t.last_xy) > .40 + .003*gap)):
                t=self.tracks[tid]=Track(ts)
            t.last_seen=ts
            label=ob.get("pose_label","unknown")
            if label!=t.candidate:
                t.candidate=label; t.candidate_since=ts; t.candidate_count=1
            else:
                t.candidate_count+=1
            # Never present an old known posture as a current measurement when joints disappear.
            if label=="unknown":
                t.posture="unknown"
            elif t.candidate_count>=3 and ts-t.candidate_since>=200:
                t.posture=label
            ob["posture"]=t.posture if label==t.posture else "unknown"
            # Keep display separate from current evidence used for records and training.
            if ob["posture"] in ("standing", "sitting"):
                t.last_confirmed_posture=ob["posture"]
                t.last_confirmed_posture_ms=ts
                ob.update(display_posture=ob["posture"],posture_display_source="observed",
                          posture_display_observed_at_ms=ts)
            elif (label in ("standing", "sitting") and label!=t.last_confirmed_posture):
                # Contradictory pose evidence invalidates the previous display immediately.
                t.last_confirmed_posture="unknown"
                t.last_confirmed_posture_ms=None
            elif (t.last_confirmed_posture_ms is not None and
                  0<=ts-t.last_confirmed_posture_ms<=POSTURE_HOLD_MS):
                ob.update(display_posture=t.last_confirmed_posture,posture_display_source="held",
                          posture_display_observed_at_ms=t.last_confirmed_posture_ms)
            t.height.update(ob, ts)
            xy=ob.get("xy")
            if xy is not None and ob.get("position_source")=="ankles":
                if t.last_measurement is not None and (ts<=t.last_measurement or ts-t.last_measurement>700):
                    t.samples.clear();t.motion="unknown";t.velocity=(0.,0.)
                t.samples.append((ts,xy))
                while t.samples and ts-t.samples[0][0]>1000:
                    t.samples.popleft()
                # A displacement over multiple frames is more robust than frame-to-frame speed.
                if len(t.samples)>=3 and ts-t.samples[0][0]>=500:
                    vx,vy=velocity(t.samples)
                    speed=math.hypot(vx,vy)
                    if speed>3.0:
                        # Suspected ID swap, mistracked feet or jump: discard motion evidence.
                        t.samples.clear();t.samples.append((ts,xy))
                        t.motion="unknown"; t.velocity=(0.,0.)
                    elif ob["posture"]=="sitting":
                        t.motion="stationary" if speed<=.20 else "unknown"
                        t.velocity=(0.,0.)
                    else:
                        # Motion is independent of posture. A moving track with ambiguous
                        # pose is "moving", not confidently "walking".
                        if speed>=.35:
                            t.motion="walking" if ob["posture"]=="standing" else "moving"
                            t.velocity=(vx,vy)
                        elif speed<=.18:
                            t.motion="stationary";t.velocity=(0.,0.)
                        elif t.motion in ("walking","moving"):
                            t.motion="walking" if ob["posture"]=="standing" else "moving"
                        elif t.motion!="stationary":
                            t.motion="unknown";t.velocity=(0.,0.)
                if ob["posture"]=="sitting" and t.motion in ("walking","moving"):
                    t.motion="unknown"; t.velocity=(0.,0.)
                t.last_xy=xy;t.last_measurement=ts
                t.prediction_blocked=False
                ob["motion"]=t.motion
            elif ob.get("reason")!="ankles hidden":
                # A known out-of-ROI point, clipped box or incompatible calibration is not occlusion.
                t.last_xy=None;t.last_measurement=None;t.samples.clear()
                t.motion="unknown";t.velocity=(0.,0.)
        predicted=[]
        if geom is not None:
            for tid,t in list(self.tracks.items()):
                visible=visible_by_id.get(tid)
                if visible is not None and visible.get("reason")!="ankles hidden":
                    continue
                if visible and (visible.get("display_posture")=="sitting" or
                                visible.get("posture_hint")=="possibly_sitting"):
                    t.prediction_blocked=True
                if t.prediction_blocked or t.last_xy is None or t.last_measurement is None:
                    continue
                age=ts-t.last_measurement
                if not 0<age<=PREDICTION_MS:
                    continue
                x,y=t.last_xy
                if t.motion in ("walking","moving"):
                    x+=t.velocity[0]*age/1000;y+=t.velocity[1]*age/1000
                if not 0<=x<=geom.width or not 0<=y<=geom.depth:
                    continue
                # A single ankle can constrain a short prediction but cannot
                # refresh the clock, start a track or generate a measurement.
                hint=visible.get("ankle_hint") if visible else None
                if hint is not None and math.dist(hint,(x,y))<=.30:
                    x=.7*x+.3*hint[0]; y=.7*y+.3*hint[1]
                predicted.append(dict(track_id=tid,x_m=float(x),y_m=float(y),
                    posture="unknown",motion="unknown",position_source="prediction",
                    age_ms=age,last_observed_at_ms=t.last_measurement,
                    reason="ankles_hidden" if tid in visible_by_id else "not_detected"))
        for tid,t in list(self.tracks.items()):
            if ts-t.last_seen>MEMORY_MS or ts<t.last_seen:
                del self.tracks[tid]
        return predicted
