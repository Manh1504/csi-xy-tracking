"""Compile the real firmware sources against deterministic host RTOS/socket fakes.

Run with Python 3 and a native GCC: python tests/test_pipeline.py
No sdkconfig, network, board, or serial device is accessed.
"""
import pathlib
import subprocess
import tempfile
import unittest


MOCK_HEADER = r"""
#ifndef HOST_MOCK_H
#define HOST_MOCK_H
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/socket.h>
#include <arpa/inet.h>
#define CONFIG_CSI_NODE_ID 7
#define CONFIG_CSI_WIFI_CHANNEL 6
#define CONFIG_CSI_TARGET_IP "127.0.0.1"
#define CONFIG_CSI_TARGET_PORT 5005
#ifndef CONFIG_CSI_SEND_QUEUE_DEPTH
#define CONFIG_CSI_SEND_QUEUE_DEPTH 8
#endif
#ifndef CONFIG_CSI_SEND_MAX_FPS
#define CONFIG_CSI_SEND_MAX_FPS 50
#endif
#ifndef configTICK_RATE_HZ
#define configTICK_RATE_HZ 1000
#endif
#define pdTRUE 1
#define pdFALSE 0
#define pdPASS 1
#define portMAX_DELAY UINT32_MAX
typedef unsigned TickType_t;
typedef void *QueueHandle_t;
typedef void *SemaphoreHandle_t;
typedef void *TaskHandle_t;
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
typedef struct {
    int channel, rssi, noise_floor;
    uint8_t sig_mode, cwb, secondary_channel, stbc;
    uint32_t timestamp;
} wifi_pkt_rx_ctrl_t;
typedef struct {
    wifi_pkt_rx_ctrl_t rx_ctrl;
    int8_t *buf;
    uint16_t len;
    uint8_t mac[6];
    bool first_word_invalid;
} wifi_csi_info_t;
typedef const char *esp_event_base_t;
typedef struct { uint8_t bssid[6]; } wifi_event_sta_connected_t;
typedef struct { uint8_t bssid[6]; } wifi_ap_record_t;
#define WIFI_EVENT "wifi"
#define WIFI_EVENT_STA_CONNECTED 1
#define WIFI_EVENT_STA_DISCONNECTED 2
#define WIFI_IF_STA 0
#define ESP_OK 0
static inline int esp_event_handler_register(esp_event_base_t b, int id,
    void (*cb)(void *, esp_event_base_t, int32_t, void *), void *arg) { return 0; }
static inline int esp_wifi_get_mac(int i, uint8_t *mac) {
    const uint8_t value[] = {2, 3, 4, 5, 6, 7}; memcpy(mac, value, 6); return 0;
}
static inline int esp_wifi_sta_get_ap_info(wifi_ap_record_t *ap) {
    const uint8_t value[] = {32, 33, 34, 35, 36, 37}; memcpy(ap->bssid, value, 6); return 0;
}
static inline void esp_fill_random(void *out, size_t len) {
    assert(len == 8); const uint8_t value[] = {8, 7, 6, 5, 4, 3, 2, 1}; memcpy(out, value, 8);
}
static inline int64_t esp_timer_get_time(void) { return INT64_C(0x1122334455667788); }
typedef int wifi_promiscuous_pkt_type_t;
typedef struct { int filter_mask; } wifi_promiscuous_filter_t;
typedef struct {
    bool lltf_en, htltf_en, stbc_htltf2_en, ltf_merge_en;
    bool channel_filter_en, manu_scale, shift;
} wifi_csi_config_t;
#define WIFI_PROMIS_FILTER_MASK_MGMT 1
#define WIFI_PROMIS_FILTER_MASK_DATA 2
#define ESP_ERROR_CHECK(expr) assert((expr) == 0)
#define WIFI_STUB(name, args) static inline int name args { return 0; }
WIFI_STUB(esp_wifi_set_promiscuous, (bool b))
WIFI_STUB(esp_wifi_set_promiscuous_rx_cb, (void (*cb)(void *, int)))
WIFI_STUB(esp_wifi_set_promiscuous_filter, (wifi_promiscuous_filter_t *f))
static inline int esp_wifi_set_csi_config(wifi_csi_config_t *c) {
    assert(c->lltf_en && !c->htltf_en && !c->stbc_htltf2_en && !c->ltf_merge_en);
    assert(!c->channel_filter_en && !c->manu_scale && !c->shift); return 0;
}
WIFI_STUB(esp_wifi_set_csi_rx_cb, (void (*cb)(void *, wifi_csi_info_t *), void *ctx))
WIFI_STUB(esp_wifi_set_csi, (bool b))
void fake_log(const char *tag, const char *format, ...);
#define ESP_LOGI(...) fake_log(__VA_ARGS__)
#define ESP_LOGW(...) fake_log(__VA_ARGS__)
#define ESP_LOGE(...) fake_log(__VA_ARGS__)
QueueHandle_t xQueueCreate(unsigned depth, unsigned size);
int xQueueSend(QueueHandle_t q, const void *frame, unsigned timeout);
int xQueueReceive(QueueHandle_t q, void *frame, unsigned timeout);
unsigned uxQueueMessagesWaiting(QueueHandle_t q);
void vQueueDelete(QueueHandle_t q);
SemaphoreHandle_t xSemaphoreCreateBinary(void);
int xSemaphoreGive(SemaphoreHandle_t s);
int xSemaphoreTake(SemaphoreHandle_t s, unsigned timeout);
void vSemaphoreDelete(SemaphoreHandle_t s);
int xTaskCreate(void (*fn)(void *), const char *name, unsigned stack,
                void *arg, unsigned priority, TaskHandle_t *task);
void vTaskDelete(TaskHandle_t task);
unsigned ulTaskNotifyTake(int clear, unsigned timeout);
void xTaskNotifyGive(TaskHandle_t task);
TickType_t xTaskGetTickCount(void);
unsigned uxTaskGetStackHighWaterMark(TaskHandle_t task);
uint32_t esp_get_free_heap_size(void);
uint32_t esp_get_minimum_free_heap_size(void);
int fake_socket(int domain, int type, int protocol);
int fake_fcntl(int fd, int cmd, ...);
int fake_close(int fd);
ssize_t fake_sendto(int fd, const void *data, size_t len, int flags,
                    const struct sockaddr *addr, socklen_t addrlen);
ssize_t fake_recvfrom(int fd, void *data, size_t len, int flags,
                      struct sockaddr *addr, socklen_t *addrlen);
#define socket fake_socket
#define fcntl fake_fcntl
#define close fake_close
#define sendto fake_sendto
#define recvfrom fake_recvfrom
#endif
"""

