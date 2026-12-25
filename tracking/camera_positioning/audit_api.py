"""Read-only local API audit. Works before and after the activity patch."""
import argparse
from collections import Counter
from datetime import datetime
import json
import math
import statistics
import time
from urllib.request import urlopen

def summary(values):
    if not values:
        return None
    ordered=sorted(values)
    return dict(p50=round(statistics.median(ordered),1),
                p95=round(ordered[math.ceil(len(ordered)*.95)-1],1),max=round(max(ordered),1))

def audit(base, seconds=60, interval=.1):
    start=time.monotonic(); end=start+seconds
    latency=[]; ages=[]; gaps=[]; statuses=Counter(); errors=Counter()
    posture=Counter(); motion=Counter(); sources=Counter()
    success=frames=repeated=empty=bad_timestamps=regressions=0
    runs=set(); contexts=set(); previous=None; previous_ts=None; previous_arrival=None
    while time.monotonic()<end:
        t=time.monotonic()
        try:
            with urlopen(base.rstrip("/")+"/latest",timeout=3) as response:
                s=json.load(response)
            now=time.monotonic()
            latency.append((now-t)*1000); success+=1
            statuses[s.get("status","missing")]+=1
            run=s.get("run_id"); runs.add(run)
            context=(run,s.get("source_epoch"),s.get("calibration_id"))
            if s.get("status")=="running" and s.get("frame_id") is not None:
                contexts.add(context)
                fid=s["frame_id"];ts=s.get("timestamp_ms")
                key=(*context,fid)
                age=s.get("frame_age_ms")
                if isinstance(age,(float,int)) and math.isfinite(age):
                    ages.append(age)
                if key==previous:
                    repeated+=1
                else:
                    frames+=1
                    if previous is not None and key[:-1]==previous[:-1]:
                        if fid<previous[-1] or (ts is not None and previous_ts is not None and ts<previous_ts):
                            regressions+=1
                        gaps.append((now-previous_arrival)*1000)
                    previous=key;previous_ts=ts;previous_arrival=now
                    records=s.get("records",[])
                    empty+=not records
                    for r in records:
                        try:
                            stamp=datetime.fromisoformat(r["captured_at"].replace("Z","+00:00"))
                            if stamp.utcoffset() is None or abs(round(stamp.timestamp()*1000)-r["timestamp_ms"])>1 or r["timestamp_ms"]!=ts or r["frame_id"]!=fid:
                                bad_timestamps+=1
                        except (ValueError,TypeError,KeyError,AttributeError):
                            bad_timestamps+=1
                        sources[r.get("position_source","not_reported")]+=1
                    for p in s.get("people",records):
                        posture[p.get("posture","not_reported")]+=1
                        motion[p.get("motion","not_reported")]+=1
            else:
                previous=previous_ts=previous_arrival=None
        except (OSError,ValueError,KeyError,TypeError) as e:
            # No credentials, images, or individual coordinates in this report.
            errors[type(e).__name__]+=1
            previous=previous_ts=previous_arrival=None
        time.sleep(max(0,min(end-time.monotonic(),interval-(time.monotonic()-t))))
    elapsed=time.monotonic()-start
    return dict(seconds=round(elapsed,1),requests_ok=success,request_errors=dict(errors),
        statuses=dict(statuses),runs=len(runs),running_contexts=len(contexts),
        unique_running_frames=frames,observed_new_frames_per_second=round(frames/elapsed,2),
        repeated_frame_responses=repeated,no_record_frames=empty,
        http_latency_ms=summary(latency),reported_frame_age_ms=summary(ages),
        observed_new_frame_gap_ms=summary(gaps),timestamp_mismatches=bad_timestamps,
        frame_or_timestamp_regressions=regressions,posture_samples=dict(posture),
        motion_samples=dict(motion),position_sources=dict(sources))

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--base-url",default="http://127.0.0.1:28766")
    p.add_argument("--seconds",type=float,default=60)
    p.add_argument("--interval",type=float,default=.1)
    a=p.parse_args()
    if not 0<a.seconds<=3600 or not .05<=a.interval<=10:
        p.error("Invalid duration/interval")
    print(f"Sampling API for {a.seconds:g} seconds...",flush=True)
    print(json.dumps(audit(a.base_url,a.seconds,a.interval),indent=2,ensure_ascii=False))

if __name__=="__main__":
    main()
