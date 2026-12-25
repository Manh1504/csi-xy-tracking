"""Only AI talks to the USB camera; capture and inference run independently."""
import math
import os
import time
from contextlib import closing, nullcontext

from shared.http import now_ms
from ai.height import shoulders
from ai.activity import Activity, posture_from_pose, partial_pose_hint

def capture_loop(state, device, width, height, fps):
    import cv2
    while not state.stop.is_set():
        cap=None
        try:
            if os.name=="nt":
                cap=cv2.VideoCapture(int(device),cv2.CAP_DSHOW)
            else:
                cap=cv2.VideoCapture(device,cv2.CAP_V4L2)
            if not cap.isOpened():
                raise RuntimeError("USB not available")
            cap.set(cv2.CAP_PROP_FOURCC,cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH,width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT,height)
            cap.set(cv2.CAP_PROP_FPS,fps)
            cap.set(cv2.CAP_PROP_BUFFERSIZE,1)
            epoch=state.new_source()
            while not state.stop.is_set():
                read_start=time.monotonic()
                ok,frame=cap.read()
                read_ms=round((time.monotonic()-read_start)*1000,1)
                if not ok or frame is None:
                    break
                state.raw_frame(frame,epoch,now_ms())
                with state.cv:
                    state.timings.update(read_ms=read_ms,
                        max_read_ms=max(read_ms,state.timings.get("max_read_ms",0)))
        except Exception as exc:
            print("Camera read failed:",type(exc).__name__,flush=True)
        finally:
            if cap is not None:
                cap.release()
            state.lost()
        state.stop.wait(1)

def foot_point(box,mode,ankles=None):
    x1,y1,x2,y2=box
    if mode=="center":
        return ((x1+x2)/2,(y1+y2)/2)
    if mode=="ankles":
        if ankles is None or len(ankles)!=2:
            return None
        if any(not all(math.isfinite(v) for v in a) or a[2]<.55 for a in ankles):
            return None
        if any(not (x1-5<=a[0]<=x2+5 and y1-5<=a[1]<=y2+5) for a in ankles):
            return None
        return ((ankles[0][0]+ankles[1][0])/2,(ankles[0][1]+ankles[1][1])/2)
    return ((x1+x2)/2,y2)

def ankle_hint(ankles, box, geom):
    if not ankles or geom is None:
        return None
    x1,y1,x2,y2=box
    good=[a for a in ankles if len(a)>=3 and all(map(math.isfinite,a[:3]))
          and a[2]>=.7 and x1<=a[0]<=x2 and (y1+y2)/2<=a[1]<=y2]
    return geom.project(*good[0][:2]) if len(good)==1 else None


