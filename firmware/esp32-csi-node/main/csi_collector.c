/**
 * @file csi_collector.c
 * @brief CSI data collection and ADR-018 binary frame serialization.
 *
 * Registers the ESP-IDF WiFi CSI callback and serializes incoming CSI data
 * into the ADR-018 binary frame format for UDP transmission.
 */

#include "csi_collector.h"
#include "stream_sender.h"

#include <string.h>
#include "freertos/FreeRTOS.h"
#include "esp_log.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "sdkconfig.h"

static const char *TAG = "csi_collector";

static uint32_t s_sequence = 0;
static uint32_t s_cb_count = 0;
static uint32_t s_invalid_count = 0;
static uint8_t s_node_id;
static uint8_t s_node_mac[6];
static uint64_t s_boot_id;
static bool s_identity_initialized;
/* Publish AP bytes atomically; an overlapping event yields AP unknown, not torn. */
static uint32_t s_ap_generation, s_ap_low, s_ap_high;
static portMUX_TYPE s_ap_writer_gate = portMUX_INITIALIZER_UNLOCKED;

static void cache_ap(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg; (void)base;
    uint32_t low = 0, high = 0;
    if (id == WIFI_EVENT_STA_CONNECTED) {
        const wifi_event_sta_connected_t *event = data;
        memcpy(&low, event->bssid, 4);
        memcpy(&high, event->bssid + 4, 2);
        high |= 1U << 16;
    }
    /* Only initialization/event writers take this gate; CSI readers never do. */
    portENTER_CRITICAL(&s_ap_writer_gate);
    __atomic_fetch_add(&s_ap_generation, 1, __ATOMIC_SEQ_CST);
    __atomic_store_n(&s_ap_low, low, __ATOMIC_SEQ_CST);
    __atomic_store_n(&s_ap_high, high, __ATOMIC_SEQ_CST);
    __atomic_fetch_add(&s_ap_generation, 1, __ATOMIC_SEQ_CST);
    portEXIT_CRITICAL(&s_ap_writer_gate);
}

static void put_le(uint8_t *out, uint64_t value, size_t bytes)
{
    for (size_t i = 0; i < bytes; ++i) out[i] = (uint8_t)(value >> (8 * i));
}

/** Fixed v2 96-byte little-endian header followed by raw imaginary/real pairs. */
static size_t serialize_at(const wifi_csi_info_t *info, uint8_t *buf,
                           size_t buf_len, uint64_t capture_us)
{
    if (info == NULL || buf == NULL || info->buf == NULL) {
        return 0;
    }

    uint8_t n_antennas = 1;  /* ESP32-S3 typically reports 1 antenna for CSI */
    size_t iq_len = info->len;
    if (iq_len == 0 || (iq_len % 2) != 0 ||
        iq_len > CSI_MAX_FRAME_SIZE - CSI_HEADER_SIZE) {
        return 0;
    }
    uint16_t n_subcarriers = iq_len / (2 * n_antennas);

    size_t frame_size = CSI_HEADER_SIZE + iq_len;
    if (frame_size > buf_len) {
        return 0;
    }

    /* Derive frequency from channel number */
    uint8_t channel = info->rx_ctrl.channel;
    uint32_t freq_mhz;
    if (channel >= 1 && channel <= 13) {
        freq_mhz = 2412 + (channel - 1) * 5;
    } else if (channel == 14) {
        freq_mhz = 2484;
    } else if (channel >= 36 && channel <= 177) {
        freq_mhz = 5000 + channel * 5;
    } else {
        freq_mhz = 0;
    }

    memset(buf, 0, CSI_HEADER_SIZE);
    put_le(buf, CSI_MAGIC, 4);

    /* Node ID */
    buf[4] = s_node_id;

    /* Number of antennas */
    buf[5] = n_antennas;

    /* Number of subcarriers (LE u16) */
    put_le(buf + 6, n_subcarriers, 2);

    /* Frequency MHz (LE u32) */
    put_le(buf + 8, freq_mhz, 4);

    /* Sequence number (LE u32) */
    uint32_t seq = __atomic_fetch_add(&s_sequence, 1, __ATOMIC_RELAXED);
    put_le(buf + 12, seq, 4);

    /* RSSI (i8) */
    buf[16] = (uint8_t)(int8_t)info->rx_ctrl.rssi;

    /* Noise floor (i8) */
    buf[17] = (uint8_t)(int8_t)info->rx_ctrl.noise_floor;

    put_le(buf + 18, CSI_HEADER_SIZE, 2);
    buf[20] = 2;
    buf[21] = info->first_word_invalid ? 1 : 0;
    buf[22] = info->rx_ctrl.sig_mode;
    buf[23] = info->rx_ctrl.cwb;
    buf[24] = info->rx_ctrl.secondary_channel;
    buf[25] = info->rx_ctrl.stbc;
    buf[26] = channel;
    buf[27] = 1; /* Only LLTF is enabled below; never HT/STBC or merged. */
    memcpy(buf + 28, s_node_mac, 6);
    memcpy(buf + 34, info->mac, 6);
    uint32_t generation = __atomic_load_n(&s_ap_generation, __ATOMIC_SEQ_CST);
    uint32_t low = __atomic_load_n(&s_ap_low, __ATOMIC_SEQ_CST);
    uint32_t high = __atomic_load_n(&s_ap_high, __ATOMIC_SEQ_CST);
    if (!(generation & 1) &&
        generation == __atomic_load_n(&s_ap_generation, __ATOMIC_SEQ_CST) &&
        (high & (1U << 16))) {
        put_le(buf + 40, low, 4);
        put_le(buf + 44, high, 2);
        put_le(buf + 70, 1, 2);
    }
    put_le(buf + 48, s_boot_id, 8);
    /* Callback monotonic time, explicitly NOT an RF receive timestamp. */
    put_le(buf + 56, capture_us, 8);
    put_le(buf + 64, info->rx_ctrl.timestamp, 4);
    put_le(buf + 68, iq_len, 2);
    uint32_t dropped, errors, enqueued;
    stream_sender_get_stats(&dropped, &errors, &enqueued);
    dropped += __atomic_load_n(&s_invalid_count, __ATOMIC_RELAXED);
    put_le(buf + 72, dropped, 4);
    put_le(buf + 76, errors, 4);
    put_le(buf + 80, __atomic_load_n(&s_cb_count, __ATOMIC_RELAXED), 4);
    put_le(buf + 84, enqueued, 4);

    /* I/Q data */
    memcpy(&buf[CSI_HEADER_SIZE], info->buf, iq_len);

    return frame_size;
}

