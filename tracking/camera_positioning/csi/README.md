# Local CSI inference

From `tracking/camera_positioning`, run `python -m csi.service` with the repository
root on `PYTHONPATH`. The native environment needs NumPy and ONNX Runtime. To build
the image from the repository root:

```sh
docker build -f tracking/camera_positioning/csi/Dockerfile -t local-csi .
```

| Environment variable | Default / purpose |
| --- | --- |
| `CSI_BIND`, `CSI_PORT` | UDP listener, `0.0.0.0:5005` |
| `CSI_ALLOWED_IPS` | Optional comma- or whitespace-separated source IPv4 allowlist |
| `CSI_HTTP_BIND`, `CSI_HTTP_PORT` | Private HTTP listener, `127.0.0.1:8002`. Set the bind address to `0.0.0.0` inside a container if another container must reach it; do not publish it publicly. |
| `AI_TOKEN_FILE` | Required shared internal bearer token file |
| `CSI_MODEL_PATH` | Path to an approved, room-calibrated ONNX model; defaults to no model |

Authenticated `GET /latest` returns `status` and `samples`, with up to five recent
positions in ascending host-receive Unix milliseconds (`timestamp_ms`, `x_m`,
`y_m`). The one-second history clears if the two-board window becomes unusable
or the newest estimate goes stale. `waiting_csi`, `model_missing`, and
`model_error` always return an empty list. The service still receives CSI and
sends probes without a working model. It does not record raw packets, and there
is no fallback model or position.
