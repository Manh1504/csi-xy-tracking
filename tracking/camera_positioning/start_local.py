"""Optional native start (Windows/Linux) using the caller's Python environment."""
import argparse
from ipaddress import IPv4Address
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parent

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--camera",default="0" if os.name=="nt" else "/dev/video0")
    p.add_argument("--model",type=Path,default=ROOT/"models/yolo11n.pt")
    p.add_argument("--port",type=int,default=28766)
    p.add_argument("--ai-port",type=int,default=18001)
    p.add_argument("--csi-http-port",type=int,default=18002)
    p.add_argument("--csi-store-port",type=int,default=18003)
    p.add_argument("--csi-port",type=int,default=5005)
    p.add_argument("--csi-bind-ip",type=IPv4Address,default="127.0.0.1")
    p.add_argument("--csi-model",type=Path,default=ROOT/"models/room.onnx")
    p.add_argument("--shared-frame",action="store_true",help="Confirm the camera and CSI floor frames match")
    p.add_argument("--no-csi",action="store_true",help="Keep the UDP port free for the standalone capture tool")
    a=p.parse_args()
    if not a.model.is_file():
        p.error("Copy existing approved model weights to models/, or set --model.")
    tcp=(a.port,a.ai_port) if a.no_csi else (a.port,a.ai_port,a.csi_http_port,a.csi_store_port)
    if not all(1<=p<=65535 for p in (*tcp,a.csi_port)) or len(set(tcp))!=len(tcp):
        p.error("Use valid ports and distinct TCP ports")
    if os.name=="nt" and not a.camera.isdigit():
        p.error("Windows camera index must be an integer")
    state=ROOT/"runtime_local"
    state.mkdir(mode=0o700,exist_ok=True)
    def token(name):
        path=state/name
        if not path.exists():
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,"w",encoding="ascii") as f:
                f.write(secrets.token_hex(32)+"\n")
        return str(path)
    env=dict(os.environ,AI_TOKEN_FILE=token("ai_token.txt"),AI_BIND="127.0.0.1",AI_PORT=str(a.ai_port),
             AI_URL=f"http://127.0.0.1:{a.ai_port}",BACKEND_BIND="127.0.0.1",BACKEND_PORT=str(a.port),
             CAMERA_DEVICE=a.camera,MODEL_PATH=str(a.model.resolve()),INFERENCE_DEVICE="cpu",
             CALIBRATION_FILE=str(state/"calibration.json"),RESULTS_DIR=str(ROOT/"results_local"),
              CSI_URL="" if a.no_csi else f"http://127.0.0.1:{a.csi_http_port}",
              CSI_HTTP_PORT=str(a.csi_http_port),CSI_HTTP_BIND="127.0.0.1",
              BACKEND_CSI_STORE_PORT=str(a.csi_store_port),CSI_STORE_URL=f"http://127.0.0.1:{a.csi_store_port}",
              CSI_BIND=str(a.csi_bind_ip),CSI_PORT=str(a.csi_port),CSI_MODEL_PATH=str(a.csi_model.resolve()),
              CSI_DB_PATH=os.getenv("CSI_DB_PATH",str(ROOT/"results_local/csi.sqlite3")),
              CSI_SHARED_FRAME=str(int(a.shared_frame)),
              PYTHONPATH=os.pathsep.join(filter(None,(str(ROOT.parents[1]),os.getenv("PYTHONPATH")))),
              PYTHONUNBUFFERED="1")
    children=[]
    csi=None
    try:
        children.append(subprocess.Popen([sys.executable,"-m","ai.service"],cwd=ROOT,env=env))
        children.append(subprocess.Popen([sys.executable,"-m","backend.service"],cwd=ROOT,env=env))
        if not a.no_csi:
            csi=subprocess.Popen([sys.executable,"-m","csi.service"],cwd=ROOT,env=env)
            children.append(csi)
        print(f"Open http://127.0.0.1:{a.port}/tracking | no login; Ctrl+C stops services")
        while all(c.poll() is None for c in children):
            time.sleep(.5)
        raise SystemExit("One service stopped; inspect output")
    except KeyboardInterrupt:
        pass
    finally:
        if csi is not None and csi.poll() is None and os.name!="nt":
            csi.terminate()
            try:csi.wait(timeout=4)
            except subprocess.TimeoutExpired:csi.kill();csi.wait()
        for c in children:
            if c.poll() is None: c.terminate()
        for c in children:
            try:c.wait(timeout=8)
            except subprocess.TimeoutExpired:c.kill();c.wait()

if __name__=="__main__":
    main()
