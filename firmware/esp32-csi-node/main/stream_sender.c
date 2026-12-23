/** UDP transmission runs only in the worker, never in the WiFi callback. */
#include "stream_sender.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "esp_log.h"
#include "esp_system.h"
#include "lwip/sockets.h"
#include "sdkconfig.h"

static const char *TAG = "stream_sender";
static int s_sock = -1;
static struct sockaddr_in s_dest_addr;
static QueueHandle_t s_queue;
static SemaphoreHandle_t s_done;
static TaskHandle_t s_task;
static portMUX_TYPE s_gate = portMUX_INITIALIZER_UNLOCKED;
static bool s_accepting;

/* Cumulative across restarts, like the collector's received counter. */
static uint32_t s_enqueued, s_success, s_dropped, s_full, s_errors;
static uint32_t s_background_drops;
static uint32_t s_probe_received;
static int s_last_errno;

#define COUNT(counter) __atomic_fetch_add(&(counter), 1, __ATOMIC_RELAXED)
#define LOAD(counter) __atomic_load_n(&(counter), __ATOMIC_RELAXED)
#define STATS_MS 10000
#define BACKOFF_MIN_MS 10
#define BACKOFF_MAX_MS 1000

static TickType_t ticks_ceil(unsigned ms)
{
    return (ms * configTICK_RATE_HZ + 999) / 1000;
}

static void log_stats(void)
{
    uint32_t received, invalid;
    csi_collector_get_stats(&received, &invalid);
    ESP_LOGI(TAG, "CSI received=%lu enqueued=%lu success=%lu drop=%lu "
             "full=%lu background_drop=%lu invalid=%lu error=%lu probe_received=%lu last_errno=%d heap=%lu min_heap=%lu stack_free_min=%lu",
             (unsigned long)received, (unsigned long)LOAD(s_enqueued),
             (unsigned long)LOAD(s_success),
             (unsigned long)(LOAD(s_dropped) + invalid),
             (unsigned long)LOAD(s_full), (unsigned long)LOAD(s_background_drops), (unsigned long)invalid,
             (unsigned long)LOAD(s_errors), (unsigned long)LOAD(s_probe_received), s_last_errno,
             (unsigned long)esp_get_free_heap_size(),
             (unsigned long)esp_get_minimum_free_heap_size(),
             (unsigned long)uxTaskGetStackHighWaterMark(NULL));
}

static void sender_task(void *arg)
{
    (void)arg;
    /* One worker owns this buffer; do not consume its stack with a 2 KiB frame. */
    static stream_sender_frame_t frame;
    const TickType_t rate_ticks =
        1 + (configTICK_RATE_HZ + CONFIG_CSI_SEND_MAX_FPS - 1) / CONFIG_CSI_SEND_MAX_FPS;
    TickType_t last_stats = xTaskGetTickCount();
    unsigned backoff_ms = 0;

    /* Only the stop notification permits exit, so deinit never notifies a
     * handle that the worker has already deleted. */
    while (ulTaskNotifyTake(pdTRUE, 0) == 0) {
        /* Discard return-route probes without starving CSI sends or stop checks.
         * The nonblocking socket may not be bound until the first send. */
        uint8_t probe[64];
        for (unsigned i = 0; i < 8; i++) {
            if (recvfrom(s_sock, probe, sizeof(probe), 0, NULL, NULL) < 0) {
                break;
            }
            COUNT(s_probe_received);
        }
        if (xQueueReceive(s_queue, &frame, ticks_ceil(100)) == pdTRUE) {
            if (ulTaskNotifyTake(pdTRUE, 0) != 0) {
                COUNT(s_dropped);
                break;
            }
            int sent = sendto(s_sock, frame.data, frame.len, 0,
                              (struct sockaddr *)&s_dest_addr, sizeof(s_dest_addr));
            if (sent == (int)frame.len) {
                COUNT(s_success);
                backoff_ms = 0;
            } else {
                s_last_errno = sent < 0 ? errno : EIO;
                COUNT(s_errors);
                COUNT(s_dropped);
                backoff_ms = backoff_ms == 0 ? BACKOFF_MIN_MS : backoff_ms * 2;
                if (backoff_ms > BACKOFF_MAX_MS) {
                    backoff_ms = BACKOFF_MAX_MS;
                }
            }
            TickType_t delay = ticks_ceil(backoff_ms);
            if (delay < rate_ticks) {
                delay = rate_ticks;
            }
            /* The extra rate tick accounts for tick phase at the send boundary.
             * A stop notification interrupts pacing/backoff, not a send. */
            if (ulTaskNotifyTake(pdTRUE, delay) != 0) {
                break;
            }
        }
        TickType_t now = xTaskGetTickCount();
        if ((TickType_t)(now - last_stats) >= ticks_ceil(STATS_MS)) {
            log_stats();
            last_stats = now;
        }
    }
    xSemaphoreGive(s_done);
    vTaskDelete(NULL);
}

