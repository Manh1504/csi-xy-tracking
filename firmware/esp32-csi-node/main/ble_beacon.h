#pragma once

#include <stdint.h>
#include "esp_err.h"

/* Start a local, non-connectable BLE test beacon after CSI is running. */
esp_err_t csi_ble_beacon_start(uint8_t node_id);
