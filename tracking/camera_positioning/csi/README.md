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
| `CSI_STORE_URL` | Required backend internal ingest URL, e.g. `http://backend:8003` in Compose |

Authenticated `GET /latest` returns `status`, `recording` and `samples`, with up to five recent
positions in ascending host-receive Unix milliseconds (`timestamp_ms`, `x_m`,
`y_m`). The one-second history clears if the two-board window becomes unusable
or the newest estimate goes stale. `idle`, `waiting_csi`, `model_missing`, and
`model_error` always return an empty list. There is no fallback model or position.

Authenticated `GET /boards` reports presence of boards 1 and 2. `online` means
a valid CSI frame arrived in the last two seconds; `usable_packets` counts
associated-AP LLTF frames separately. Status is available even while idle.

Authenticated `POST /recording` accepts `{"action":"start"}` or
`{"action":"stop"}`. The service receives and probes boards while idle, but
persists raw UDP packets and runs inference only during an active session.
Recording does not require a model. Stop commits pending packets and ends the
session; the next Start begins with a new ID and empty inference history.
The CSI process pushes batches to the backend and does not open the production
database. The backend owns `CSI_DB_PATH` and its internal listener on
`BACKEND_CSI_STORE_PORT` (8003 by default, not published by Compose). It stores raw
UDP, subcarrier I/Q, receive times, and newly produced positions by session. The
packet count includes pending writes until Stop commits the final batch.
