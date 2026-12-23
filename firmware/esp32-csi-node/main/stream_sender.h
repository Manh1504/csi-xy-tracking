/**
 * @file stream_sender.h
 * @brief UDP stream sender for CSI frames.
 */

#ifndef STREAM_SENDER_H
#define STREAM_SENDER_H

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include "csi_collector.h"

/** Queue items own the complete serialized frame, never an IDF buffer pointer. */
typedef struct {
    size_t len;
    uint8_t data[CSI_MAX_FRAME_SIZE];
} stream_sender_frame_t;

/**
 * Initialize the UDP sender.
 * Creates the bounded queue, UDP socket, and sender task.
 * Init/deinit must be serialized by the application, not called from callbacks.
 *
 * @return 0 on success, -1 on error.
 */
int stream_sender_init(void);

/**
 * Initialize the UDP sender with explicit IP and port.
 * Used when configuration is loaded from NVS at runtime.
 *
 * @param ip   Aggregator IP address string (e.g. "192.168.1.20").
 * @param port Aggregator UDP port.
 * @return 0 on success, -1 on error.
 */
int stream_sender_init_with(const char *ip, uint16_t port);

/**
 * Copy a serialized CSI frame into the queue without waiting for space.
 * The caller can reuse its buffer immediately, including on queue-full drops.
 *
 * @param frame Application-owned serialized frame.
 * @return true if enqueued; false if full, stopped, or invalid.
 */
bool stream_sender_enqueue(const stream_sender_frame_t *frame);

/** Atomic-only snapshot; no queue locks or waits, safe in the CSI callback. */
void stream_sender_get_stats(uint32_t *dropped, uint32_t *errors, uint32_t *enqueued);

/**
 * Reject new frames, wake and join the worker, discard pending frames, and
 * release resources. Safe while CSI callbacks are running; not ISR-safe.
 */
void stream_sender_deinit(void);

#endif /* STREAM_SENDER_H */
