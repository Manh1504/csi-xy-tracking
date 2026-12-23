"""Prepare local Docker paths and automatic service transport auth. No user credentials."""
import argparse
from ipaddress import IPv4Address
import os
from pathlib import Path
import re
import secrets
import stat

ROOT=Path(__file__).resolve().parent

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--port",type=int,default=28766)
    p.add_argument("--video-device",default="/dev/video0")
    p.add_argument("--model",default="yolo11n.pt")
    p.add_argument("--csi-model",default="room.onnx",help="Room-specific ONNX filename in models/")
    p.add_argument("--csi-bind-ip",type=IPv4Address,default="127.0.0.1",help="Host LAN IPv4 for ESP32 traffic")
    p.add_argument("--csi-port",type=int,default=5005)
    p.add_argument("--shared-frame",action="store_true",help="Confirm CSI and camera use the same metric floor frame")
    a=p.parse_args()
    if os.name=="nt" or os.getuid()==0:
        p.error("Run bash start.sh as an ordinary Linux user (not sudo). On Windows use start_local.py.")
    if not all(1<=port<=65535 for port in (a.port,a.csi_port)) or not re.fullmatch(r"/dev/video\d+",a.video_device):
        p.error("Invalid port or video device")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.pt",a.model):
        p.error("Model must be a local .pt filename")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.onnx",a.csi_model):
        p.error("CSI model must be a local .onnx filename")
    device=Path(a.video_device)
    if not device.exists() or not stat.S_ISCHR(device.stat().st_mode):
        p.error("USB camera unavailable; connect it or select the correct /dev/videoN")
    if not (ROOT/"models"/a.model).is_file():
        p.error("Copy approved model weights into models/ (default models/yolo11n.pt)")
    runtime=ROOT/"runtime"
    runtime.mkdir(mode=0o700,exist_ok=True)
    (runtime/"state").mkdir(mode=0o700,exist_ok=True)
    (ROOT/"results").mkdir(mode=0o700,exist_ok=True)
    internal=runtime/"ai_token.txt"
    if not internal.exists():
        fd=os.open(internal,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"w",encoding="ascii") as f:
            f.write(secrets.token_hex(32)+"\n")
    # A fresh invocation selects local runtime parameters; calibration and DB
    # persist. No IP or account configuration from the user is needed.
    values=dict(APP_UID=os.getuid(),APP_GID=os.getgid(),VIDEO_GID=device.stat().st_gid,
                VIDEO_DEVICE=a.video_device,POSITION_PORT=a.port,MODEL_FILE=a.model,
                CSI_BIND_IP=a.csi_bind_ip,CSI_HOST_PORT=a.csi_port,CSI_MODEL_FILE=a.csi_model,
                CSI_SHARED_FRAME=int(a.shared_frame))
    env=runtime/"compose.env"
    fd=os.open(env,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,"w",encoding="ascii") as f:
        f.write("\n".join(f"{k}={v}" for k,v in values.items())+"\n")
    print(f"Local viewer: http://127.0.0.1:{a.port}/tracking (no login)")

if __name__=="__main__":
    main()
