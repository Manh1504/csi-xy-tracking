"""Optional native start (Windows/Linux) using the caller's Python environment."""
import argparse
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
    a=p.parse_args()
    if not a.model.is_file():
        p.error("Copy existing approved model weights to models/, or set --model.")
    if not (1<=a.port<=65535 and 1<=a.ai_port<=65535 and a.port!=a.ai_port):
        p.error("Use two different valid ports")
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
             PYTHONUNBUFFERED="1")
    children=[]
    try:
        children.append(subprocess.Popen([sys.executable,"-m","ai.service"],cwd=ROOT,env=env))
        children.append(subprocess.Popen([sys.executable,"-m","backend.service"],cwd=ROOT,env=env))
        print(f"Open http://127.0.0.1:{a.port}/tracking | no login; Ctrl+C stops both")
        while all(c.poll() is None for c in children):
            time.sleep(.5)
        raise SystemExit("One service stopped; inspect output")
    except KeyboardInterrupt:
        pass
    finally:
        for c in children:
            if c.poll() is None: c.terminate()
        for c in children:
            try:c.wait(timeout=8)
            except subprocess.TimeoutExpired:c.kill();c.wait()

if __name__=="__main__":
    main()