def label_slot(anchor, size, canvas, occupied):
    """Prefer a clear line above this box, keeping text below the status bar."""
    x, y = anchor
    w, h = size
    width, height = canvas
    left = max(0, min(x, width-w))
    bottom = max(0, height-h)
    first = min(34, bottom)
    for offset in range(height//h+2):
        for top in (y-4-h-offset*h, y+4+offset*h):
            if first <= top <= bottom and all(
                    left+w <= a or a+c <= left or top+h <= b or b+d <= top
                    for a,b,c,d in occupied):
                return left, top, w, h
    return left, min(bottom, max(first, y-h)), w, h


def render(cv2,frame,obs,geom,status,fid,predicted=()):
    import numpy as np
    h,w=frame.shape[:2]
    scale=min(1.,1280/w,720/h)
    img=cv2.resize(frame,(round(w*scale),round(h*scale)))
    def point(p):
        return tuple(round(v*scale) for v in p)
    if geom:
        poly=np.array([point(x) for x in geom.pixel],dtype=np.int32)
        cv2.polylines(img,[poly],True,(30,223,255),2,cv2.LINE_AA)
        for name,p in zip("ABCD",poly):
            cv2.circle(img,tuple(p),5,(30,223,255),-1)
            cv2.putText(img,name,tuple(p+[7,-7]),cv2.FONT_HERSHEY_SIMPLEX,.65,(30,223,255),2)
    labels=[]
    for ob in obs:
        x1,y1,x2,y2=ob["box"]
        color=(65,222,116) if ob["xy"] is not None else (0,165,255)
        shown_posture=ob.get("display_posture",ob["posture"])
        if shown_posture=="sitting" and ob.get("posture_display_source")=="observed":
            color=(255,180,75)
        elif ob.get("reason") == "ankles hidden":
            color=(0,220,255)
        elif shown_posture=="sitting":
            color=(255,180,75)
        cv2.rectangle(img,point((x1,y1)),point((x2,y2)),color,2)
        if ob["foot"] is not None:
            cv2.circle(img,point(ob["foot"]),5,color,-1)
        suffix={"held":" (hold)", "height":" (height)"}.get(ob.get("posture_display_source"), "")
        shown=shown_posture+suffix
        if shown_posture=="unknown" and ob.get("posture_hint")=="possibly_sitting":
            shown="sitting?"
        desc=f"ID {ob['track_id']}  {shown}"
        if ob["motion"] != "unknown":
            desc+=" / "+ob["motion"]
        if ob["xy"] is not None:
            desc+=f"  {ob['xy'][0]:.2f}, {ob['xy'][1]:.2f} m"
        elif ob["reason"] != "ankles hidden":
            desc+="  "+ob["reason"]
        labels.append((point((x1,y1)),desc,color))
    occupied=[]
    for anchor,desc,color in sorted(labels):
        (tw,th),base=cv2.getTextSize(desc,cv2.FONT_HERSHEY_SIMPLEX,.5,1)
        slot=label_slot(anchor,(tw+8,th+base+7),(img.shape[1],img.shape[0]),occupied)
        occupied.append(slot)
        x,y,lw,lh=slot
        cv2.rectangle(img,(x,y),(x+lw-1,y+lh-1),(20,22,25),-1)
        cv2.putText(img,desc,(x+4,y+th+3),cv2.FONT_HERSHEY_SIMPLEX,.5,color,1,cv2.LINE_AA)
    cv2.rectangle(img,(0,0),(img.shape[1],31),(20,22,25),-1)
    cv2.putText(img,f"{status} | frame {fid} | people {len(obs)} | predicted {len(predicted)} | TEST",
                (8,21),cv2.FONT_HERSHEY_SIMPLEX,.57,(235,235,235),1,cv2.LINE_AA)
    ok,encoded=cv2.imencode(".jpg",img,[cv2.IMWRITE_JPEG_QUALITY,78])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    return encoded.tobytes()

def inference_loop(state,model_path,device,confidence,mode,max_fps):
    try:
        import cv2
        from ultralytics import YOLO
        model=YOLO(model_path)
        task=model.task
        if task not in ("detect","pose"):
            raise ValueError("Use a person detection or COCO pose model")
        actual_mode=("ankles" if task=="pose" else "bottom") if mode=="auto" else mode
        if actual_mode=="ankles" and task!="pose":
            raise ValueError("Ankles mode requires pose weights")
        last_id=-1; last_context=None; last_start=0.
        activity=Activity()
        with closing(state.connect()) as db:
            if db.execute("PRAGMA journal_mode").fetchone()[0]=="wal": db.execute("PRAGMA synchronous=NORMAL")  # demo-wal
            if db.execute("PRAGMA journal_mode").fetchone()[0]=="wal": db.execute("PRAGMA synchronous=NORMAL")  # demo-wal
            while not state.stop.is_set():
                state.stop.wait(max(0,1/max_fps-(time.monotonic()-last_start)))
                item=state.next_frame(last_id)
                if item is None:
                    continue
                raw,geom=item
                fid,ts,epoch,frame=raw
                last_id=fid
                if now_ms()-ts>1500:
                    continue
                context=(epoch,geom.id if geom else None)
                if context!=last_context:
                    # Reset tracking on a different camera session/calibration.
                    model.predictor=None
                    activity=Activity()
                    last_context=context
                h,w=frame.shape[:2]
                valid_geom=geom if geom and geom.size==[w,h] else None
                status="running" if valid_geom else ("calibration_mismatch" if geom else "uncalibrated")
                last_start=time.monotonic()
                result=model.track(frame,persist=True,tracker="bytetrack.yaml",classes=[0],
                    conf=confidence,imgsz=640,device=device,verbose=False)[0]
                tracked=time.monotonic()
                obs=[]
                boxes=result.boxes
                if boxes is not None and len(boxes):
                    boxes=boxes.cpu()
                    ids=boxes.id.int().tolist() if boxes.id is not None else [None]*len(boxes)
                    keypoints=result.keypoints.data.cpu().numpy() if task=="pose" and result.keypoints is not None else None
                    for i,(bb,tid,score) in enumerate(zip(boxes.xyxy.numpy(),ids,boxes.conf.tolist())):
                        box=tuple(map(float,bb))
                        pose=keypoints[i].tolist() if keypoints is not None and i<len(keypoints) and keypoints.shape[1]>=17 and keypoints.shape[2]>=3 else None
                        ankles=[pose[15],pose[16]] if pose is not None else None
                        foot=foot_point(box,actual_mode,ankles)
                        clipped=box[3]>=h-2 or box[0]<=1 or box[2]>=w-2
                        xy=None
                        reason="no calibration"
                        if tid is None:
                            reason="untracked"
                        elif clipped and actual_mode!="ankles":
                            reason="clipped"
                        elif foot is None:
                            reason="ankles hidden"
                        elif valid_geom:
                            xy=valid_geom.project(*foot)
                            reason="outside ROI" if xy is None else ""
                        obs.append(dict(box=box,track_id=tid,confidence=float(score),foot=foot,xy=xy,reason=reason,
                            ankle_hint=ankle_hint(ankles,box,valid_geom) if reason=="ankles hidden" else None,
                            shoulders=shoulders(pose),
                            pose_label=posture_from_pose(pose),posture_hint=partial_pose_hint(pose),
                            position_source={"ankles":"ankles","bottom":"bbox_bottom","center":"bbox_center"}[actual_mode]))
                predicted=activity.update(obs,ts,valid_geom)
                posed=time.monotonic()
                jpeg=render(cv2,frame,obs,valid_geom,status,fid,predicted)
                rendered=time.monotonic()
                with state.cv:
                    state.timings.update(detect_ms=round((tracked-last_start)*1000,1),
                        pose_ms=round((posed-tracked)*1000,1), jpeg_ms=round((rendered-posed)*1000,1))
                state.publish(db,raw,geom,obs,jpeg,status,predicted=predicted)
    except Exception as exc:
        print("Inference failed:",type(exc).__name__,str(exc)[:200],flush=True)
        state.set_model_error()
