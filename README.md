# Wi-Fi CSI Capture

This repository contains ESP32-S3 CSI firmware and Python tools to receive
UDP packets, record raw CSI, and process it offline. No camera, database, or
backend service is required.

## Capture on Windows

From the repository root in PowerShell, using Python with NumPy installed:

```powershell
python -m pip install numpy
python -m capture.csi_capture.pipeline --collect 120 --port 5005
```

Use the capture PC's LAN IPv4 address and match `--port` to the UDP destination
already configured on the boards. Allow inbound UDP from the boards on that
port and run only one receiver on it. This command records `packets.jsonl` and
exports synchronized two-board CSI windows under `data/raw/`.

For capture-only, offline processing, and signal diagnostics, see the
[CSI capture guide](capture/README.md). For board configuration and verification,
see the [ESP32 CSI firmware guide](firmware/esp32-csi-node/README.md).

The optional [camera and CSI dashboard](tracking/camera_positioning/README.md)
has a separate Compose stack and a native launcher. Do not run the dashboard's
CSI service and the standalone capture CLI on the same UDP port.