size_t csi_serialize_frame(const wifi_csi_info_t *info, uint8_t *buf, size_t buf_len)
{
    return serialize_at(info, buf, buf_len, (uint64_t)esp_timer_get_time());
}

/**
 * WiFi CSI callback — invoked by ESP-IDF when CSI data is available.
 */
static void wifi_csi_callback(void *ctx, wifi_csi_info_t *info)
{
    (void)ctx;
    uint64_t capture_us = (uint64_t)esp_timer_get_time();
    __atomic_fetch_add(&s_cb_count, 1, __ATOMIC_RELAXED);

    stream_sender_frame_t frame;
    frame.len = serialize_at(info, frame.data, sizeof(frame.data), capture_us);
    if (frame.len > 0) {
        stream_sender_enqueue(&frame);
    } else {
        __atomic_fetch_add(&s_invalid_count, 1, __ATOMIC_RELAXED);
    }
}

void csi_collector_get_stats(uint32_t *received, uint32_t *invalid)
{
    *received = __atomic_load_n(&s_cb_count, __ATOMIC_RELAXED);
    *invalid = __atomic_load_n(&s_invalid_count, __ATOMIC_RELAXED);
}

/**
 * Promiscuous mode callback — required for CSI to fire on all received frames.
 * We don't need the packet content, just the CSI triggered by reception.
 */
static void wifi_promiscuous_cb(void *buf, wifi_promiscuous_pkt_type_t type)
{
    /* No-op: CSI callback is registered separately and fires in parallel. */
    (void)buf;
    (void)type;
}

void csi_collector_init(uint8_t node_id)
{
    s_node_id = node_id;
    if (!s_identity_initialized) {
        ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_STA, s_node_mac));
        esp_fill_random(&s_boot_id, sizeof(s_boot_id));
        ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_CONNECTED,
                                                  cache_ap, NULL));
        ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED,
                                                  cache_ap, NULL));
        wifi_ap_record_t ap;
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
            wifi_event_sta_connected_t event = {0};
            memcpy(event.bssid, ap.bssid, 6);
            cache_ap(NULL, WIFI_EVENT, WIFI_EVENT_STA_CONNECTED, &event);
        }
        s_identity_initialized = true;
    }
    /* Enable promiscuous mode — required for reliable CSI callbacks.
     * Without this, CSI only fires on frames destined to this station,
     * which may be very infrequent on a quiet network. */
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(wifi_promiscuous_cb));

    wifi_promiscuous_filter_t filt = {
        .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT | WIFI_PROMIS_FILTER_MASK_DATA,
    };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filt));

    ESP_LOGI(TAG, "Promiscuous mode enabled for CSI capture");

    wifi_csi_config_t csi_config = {
        .lltf_en = true,
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = false,
        .channel_filter_en = false,
        .manu_scale = false,
        .shift = false,
    };

    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi_config));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(wifi_csi_callback, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));

    ESP_LOGI(TAG, "CSI collection initialized (node_id=%d, channel=%d)",
             s_node_id, CONFIG_CSI_WIFI_CHANNEL);
}
