"""UDP receiver for ESP32 CSI nodes - replaces csi-room-sensing main.rs::udp_receiver_task
and radio_probe.rs, without the web/motion/localization layers.

- Receives datagrams, parses them with frame.parse (same rules as esp32.rs).
- Optionally records every datagram, including malformed ones, to packets.jsonl in the
  same format as csi-room-sensing's Recorder: {"bytes_hex","received_unix_s","peer"}.
- Sends the same 23-byte probe back to every board seen in the last 5 s, so the AP keeps
  sending traffic to the boards (that traffic is what produces CSI). INTERVAL is 50 ms
  as in the original; PLAN.md stage 2 proposes 10 ms (--probe-ms 10).
- Prints per-board valid-sample rate every few seconds (gate 2 in PLAN.md).
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from collections import defaultdict
from pathlib import Path

from .frame import FrameError, lltf47, parse

PROBE_PAYLOAD = b"wifi-densepose-probe-v1"
MAX_PEER_AGE_S = 5.0
MAX_PEERS = 64


class Peers:
    """Recently seen boards, bounded (port of radio_probe.rs::Peers)."""

    def __init__(self):
        self._seen: dict[tuple, float] = {}

    def observe(self, peer, now):
        self._seen = {p: t for p, t in self._seen.items() if now - t < MAX_PEER_AGE_S}
        if peer not in self._seen and len(self._seen) >= MAX_PEERS:
            del self._seen[min(self._seen, key=self._seen.get)]
        self._seen[peer] = now

    def recent(self, now):
        return [p for p, t in self._seen.items() if now - t < MAX_PEER_AGE_S]


class RateStats:
    def __init__(self):
        self.reset()

    def reset(self):
        self.t0 = time.monotonic()
        self.total = 0
        self.bad = 0
        self.per_node = defaultdict(lambda: {"all": 0, "ap_lltf": 0, "fw_drop": None})

    def report(self):
        dt = time.monotonic() - self.t0
        parts = [f"{dt:5.1f}s pkts={self.total} bad={self.bad}"]
        for node in sorted(self.per_node):
            s = self.per_node[node]
            parts.append(f"node{node}: {s['all'] / dt:5.1f} Hz all, {s['ap_lltf'] / dt:5.1f} Hz AP-LLTF"
                         f" (fw_dropped={s['fw_drop']})")
        return " | ".join(parts)


def run(port, record_dir=None, probe_ms=50, report_s=5.0, duration_s=None, bind="0.0.0.0"):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind((bind, port))
    if hasattr(socket, "SIO_UDP_CONNRESET"):
        # Windows: an ICMP "port unreachable" for a probe sent to a board that went away
        # would otherwise make the next recvfrom raise ConnectionResetError.
        sock.ioctl(socket.SIO_UDP_CONNRESET, False)
    sock.settimeout(min(probe_ms / 1000.0, 0.05))

    out = None
    session = None
    if record_dir:
        session = Path(record_dir) / time.strftime("csi-%Y%m%d-%H%M%S")
        session.mkdir(parents=True, exist_ok=False)
        out = (session / "packets.jsonl").open("w", encoding="utf-8")
        (session / "manifest.json").write_text(json.dumps({
            "format": "packets.jsonl compatible with csi-room-sensing Recorder",
            "udp_port": port, "probe_interval_ms": probe_ms, "started_unix_s": time.time(),
        }, indent=2), encoding="utf-8")
        print(f"recording to {session}", flush=True)

    peers = Peers()
    stats = RateStats()
    next_probe = time.monotonic()
    next_report = time.monotonic() + report_s
    end = None if duration_s is None else time.monotonic() + duration_s
    print(f"listening on udp {bind}:{port}, probe every {probe_ms} ms", flush=True)
    try:
        while end is None or time.monotonic() < end:
            try:
                data, peer = sock.recvfrom(4096)
                now_unix = time.time()
                peers.observe(peer, time.monotonic())
                stats.total += 1
                if out:
                    out.write(json.dumps({"bytes_hex": data.hex(), "received_unix_s": now_unix,
                                          "peer": f"{peer[0]}:{peer[1]}"}) + "\n")
                try:
                    f = parse(data)
                    s = stats.per_node[f.node_id]
                    s["all"] += 1
                    if f.metadata:
                        s["fw_drop"] = f.metadata.firmware_dropped
                    if f.from_associated_ap:
                        lltf47(f)
                        s["ap_lltf"] += 1
                except FrameError:
                    stats.bad += 1
            except (socket.timeout, ConnectionResetError):
                pass
            mono = time.monotonic()
            if mono >= next_probe:
                for p in peers.recent(mono):
                    try:
                        sock.sendto(PROBE_PAYLOAD, p)
                    except OSError:
                        pass
                next_probe = mono + probe_ms / 1000.0
            if mono >= next_report:
                print(stats.report(), flush=True)
                if out:
                    out.flush()
                stats.reset()
                next_report = mono + report_s
    except KeyboardInterrupt:
        pass
    finally:
        if out:
            out.close()
        sock.close()
    return session


def main(argv=None):
    ap = argparse.ArgumentParser(description="Receive (and optionally record) ESP32 CSI over UDP")
    ap.add_argument("--port", type=int, default=5105, help="UDP port the boards send to (firmware target_port)")
    ap.add_argument("--record-dir", help="write <dir>/csi-<time>/packets.jsonl")
    ap.add_argument("--probe-ms", type=int, default=50, help="probe interval; original 50, PLAN.md stage 2 suggests 10")
    ap.add_argument("--report-s", type=float, default=5.0)
    ap.add_argument("--duration-s", type=float, help="stop after N seconds (e.g. 60 for gate 2)")
    a = ap.parse_args(argv)
    run(a.port, a.record_dir, a.probe_ms, a.report_s, a.duration_s)


if __name__ == "__main__":
    sys.exit(main())
