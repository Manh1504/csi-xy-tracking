# Tracking backend

## Docker Compose workflow

`backend` is the Django read API, `ai` is the UDP collector/camera client/model
runner, and `db` is PostgreSQL. On first boot Django migrates the database.
Credentials are generated on first start in the `tracking-secrets` volume.
Run from the repo root without an `.env` file:

```powershell
docker compose up -d --build --wait
docker compose logs -f ai
```

`TRACK_SESSION` identifies one capture run (use a new name for each run).
Set `CSI_BIND_IP` to the capture PC's LAN IPv4 for ESP32 access; loopback is for
local tests only. Point the boards (IDs 1 and 2) at that IPv4 and UDP 5005
(or `CSI_HOST_PORT` if changed). Stop any older receiver on the same UDP port.
Restrict the firewall to the board network. Do not forward UDP or PostgreSQL to
the Internet. The API binds to loopback; remote access needs an authenticated
HTTPS proxy or private tunnel. Use `DJANGO_ALLOWED_HOSTS` for the proxy host.

All received datagrams from allowed peers are saved as raw bytes plus receive
time, peer, board ID when parsed, and an `accepted` flag. Use the raw payload to
recover I/Q and firmware metadata. Packet drops before delivery to the socket
cannot be stored. Batches flush about every 200 ms, or earlier at 256 packets;
a hard shutdown can lose an uncommitted batch. Size storage and backups before
long captures; there is no automatic retention or deletion. For Wi-Fi, event
time is the shared window end, and `received_at` records result availability.

### Upstream camera contract

The optional `tracking.camera_producer` is a standalone OpenCV alternative
to an upstream camera service. It is not started by Compose. Run it on the
machine that has the camera, with `python -m pip install -r requirements-camera.txt`:

```sh
python -m tracking.camera_producer --calibration floor.json --device 0
```

To check the webcam before calibration, run
`python -m tracking.camera_producer --preview-only --device 0 --port 28766`
and open `http://127.0.0.1:28766/`. This mode does not serve `/data`.

`floor.json` needs the actual camera resolution (`frame_size`: `[width, height]`),
four `pixel_points` on the floor, and their four measured `floor_points_m` in
the same order around the perimeter. Use the same origin, axes and meters as
the CSI map. With no detection, ambiguous detections, or a point outside that
floor polygon the result is invalid. The detector is a baseline for a single
visible person; verify on the actual camera before using it for collection.
Timestamps are read-completion wall-clock times, not hardware exposure times.

The process serves its annotated browser player at `http://127.0.0.1:28765/`
and positions at `/data`. Set the manager's `cam1` player to that player URL
when the browser is on the same machine. For a remote camera host, forward the
player port through an authorized SSH connection. The player only accepts
loopback clients. For a Docker worker, set `CAMERA_API_URL` to a reachable
private address on the producer with `/data`, and set `CAMERA_API_MODE=data`.
A non-loopback bind requires `CAMERA_PRODUCER_TOKEN` on the producer, matching
`CAMERA_API_TOKEN` on the worker. Use a private network or encrypted tunnel;
do not expose this HTTP service publicly. An authorized live capture URL can
be supplied via `CAMERA_CAPTURE_URL` instead of a USB device.

For the positioning API, set `CAMERA_API_URL=http://<camera-host>:28765/data`
and `CAMERA_API_MODE=data`. The worker sends `Authorization: Bearer <token>`,
requests `after_id` and `limit`, and reads `records`, `has_more` and `next_after_id`.
It uses `timestamp_ms` (capture time) and stores coordinates as `cam1`.
Set `CAMERA_API_TOKEN` in the local `.env` and allow the worker's source IP on
the camera server. This endpoint does not accept `session`; the worker assigns
events to `TRACK_SESSION` and can replay camera history from cursor zero.

For `GET /tracking` endpoints returning one sample with `sample_id`, `camera_id`,
`timestamp_ms`, `x_m` and `y_m`, set `CAMERA_API_MODE=latest`. This sends
`CAMERA_API_TOKEN` as `X-API-Key`, uses `timestamp_ms` as capture time, and
stores the result as `cam1`. The endpoint must allow the CSI worker's source IP.
Latest-only polling does not recover intermediate samples or history. Keep the
default `paged` mode for the cursor-based API described below.

Set `CAMERA_API_URL` to the other service's base position endpoint (no query
string). For a development service on the Docker Desktop host, use
`http://host.docker.internal:<port>/<path>`. Use `CAMERA_API_TOKEN` if it
requires Bearer auth. The worker periodically requests
`GET <url>?session=room-demo&after_id=0&limit=256`; return up to 256 events
with integer IDs strictly increasing for the session:

```json
{"items":[{"id":1,"source":"cam1","timestamp_unix_s":1797566400.125,"x_m":1.2,"y_m":2.4,"valid":true}]}
```

Use capture time in Unix seconds on synchronized clocks, and coordinates in a
shared floor frame (meters). This setup uses one camera: send `source: cam1`.
Events from `cam2` are skipped; existing database rows are not changed.
Send `valid: false` without coordinates when losing track. Return an empty
`items` list when caught up. On worker restart the cursor starts at zero;
rows are deduplicated by session/source/event time. Retain camera history for
the session if catch-up is required. Camera coordinates are supervision and
reference only; they are not a Wi-Fi inference input.

### Wi-Fi model contract

Without `WIFI_MODEL_PATH`, capture and camera import continue and `/api/status`
shows `model_missing`. Once a room-specific ONNX model is available, put it in
the mounted `models/` directory and set `WIFI_MODEL_PATH=/models/<model>.onnx`.
Export with ONNX metadata `feature_version=lltf47-2board-amp-phase-detrended-v1`,
one float32 input `[1,6,100,47]`, and one output `[1,2]` (x/y in meters).
Channels per board, in order 1 then 2: median-centered log amplitude, sin and
cos of detrended phase. Use the same `window_features` as offline preprocessing;
include any additional learned normalization inside the exported model.
Valid Wi-Fi estimates are written as `source=wifi` at up to five updates per
second. If CSI becomes insufficient, the worker writes an invalid event instead
of extrapolating. Check `/api/status` and event age to detect an offline worker.
The single-board LoFi checkpoint does not meet this contract.

Example authenticated query:

```powershell
$token = (docker compose exec -T backend cat /run/tracking-secrets/api_token).Trim()
Invoke-RestMethod 'http://127.0.0.1:8000/api/positions/latest?session=room-demo' -Headers @{Authorization="Bearer $token"}
```

## Local development

Django 5.2, run from the repository root without `manage.py`:

```text
python -m django migrate --settings=tracking.settings
python -m django runserver --settings=tracking.settings
python -m django test tracking --settings=tracking.settings
```

Set `DJANGO_SECRET_KEY` to a deployment secret, `API_TOKEN` to a non-empty
Bearer token without whitespace, and `ALLOWED_HOSTS` to a comma-separated list
of accepted hosts (defaults to loopback). The WSGI entry point is
`tracking.wsgi:application`. With `DB_HOST` set, Django uses PostgreSQL with
`DB_NAME`, `DB_USER`, `DB_PASSWORD`, and `DB_PORT` (default `5432`); install a
Django-supported PostgreSQL driver in that environment. With no `DB_HOST`, or
with `DJANGO_USE_SQLITE=1`, Django uses SQLite. `DJANGO_SQLITE_PATH` can override
its default `db.sqlite3` path. The Django test runner uses an isolated database.

## Read API

Routes use no trailing slash. All listed routes are GET except the tracking control. Data requests require
`Authorization: Bearer <API_TOKEN>` and exactly one nonempty `session` parameter.
Unset or empty tokens never authorize data requests.

| Route | Semantics |
| --- | --- |
| `/healthz` | No token required. Returns `{"status":"ok"}` if the database and application tables respond, or HTTP 503 with `{"status":"unavailable"}`. |
| `/api/status` | Returns worker state and the `tracking` command state (`active`, `started_at`, `stopped_at`), or HTTP 404 if no heartbeat exists. |
| `POST /api/tracking?session=room-demo&action=start` | Start recording, or use `action=stop` to stop. Use the session configured for the worker. Camera polling is independent. |
| `/api/positions` | Position history. Optional exact `source`, inclusive `from` and `to` on `event_at`, `after_id`, and `limit`. Time filters must be ISO 8601 datetimes with an offset, e.g. `2026-01-01T12:00:00Z`. |
| `/api/positions/latest` | Returns `{"items":[...]}` with the newest `event_at` per source, including invalid rows. Returns HTTP 422 if a session exceeds 500 sources rather than silently omitting any. |
| `/api/csi` | CSI history, including rejected packets. Optional numeric `board` matches `node_id`; omit it to include packets without a node ID. Takes `after_id` and `limit`. Packet `payload_hex` is lowercase hex. |

History responses contain `items`, `next_after_id`, and `has_more`. They are
ordered by ascending row ID, not event time. `limit` defaults to 100 and accepts
1 to 500. To fetch the next page, keep the same filters and pass `next_after_id`
as `after_id`. If a page is empty, the cursor is unchanged (zero by default).
An empty history or latest result returns HTTP 200.