static int sender_init_internal(const char *ip, uint16_t port)
{
    if (s_queue != NULL || ip == NULL || port == 0) {
        return -1;
    }
    memset(&s_dest_addr, 0, sizeof(s_dest_addr));
    s_dest_addr.sin_family = AF_INET;
    s_dest_addr.sin_port = htons(port);
    if (inet_pton(AF_INET, ip, &s_dest_addr.sin_addr) != 1) {
        return -1;
    }
    s_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (s_sock < 0) {
        return -1;
    }
    /* Never let a congested socket prevent bounded worker shutdown. */
    if (fcntl(s_sock, F_SETFL, O_NONBLOCK) < 0) {
        stream_sender_deinit();
        return -1;
    }
    s_done = xSemaphoreCreateBinary();
    QueueHandle_t queue = xQueueCreate(CONFIG_CSI_SEND_QUEUE_DEPTH,
                                       sizeof(stream_sender_frame_t));
    portENTER_CRITICAL(&s_gate);
    s_queue = queue;
    portEXIT_CRITICAL(&s_gate);
    if (s_done == NULL || queue == NULL ||
        xTaskCreate(sender_task, "csi_udp", 8192, NULL, 5, &s_task) != pdPASS) {
        stream_sender_deinit();
        return -1;
    }
    portENTER_CRITICAL(&s_gate);
    s_accepting = true;
    portEXIT_CRITICAL(&s_gate);
    ESP_LOGI(TAG, "UDP worker ready: queue=%d max_fps=%d",
             CONFIG_CSI_SEND_QUEUE_DEPTH, CONFIG_CSI_SEND_MAX_FPS);
    return 0;
}

int stream_sender_init(void)
{
    return sender_init_internal(CONFIG_CSI_TARGET_IP, CONFIG_CSI_TARGET_PORT);
}

int stream_sender_init_with(const char *ip, uint16_t port)
{
    return sender_init_internal(ip, port);
}

bool stream_sender_enqueue(const stream_sender_frame_t *frame)
{
    if (frame == NULL || frame->len < CSI_HEADER_SIZE ||
        frame->len > CSI_MAX_FRAME_SIZE) {
        COUNT(s_dropped);
        return false;
    }
    bool accepted = false;
    const bool associated_ap = frame->data[20] == 2 && (frame->data[70] & 1) &&
        memcmp(frame->data + 34, frame->data + 40, 6) == 0;
    /* Protect queue lifetime against deinit; only a bounded queue copy here. */
    portENTER_CRITICAL(&s_gate);
    if (s_accepting) {
        unsigned queued = uxQueueMessagesWaiting(s_queue);
        unsigned background_limit = (CONFIG_CSI_SEND_QUEUE_DEPTH + 1) / 2;
        /* Keep capacity for AP samples instead of letting unrelated traffic starve them. */
        if (!associated_ap && CONFIG_CSI_SEND_QUEUE_DEPTH > 1 &&
            queued >= background_limit && queued < CONFIG_CSI_SEND_QUEUE_DEPTH) {
            COUNT(s_background_drops);
        } else {
            accepted = xQueueSend(s_queue, frame, 0) == pdTRUE;
            if (!accepted) {
                COUNT(s_full);
            }
        }
    }
    if (accepted) {
        COUNT(s_enqueued);
    } else {
        COUNT(s_dropped);
    }
    portEXIT_CRITICAL(&s_gate);
    return accepted;
}

void stream_sender_get_stats(uint32_t *dropped, uint32_t *errors, uint32_t *enqueued)
{
    *dropped = LOAD(s_dropped);
    *errors = LOAD(s_errors);
    *enqueued = LOAD(s_enqueued);
}

void stream_sender_deinit(void)
{
    portENTER_CRITICAL(&s_gate);
    s_accepting = false;
    portEXIT_CRITICAL(&s_gate);
    if (s_task != NULL) {
        xTaskNotifyGive(s_task);
        xSemaphoreTake(s_done, portMAX_DELAY);
        s_task = NULL;
    }
    portENTER_CRITICAL(&s_gate);
    QueueHandle_t queue = s_queue;
    s_queue = NULL;
    portEXIT_CRITICAL(&s_gate);
    if (queue != NULL) {
        __atomic_fetch_add(&s_dropped, uxQueueMessagesWaiting(queue), __ATOMIC_RELAXED);
        vQueueDelete(queue);
    }
    if (s_done != NULL) {
        vSemaphoreDelete(s_done);
        s_done = NULL;
    }
    if (s_sock >= 0) {
        close(s_sock);
        s_sock = -1;
    }
}
