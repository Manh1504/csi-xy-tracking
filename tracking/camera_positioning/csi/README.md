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
| `CSI_DB_PATH` | SQLite recording path; defaults to `results/csi.sqlite3` |

Authenticated `GET /latest` returns `status`, `recording` and `samples`, with up to five recent
positions in ascending host-receive Unix milliseconds (`timestamp_ms`, `x_m`,
`y_m`). The one-second history clears if the two-board window becomes unusable
or the newest estimate goes stale. `idle`, `waiting_csi`, `model_missing`, and
`model_error` always return an empty list. There is no fallback model or position.

Authenticated `POST /recording` accepts `{"action":"start"}` or
`{"action":"stop"}`. The service receives and probes boards while idle, but
persists raw UDP packets and runs inference only during an active session.
Recording does not require a model. Stop commits pending packets and ends the
session; the next Start begins with a new ID and empty inference history.
SQLite stores the payload unchanged as a BLOB with host Unix time in
nanoseconds and the sender address. The packet count includes pending writes
until Stop commits the final batch.
