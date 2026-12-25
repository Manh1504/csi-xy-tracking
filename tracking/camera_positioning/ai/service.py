"""Private AI HTTP service. It owns the camera, inference, calibration and database."""
import base64
import signal
import os
from pathlib import Path
import threading

from ai.state import State, iso
from ai.worker import capture_loop,inference_loop
from shared.http import Server,Handler,BadRequest,authorized,token_file

def handler_for(state,token):
    class AIHandler(Handler):
        def do_GET(self):
            if not authorized(self,token):
                return self.json(401,{"error":"unauthorized"})
            path=self.route().path
            if path in ("/health","/latest"):
                snap=state.snapshot()
                if path=="/health":
                    snap.pop("records",None)
                    snap["camera_metrics"]=state.diagnostics()
                return self.json(200,snap)
            if path=="/data":
                try:
                    q=self.query(); after=int(q.get("after_id",["0"])[0]); limit=int(q.get("limit",["1000"])[0])
                    if not 0<=after<=2**63-1 or not 1<=limit<=5000:
                        raise ValueError()
                except ValueError:
                    return self.json(400,{"error":"invalid_query"})
                return self.json(200,state.history(after,limit))
            if path=="/view":
                try:
                    after=int(self.query().get("after_frame_id",["-1"])[0])
                except ValueError:
                    return self.json(400,{"error":"invalid_query"})
                return self.json(200,state.view(after,.85))
            if path=="/tracking.jpg":
                packet=state.image()
                if packet is None:
                    return self.json(503,{"error":"frame_unavailable"})
                snap,data=packet
                return self.send_bytes(200,data,"image/jpeg",{"X-Frame-Id":snap["frame_id"],"X-Captured-At":snap["captured_at"],"X-Run-Id":snap["run_id"]})
            if path in ("/raw","/raw.jpg"):
                raw=state.current_raw()
                if raw is None:
                    return self.json(503,{"error":"camera_unavailable"})
                import cv2
                fid,ts,epoch,frame=raw
                h,w=frame.shape[:2]
                scale=min(1.,1280/w,720/h)
                resized=cv2.resize(frame,(round(w*scale),round(h*scale)))
                ok,jpeg=cv2.imencode(".jpg",resized,[cv2.IMWRITE_JPEG_QUALITY,82])
                current=state.current_raw()
                if not ok or current is None or current[2]!=epoch:
                    return self.json(503,{"error":"camera_unavailable"})
                if path=="/raw.jpg":
                    return self.send_bytes(200,jpeg.tobytes(),"image/jpeg",{"X-Frame-Id":fid,"X-Captured-At":iso(ts),"X-Run-Id":state.run_id})
                return self.json(200,dict(run_id=state.run_id,source_epoch=epoch,frame_id=fid,captured_at=iso(ts),
                                           image_size=[w,h],image_jpeg=base64.b64encode(jpeg.tobytes()).decode("ascii")))
            return self.json(404,{"error":"not_found"})
        def do_POST(self):
            if not authorized(self,token):
                return self.json(401,{"error":"unauthorized"})
            if self.route().path!="/calibration":
                return self.json(404,{"error":"not_found"})
            try:
                body=self.read_json()
                if not isinstance(body,dict):
                    raise BadRequest("invalid_json")
                return self.json(200,state.calibrate(body))
            except (ValueError,KeyError,TypeError,OverflowError) as exc:
                return self.json(400,{"error":str(exc)[:160]})
    return AIHandler

def main():
    token=token_file(os.environ["AI_TOKEN_FILE"])
    model=Path(os.getenv("MODEL_PATH","models/yolo11n.pt"))
    if not model.is_file():
        raise SystemExit("Local model file missing. Copy approved .pt weights to models/.")
    mode=os.getenv("POSITION_MODE","auto")
    confidence=float(os.getenv("CONFIDENCE",".45"))
    fps=float(os.getenv("MAX_INFERENCE_FPS","20"))
    if mode not in ("auto","bottom","center","ankles") or not 0<confidence<1 or not 1<=fps<=60:
        raise SystemExit("Invalid inference settings")
    state=State(os.getenv("RESULTS_DIR","results"),os.getenv("CALIBRATION_FILE","runtime/state/calibration.json"))
    state.start_recorder()
    threading.Thread(target=capture_loop,args=(state,os.getenv("CAMERA_DEVICE","0" if os.name=="nt" else "/dev/video0"),
      int(os.getenv("CAMERA_WIDTH","1920")),int(os.getenv("CAMERA_HEIGHT","1080")),int(os.getenv("CAMERA_FPS","30"))),daemon=True).start()
    inference=threading.Thread(target=inference_loop,args=(state,str(model),os.getenv("INFERENCE_DEVICE","cpu"),confidence,mode,fps),daemon=True)
    inference.start()
    server=Server((os.getenv("AI_BIND","127.0.0.1"),int(os.getenv("AI_PORT","8001"))),handler_for(state,token))
    print("AI ready; run",state.run_id,flush=True)
    def terminate(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, terminate)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.stop.set()
        server.server_close()
        with state.cv:
            state.cv.notify_all()
        inference.join(1)
        state.recorder.close()

if __name__=="__main__":
    main()
