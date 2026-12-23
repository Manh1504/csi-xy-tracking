#include "sdkconfig.h"

#ifdef CONFIG_CSI_BLE_TEST_ENABLED
#include "ble_beacon.h"

#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include "esp_log.h"
#include "esp_system.h"
#include "host/ble_hs.h"
#include "host/ble_gap.h"
#include "host/util/util.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"

static const char *TAG = "csi_ble";
static char s_name[24];
static bool s_started;

/* Legacy advertising units are 0.625 ms. */
#define CSI_ADV_INTERVAL_UNITS 1600

static void on_reset(int reason)
{
    ESP_LOGW(TAG, "BLE host reset: reason=%d; CSI remains active", reason);
}

static void on_sync(void)
{
    uint8_t own_addr_type;
    int rc = ble_hs_util_ensure_addr(0);
    if (rc != 0) {
        ESP_LOGW(TAG, "BLE address unavailable: rc=%d", rc);
        return;
    }

    rc = ble_hs_id_infer_auto(0, &own_addr_type);
    if (rc != 0) {
        ESP_LOGW(TAG, "BLE address type unavailable: rc=%d", rc);
        return;
    }

    struct ble_hs_adv_fields fields = {0};
    fields.flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP;
    fields.name = (const uint8_t *)s_name;
    fields.name_len = strlen(s_name);
    fields.name_is_complete = 1;

    rc = ble_gap_adv_set_fields(&fields);
    if (rc != 0) {
        ESP_LOGW(TAG, "Cannot set BLE beacon payload: rc=%d", rc);
        return;
    }

    struct ble_gap_adv_params params = {0};
    params.conn_mode = BLE_GAP_CONN_MODE_NON;
    params.disc_mode = BLE_GAP_DISC_MODE_GEN;
    params.itvl_min = CSI_ADV_INTERVAL_UNITS;
    params.itvl_max = CSI_ADV_INTERVAL_UNITS;
    rc = ble_gap_adv_start(own_addr_type, NULL, BLE_HS_FOREVER,
                           &params, NULL, NULL);
    if (rc != 0) {
        ESP_LOGW(TAG, "BLE advertising failed: rc=%d; CSI remains active", rc);
        return;
    }

    ESP_LOGI(TAG, "BLE advertising active: %s (local test only, interval=1000 ms, heap=%lu)",
             s_name, (unsigned long)esp_get_free_heap_size());
}

static void host_task(void *arg)
{
    (void)arg;
    nimble_port_run();
    nimble_port_freertos_deinit();
}

esp_err_t csi_ble_beacon_start(uint8_t node_id)
{
    if (s_started) {
        return ESP_ERR_INVALID_STATE;
    }

    if (CONFIG_CSI_BLE_TEST_NAME[0] != '\0') {
        if (sizeof(CONFIG_CSI_BLE_TEST_NAME) > sizeof(s_name)) {
            return ESP_ERR_INVALID_SIZE;
        }
        snprintf(s_name, sizeof(s_name), "%s", CONFIG_CSI_BLE_TEST_NAME);
    } else {
        snprintf(s_name, sizeof(s_name), "CSI-TEST-%u", (unsigned)node_id);
    }
    ESP_LOGI(TAG, "Starting test beacon; free heap before BLE=%lu",
             (unsigned long)esp_get_free_heap_size());

    /* app_main() already initialized NVS. */
    esp_err_t err = nimble_port_init();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "NimBLE initialization failed: %s", esp_err_to_name(err));
        return err;
    }

    ble_hs_cfg.reset_cb = on_reset;
    ble_hs_cfg.sync_cb = on_sync;
    s_started = true;
    nimble_port_freertos_init(host_task);
    return ESP_OK;
}
#endif
