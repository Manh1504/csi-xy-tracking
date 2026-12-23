# CSI + BLE local coexistence test (ESP-IDF 5.2, ESP32-S3)

This is a non-connectable local diagnostic beacon, not a Find My accessory.
It advertises a local name once per second (nominal) after Wi-Fi CSI and UDP
have started. It does not advertise a service UUID.

Use a separate build directory and a copy of the board's existing sdkconfig.
Enable Bluetooth, NimBLE, its Broadcaster role, software coexistence, and
`CSI_BLE_TEST_ENABLED`. `CSI_BLE_TEST_NAME` can override the local BLE name
without modifying the runtime CSI node ID. Otherwise the name is
`CSI-TEST-<runtime node id>`. Filter by the name in nRF Connect.

Preserve Wi-Fi and BSSID, UDP destination, node ID, timing, CSI settings and
partition layout. Back up the old app and the corresponding sdkconfig before
flashing. Verify the selected hardware and the partition layout. Only update
the app partition on the approved board; do not erase NVS.

Expect `BLE advertising active` after `CSI streaming active`. Compare equal
measurement windows with matched Wi-Fi and probe traffic. Compute rates from
serial counter deltas and use receiver-side counts for end-to-end loss.
Firmware drops include background and invalid samples; UDP send success does
not prove delivery. Compare free and minimum heap and check for UDP errors.
Use a Bluetooth-disabled build as the baseline.
