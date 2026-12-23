# ESP32-S3 CSI Node

Adapted from the WiFi-DensePose board workflow. ESP-IDF 5.2 firmware emits v2
96-byte metadata headers and raw signed imaginary/real pairs over UDP. Motion
accepts verified LLTF-only, 20 MHz, no-secondary layouts. The associated AP
determines the station channel; a configured channel label is not a channel lock.

## Build

In an ESP-IDF terminal, from this directory:

```powershell
idf.py set-target esp32s3
idf.py build
```

Alternatively, from the repository root with Docker Desktop:

```powershell
docker run --rm -e IDF_TARGET=esp32s3 --mount "type=bind,source=$($PWD.Path),target=/app" --workdir /app/firmware/esp32-csi-node espressif/idf:v5.2 idf.py -B /app/target/esp32s3-build -D SDKCONFIG=/app/target/esp32s3-sdkconfig build
```

**Stage 2 rate settings** (`sdkconfig.defaults`): `CONFIG_FREERTOS_HZ=1000`,
`CSI_SEND_MAX_FPS=150`, `CSI_SEND_QUEUE_DEPTH=32` -> send ceiling ~125 Hz per board
(old build: 100 Hz tick, 50 fps -> ~33 Hz). Defaults only apply to a **fresh**
`sdkconfig`: delete the existing `sdkconfig` (or `target/esp32s3-sdkconfig`) and the
build directory before building, otherwise the old 100 Hz tick is kept. After
flashing, the boot log must show `UDP worker ready: queue=32 max_fps=150`.

The app is `target/esp32s3-build/esp32-csi-node.bin`. Build is not flash: no board
or serial device is accessed by this command. Keep tracked defaults sanitized;
do not copy upstream `sdkconfig`, NVS images or credential-bearing build output.

## Configure And Flash

Wi-Fi and UDP destination may be set through NVS, overriding compiled defaults.
Use the Docker host's **LAN IPv4**, not `127.0.0.1`. Match the host UDP port
`CSI_HOST_PORT` (5005 by default); the firmware build defaults must be updated
if they differ. Set both boards to the same AP and give them IDs 1 and 2.
A board with existing NVS settings keeps them after an app-only update.

Set `CONFIG_CSI_WIFI_BSSID` in a private board-specific build config to pin the
station to one AP, even when several APs use the same SSID and channel. The setting
is empty by default. With a pin, build with the matching SSID and password: these
override the NVS Wi-Fi settings, but not the NVS node ID or UDP destination.
A pinned node does not fall back to another AP; clear the setting and rebuild if
the AP is replaced. Check the actual associated BSSID in
serial log. Keep private Wi-Fi configuration and flash backups out of Git.

For initial flashing in an ESP-IDF terminal, use generated flash arguments:

```powershell
idf.py -p COM7 flash monitor
```

Replace COM7 with the verified board port. For builds under `target`, use that
build directory and generated `flash_args`. An app-only update at `0x10000` is
appropriate only if the existing partition table and flash settings have been
verified; never assume another board uses the same layout. Do not erase NVS,
replace bootloader/partitions, or flash hardware without operator approval.

## Verify

Check serial logs for Wi-Fi IP, runtime node ID and UDP target. Allow inbound UDP
on the selected host port using an appropriately scoped firewall rule. Query
`/api/status` and `/api/csi` as described in the [backend guide](../../tracking/README.md)
to confirm packets from both boards. A healthy backend alone does not verify board traffic.

The firmware currently stops Wi-Fi reconnect attempts after ten failures. A long
AP outage may require a board restart; this limitation is not fixed by moving
deployment files from the original repository.

Run deterministic host tests with Python and a POSIX GCC environment:

```sh
python3 tests/test_pipeline.py
```

These tests use fake RTOS/socket inputs, do not contact boards, and do not prove
radio reception or real-world motion accuracy.