HARNESS = r"""
#include "mock.h"
#include <stdio.h>
#define TAG collector_tag
#include "csi_collector.c"
#undef TAG
#include "stream_sender.c"

static stream_sender_frame_t queue_items[CONFIG_CSI_SEND_QUEUE_DEPTH];
static unsigned queued, head, log_count, sends, delay_count, closes;
static unsigned delays[64], now_ticks, recovery_send, send_elapsed;
static unsigned probes_pending, recv_calls, recv_in_loop;
static int recv_error = EAGAIN;
static int fail_stage, send_error;
static bool complete, in_callback, stop_requested;
static void (*worker)(void *);

void fake_log(const char *tag, const char *format, ...) {
    assert(!in_callback);
    if (strstr(format, "CSI received=")) {
        assert(strstr(format, "stack_free_min=") && strstr(format, "probe_received="));
    }
    log_count++;
}
uint32_t esp_get_free_heap_size(void) { return 100000; }
uint32_t esp_get_minimum_free_heap_size(void) { return 90000; }
QueueHandle_t xQueueCreate(unsigned depth, unsigned size) {
    assert(depth == CONFIG_CSI_SEND_QUEUE_DEPTH);
    assert(size == sizeof(stream_sender_frame_t));
    return fail_stage == 3 ? NULL : queue_items;
}
int xQueueSend(QueueHandle_t q, const void *frame, unsigned timeout) {
    assert(q == queue_items && timeout == 0);
    if (queued == CONFIG_CSI_SEND_QUEUE_DEPTH) return pdFALSE;
    queue_items[(head + queued++) % CONFIG_CSI_SEND_QUEUE_DEPTH] =
        *(const stream_sender_frame_t *)frame;
    return pdTRUE;
}
int xQueueReceive(QueueHandle_t q, void *frame, unsigned timeout) {
    assert(!in_callback);
    assert(recv_in_loop > 0 && recv_in_loop <= 8);
    recv_in_loop = 0;
    if (!queued) {
        stop_requested = true;
        return pdFALSE;
    }
    *(stream_sender_frame_t *)frame = queue_items[head];
    head = (head + 1) % CONFIG_CSI_SEND_QUEUE_DEPTH;
    queued--;
    return pdTRUE;
}
unsigned uxQueueMessagesWaiting(QueueHandle_t q) { return queued; }
void vQueueDelete(QueueHandle_t q) { queued = head = 0; }
SemaphoreHandle_t xSemaphoreCreateBinary(void) {
    complete = false;
    return fail_stage == 2 ? NULL : &complete;
}
int xSemaphoreGive(SemaphoreHandle_t s) { complete = true; return pdTRUE; }
int xSemaphoreTake(SemaphoreHandle_t s, unsigned timeout) {
    if (!complete) worker(NULL);
    assert(complete);
    return pdTRUE;
}
void vSemaphoreDelete(SemaphoreHandle_t s) {}
int xTaskCreate(void (*fn)(void *), const char *name, unsigned stack,
                void *arg, unsigned priority, TaskHandle_t *task) {
    assert(stack == 8192);
    if (fail_stage == 4) return pdFALSE;
    stop_requested = false;
    worker = fn;
    *task = &worker;
    return pdPASS;
}
void vTaskDelete(TaskHandle_t task) {}
unsigned ulTaskNotifyTake(int clear, unsigned timeout) {
    assert(!in_callback && delay_count < 64);
    if (stop_requested) {
        stop_requested = false;
        return 1;
    }
    if (timeout == 0) return 0;
    delays[delay_count++] = timeout;
    now_ticks += timeout;
    return 0;
}
void xTaskNotifyGive(TaskHandle_t task) { stop_requested = true; }
TickType_t xTaskGetTickCount(void) { return now_ticks; }
unsigned uxTaskGetStackHighWaterMark(TaskHandle_t task) {
    assert(!in_callback && task == NULL); return 4096;
}
int fake_socket(int domain, int type, int protocol) {
    return fail_stage == 5 ? -1 : 42;
}
int fake_fcntl(int fd, int cmd, ...) {
    assert(cmd == F_SETFL);
    return fail_stage == 1 ? -1 : 0;
}
int fake_close(int fd) { assert(fd == 42); closes++; return 0; }
ssize_t fake_recvfrom(int fd, void *data, size_t len, int flags,
                      struct sockaddr *addr, socklen_t *addrlen) {
    assert(!in_callback && fd == 42 && len > 0 && len <= 64);
    assert(flags == 0 && addr == NULL && addrlen == NULL);
    assert(++recv_in_loop <= 8);
    recv_calls++;
    if (!probes_pending) { errno = recv_error; return -1; }
    /* Include empty and truncated datagrams; both must be consumed. */
    memset(data, 0xa5, len);
    return --probes_pending % 2 ? (ssize_t)len : 0;
}
ssize_t fake_sendto(int fd, const void *data, size_t len, int flags,
                    const struct sockaddr *addr, socklen_t addrlen) {
    assert(!in_callback && len <= CSI_MAX_FRAME_SIZE);
    sends++;
    now_ticks += send_elapsed;
    errno = send_error;
    return send_error && sends != recovery_send ? -1 : (ssize_t)len;
}

static unsigned expected_delay(unsigned ms) {
    unsigned rate = 1 + (configTICK_RATE_HZ + CONFIG_CSI_SEND_MAX_FPS - 1) /
                       CONFIG_CSI_SEND_MAX_FPS;
    return ticks_ceil(ms) > rate ? ticks_ceil(ms) : rate;
}

int main(void) {
    csi_collector_init(CONFIG_CSI_NODE_ID);
    uint8_t iq[CSI_MAX_FRAME_SIZE] = {1, 2, 3, 4};
    uint8_t out[CSI_MAX_FRAME_SIZE + 1];
    wifi_csi_info_t info = {
        .buf = (int8_t *)iq, .len = 4,
        .rx_ctrl = {.channel = 6, .rssi = -42, .noise_floor = -95,
                    .timestamp = 0xaabbccdd},
        .mac = {16, 17, 18, 19, 20, 21}, .first_word_invalid = true,
    };
    const uint8_t expected[] = { SHARED_FIXTURE };
    assert(csi_serialize_frame(&info, out, sizeof(out)) == sizeof(expected));
    assert(memcmp(out, expected, sizeof(expected)) == 0);
    const uint8_t runtime_node_id = 42;
    assert(runtime_node_id != CONFIG_CSI_NODE_ID);
    csi_collector_init(runtime_node_id);
    assert(csi_serialize_frame(&info, out, sizeof(out)) == sizeof(expected));
    assert(out[4] == runtime_node_id);
    cache_ap(NULL, WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, NULL);
    assert(csi_serialize_frame(&info, out, sizeof(out)) == sizeof(expected));
    assert(out[70] == 0 && out[40] == 0);
    wifi_event_sta_connected_t reconnected = {.bssid = {42, 43, 44, 45, 46, 47}};
    cache_ap(NULL, WIFI_EVENT, WIFI_EVENT_STA_CONNECTED, &reconnected);
    assert(csi_serialize_frame(&info, out, sizeof(out)) == sizeof(expected));
    assert(out[70] == 1 && memcmp(out + 40, reconnected.bssid, 6) == 0);
    assert(memcmp(out + 48, expected + 48, 16) == 0);
    assert(csi_serialize_frame(&info, out, sizeof(expected) - 1) == 0);
    assert(csi_serialize_frame(NULL, out, sizeof(out)) == 0);
    assert(csi_serialize_frame(&info, NULL, sizeof(out)) == 0);
    info.len = CSI_MAX_FRAME_SIZE - CSI_HEADER_SIZE;
    assert(csi_serialize_frame(&info, out, sizeof(out)) == CSI_MAX_FRAME_SIZE);
    info.len++;
    assert(csi_serialize_frame(&info, out, sizeof(out)) == 0);
    info.len = 0;
    assert(csi_serialize_frame(&info, out, sizeof(out)) == 0);
    info.len = 3;
    assert(csi_serialize_frame(&info, out, sizeof(out)) == 0);
    info.len = 4;
    memcpy(info.mac, reconnected.bssid, sizeof(info.mac));

    stream_sender_deinit();
    assert(stream_sender_init_with(NULL, 5005) == -1);
    assert(stream_sender_init_with("bad address", 5005) == -1);
    assert(stream_sender_init_with("127.0.0.1", 0) == -1);
    for (fail_stage = 1; fail_stage <= 5; fail_stage++) {
        assert(stream_sender_init() == -1);
        assert(s_queue == NULL && s_task == NULL && s_done == NULL && s_sock == -1);
    }
    fail_stage = 0;
    assert(stream_sender_init() == 0);
    assert(stream_sender_init() == -1);
    unsigned logs_before = log_count;
    in_callback = true;
    for (unsigned i = 0; i < CONFIG_CSI_SEND_QUEUE_DEPTH + 3; i++) {
        wifi_csi_callback(NULL, &info);
    }
    wifi_csi_callback(NULL, NULL);
    in_callback = false;
    assert(sends == 0 && recv_calls == 0 && delay_count == 0 && log_count == logs_before);
    assert(queued == CONFIG_CSI_SEND_QUEUE_DEPTH);
    assert(queue_items[0].data[4] == runtime_node_id);
    assert(LOAD(s_enqueued) == CONFIG_CSI_SEND_QUEUE_DEPTH);
    assert(LOAD(s_full) == 3 && LOAD(s_dropped) == 3);
    assert(LOAD(s_cb_count) == CONFIG_CSI_SEND_QUEUE_DEPTH + 4);
    assert(LOAD(s_invalid_count) == 1);
    assert(csi_serialize_frame(&info, out, sizeof(out)) > 0);
    assert(out[72] == 4 && out[76] == 0);
    assert(out[80] == CONFIG_CSI_SEND_QUEUE_DEPTH + 4);
    assert(out[84] == CONFIG_CSI_SEND_QUEUE_DEPTH);
    assert(out[56] == 0x88 && out[64] == 0xdd);
    iq[0] = 99;
    assert(queue_items[0].data[CSI_HEADER_SIZE] == 1);
    probes_pending = 8 * (CONFIG_CSI_SEND_QUEUE_DEPTH + 1) + 3;
    worker(NULL);
    assert(probes_pending == 3);
    assert(recv_calls == 8 * (CONFIG_CSI_SEND_QUEUE_DEPTH + 1));
    assert(LOAD(s_probe_received) == recv_calls);
    assert(LOAD(s_success) == CONFIG_CSI_SEND_QUEUE_DEPTH);
    for (unsigned i = 0; i < delay_count; i++) {
        assert(delays[i] >= 1 + configTICK_RATE_HZ / CONFIG_CSI_SEND_MAX_FPS);
    }
    stream_sender_deinit();
    stream_sender_deinit();

    assert(stream_sender_init() == 0);
    unsigned received_before = LOAD(s_probe_received), calls_before = recv_calls;
    worker(NULL); /* An idle worker drains the remaining probes, then EAGAIN. */
    assert(probes_pending == 0 && recv_calls == calls_before + 4);
    assert(LOAD(s_probe_received) == received_before + 3);
    stream_sender_deinit();
    assert(stream_sender_init() == 0);
    recv_error = ENOTCONN; /* Unbound startup socket: no retry or send error. */
    calls_before = recv_calls;
    worker(NULL);
    assert(recv_calls == calls_before + 1 && LOAD(s_errors) == 0);
    stream_sender_deinit();
    recv_error = EAGAIN;

    assert(stream_sender_init() == 0);
    for (unsigned i = 0; i < CONFIG_CSI_SEND_QUEUE_DEPTH; i++) {
        wifi_csi_callback(NULL, &info);
    }
    delay_count = 0;
    send_error = ENOMEM;
    logs_before = log_count;
    worker(NULL);
    /* Backoff doubles from 10 ms and is capped at 1000 ms, one entry per queued frame. */
    unsigned expected_delays[CONFIG_CSI_SEND_QUEUE_DEPTH];
    /* A long failure streak may legitimately cross the periodic stats interval:
     * replay the worker's "log every STATS_MS" rule over the same delays. */
    unsigned expected_stats_logs = 0, elapsed = 0, last = 0;
    for (unsigned i = 0, ms = 10; i < CONFIG_CSI_SEND_QUEUE_DEPTH; i++, ms = ms * 2 > 1000 ? 1000 : ms * 2) {
        expected_delays[i] = expected_delay(ms);
        elapsed += expected_delays[i];
        if (elapsed - last >= ticks_ceil(STATS_MS)) { expected_stats_logs++; last = elapsed; }
    }
    assert(delay_count == CONFIG_CSI_SEND_QUEUE_DEPTH);
    assert(memcmp(delays, expected_delays, sizeof(expected_delays)) == 0);
    assert(LOAD(s_errors) == CONFIG_CSI_SEND_QUEUE_DEPTH);
    assert(csi_serialize_frame(&info, out, sizeof(out)) > 0);
    assert(out[76] == CONFIG_CSI_SEND_QUEUE_DEPTH);
    assert(s_last_errno == ENOMEM && log_count == logs_before + expected_stats_logs);
    stream_sender_deinit();

    assert(stream_sender_init() == 0);
    for (unsigned i = 0; i < CONFIG_CSI_SEND_QUEUE_DEPTH; i++) {
        wifi_csi_callback(NULL, &info);
    }
    delay_count = 0;
    recovery_send = sends + 3;
    worker(NULL);
    const unsigned recovery_delays[] = {
        expected_delay(10), expected_delay(20), expected_delay(0),
        expected_delay(10), expected_delay(20), expected_delay(40),
        expected_delay(80), expected_delay(160),
    };
    assert(memcmp(delays, recovery_delays, sizeof(recovery_delays)) == 0);
    stream_sender_deinit();

    /* Healthy-path pacing: the gap between sends sets the per-board CSI ceiling. */
    unsigned pace = expected_delay(0);
    printf("PACING tick_hz=%u max_fps=%u queue=%u gap_ticks=%u ceiling_hz=%u\n",
           (unsigned)configTICK_RATE_HZ, (unsigned)CONFIG_CSI_SEND_MAX_FPS,
           (unsigned)CONFIG_CSI_SEND_QUEUE_DEPTH, pace, (unsigned)(configTICK_RATE_HZ / pace));

    assert(stream_sender_init() == 0);
    send_error = 0;
    send_elapsed = ticks_ceil(STATS_MS);
    wifi_csi_callback(NULL, &info);
    logs_before = log_count;
    worker(NULL);
    assert(log_count == logs_before + 1);
    stream_sender_deinit();

    assert(stream_sender_init() == 0);
    wifi_csi_callback(NULL, &info);
    unsigned dropped_before = LOAD(s_dropped);
    unsigned sends_before = sends;
    stream_sender_deinit();
    assert(sends == sends_before && LOAD(s_dropped) == dropped_before + 1);
    in_callback = true;
    wifi_csi_callback(NULL, &info);
    in_callback = false;
    assert(LOAD(s_dropped) == dropped_before + 2);
    assert(s_queue == NULL && s_task == NULL && s_done == NULL && s_sock == -1);
    assert(stream_sender_init() == 0);
    unsigned background_before = LOAD(s_background_drops);
    info.mac[0] ^= 1;
    for (unsigned i = 0; i < CONFIG_CSI_SEND_QUEUE_DEPTH; i++) {
        wifi_csi_callback(NULL, &info);
    }
    unsigned reserved = CONFIG_CSI_SEND_QUEUE_DEPTH / 2;
    assert(queued == CONFIG_CSI_SEND_QUEUE_DEPTH - reserved);
    assert(LOAD(s_background_drops) == background_before + reserved);
    memcpy(info.mac, reconnected.bssid, sizeof(info.mac));
    for (unsigned i = 0; i < reserved; i++) wifi_csi_callback(NULL, &info);
    assert(queued == CONFIG_CSI_SEND_QUEUE_DEPTH);
    stream_sender_deinit();
    return 0;
}
"""


