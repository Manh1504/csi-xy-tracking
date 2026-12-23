# CSI XY Tracking

Django API and a Python worker for two ESP32 CSI boards and one camera (`cam1`).
PostgreSQL stores raw UDP packets, camera labels, and Wi-Fi position estimates.

## Quick start

From a fresh checkout, with Docker and Docker Compose v2 running:

```sh
docker compose up -d --build --wait
```

Open <http://localhost:8000/> for the 2D dashboard or <http://localhost:8000/healthz>
to check the stack. No `.env`, Conda, LoFi
dataset, camera, or model file is needed to start. Compose generates credentials
once and runs the database migrations. `init` exiting with code 0 is normal.
The API and CSI UDP port bind to localhost by default.

The dashboard starts in sample mode: the archived camera track plays automatically.
Press Start/Stop to show or hide the sample CSI track. The seek bar is separate
from the CSI time offset. Sample positions never enter PostgreSQL.
For live mode, enter the session name and generated API token; camera positions
appear as they arrive. Start Tracking starts CSI capture, inference (when a model
is available), and writes. Stop Tracking ends CSI recording, not camera collection.
Set the CSI offset to `-2.0 s` to display CSI positions two seconds older without
moving the camera point or changing stored timestamps. Positive offsets in live
mode cannot go beyond the newest available result.

The [Live dashboard](http://localhost:8000/?mode=live) displays the `cam1`
video first, then X/Y positions and the Camera / CSI map. Video is optional
and only shown for the worker's configured live session. Video and coordinates
are separate feeds, not frame-synced.

In PowerShell, query the worker status using the generated API token:

```powershell
$token = (docker compose exec -T backend cat /run/tracking-secrets/api_token).Trim()
Invoke-RestMethod 'http://localhost:8000/api/status?session=room-demo' -Headers @{Authorization="Bearer $token"}
```

`model_missing` means collection is running but position inference is disabled.
No Wi-Fi position is made up. The first worker heartbeat may take a few seconds.

## Camera management and preview

Create a Django account after starting the stack and open <http://localhost:8000/cameras/>:

```sh
docker compose exec backend python -m django createsuperuser
```

Use the new Django account to add, edit, disable or delete video sources.
Give the player for the camera used by the positioning API the code `cam1`.
Use a trusted, frame-embeddable HTTP(S) player URL, not an RTSP URL or the
coordinate API. This URL is visible to dashboard visitors and cannot include
credentials or query parameters. If the player requires authentication, open it
directly and sign in with the account for that video service, or configure a
different approved player for the same camera. The Django management account
does not grant access to external players. Changing the video source does not
interrupt position collection.

## Connect real devices

Set the relevant overrides from [`.env.example`](.env.example) in a local `.env`:

| Variable | Purpose |
| --- | --- |
| `CSI_BIND_IP` | LAN IPv4 of the Docker host. Point both boards (IDs 1 and 2) to this IP and `CSI_HOST_PORT` (default UDP 5005). |
| `CAMERA_API_URL`, `CAMERA_API_TOKEN` | Upstream `cam1` coordinate API and optional Bearer token. |
| `TRACK_SESSION` | Name shared with the camera service; use a new name for each recording. |
| `WIFI_MODEL_PATH` | Room-specific two-board ONNX model, for example `/models/room.onnx`; leave unset for data collection. |

Apply deployment changes with `docker compose up -d --wait`. Do not expose
the UDP collector, database, or unencrypted API to the Internet.
See the [API and camera/model contracts](tracking/README.md),
[offline CSI processing](capture/README.md), and
[ESP32 firmware guide](firmware/esp32-csi-node/README.md).

## Operations

```sh
docker compose logs -f ai
docker compose exec backend python -m django test tracking
docker compose down
```

`down` preserves the database and secret volumes. Back up both together,
and do not use `down -v` unless you intend to erase them. To migrate an
existing PostgreSQL volume from an older setup, keep its original
`POSTGRES_PASSWORD` in `.env` before the first start with automatic secrets.

Source in the Docker build is limited to `tracking/`, `capture/csi_capture/`,
and one synthetic firmware test frame. Local recordings, checkpoints, firmware
backups and archived experiments are not required to run the stack.