class PipelineTest(unittest.TestCase):
    def test_real_firmware_with_host_fakes(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="csi-test-") as temp:
            temp = pathlib.Path(temp)
            (temp / "mock.h").write_text(MOCK_HEADER)
            for name in (
                "esp_wifi_types.h", "esp_wifi.h", "esp_log.h", "esp_system.h",
                "sdkconfig.h", "esp_event.h", "esp_random.h", "esp_timer.h",
                "lwip/sockets.h", "freertos/FreeRTOS.h",
                "freertos/task.h", "freertos/queue.h", "freertos/semphr.h",
            ):
                stub = temp / name
                stub.parent.mkdir(parents=True, exist_ok=True)
                stub.write_text('#include "mock.h"\n')
            fixture = bytes.fromhex((root / "tests" / "v2_frame.hex").read_text())
            harness = HARNESS.replace("SHARED_FIXTURE", ",".join(str(b) for b in fixture))
            (temp / "test.c").write_text(harness)
            binary = temp / "test_pipeline"
            # (tick_rate, max_fps, queue_depth): original build and stage-2 build (PLAN.md)
            configs = [(100, 50, 8), (1000, 50, 8), (100, 150, 32), (1000, 150, 32)]
            ceilings = {}
            for tick_rate, fps, depth in configs:
                with self.subTest(tick_rate=tick_rate, fps=fps, depth=depth):
                    subprocess.run([
                        "gcc", "-std=c11", "-Wall", "-Wextra", "-Werror",
                        "-Wno-unused-parameter", "-fsanitize=undefined", "-fstack-usage", "-g",
                        f"-DconfigTICK_RATE_HZ={tick_rate}",
                        f"-DCONFIG_CSI_SEND_MAX_FPS={fps}", f"-DCONFIG_CSI_SEND_QUEUE_DEPTH={depth}",
                        "-I", str(temp), "-I", str(root / "main"),
                        str(temp / "test.c"), "-o", str(binary),
                    ], check=True)
                    out = subprocess.run([str(binary)], check=True, capture_output=True, text=True).stdout
                    print(out.strip())
                    ceilings[(tick_rate, fps)] = int(out.split("ceiling_hz=")[1].split()[0])
                    usage = [line for report in temp.glob("*.su")
                             for line in report.read_text().splitlines()
                             if line.split("\t")[0].endswith(":sender_task")]
                    self.assertEqual(len(usage), 1)
                    self.assertLessEqual(int(usage[0].split("\t")[1]), 512,
                                         "CSI frame must not be allocated on worker stack")
            # Stage 2 claim: FPS alone is capped by the 100 Hz tick; 1000 Hz tick lifts it.
            self.assertEqual(ceilings[(100, 50)], 33)
            self.assertEqual(ceilings[(100, 150)], 50)
            self.assertGreaterEqual(ceilings[(1000, 150)], 100)


if __name__ == "__main__":
    unittest.main()
