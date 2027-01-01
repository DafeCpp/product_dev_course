#!/usr/bin/env python3
"""
RC Vehicle UDP Telemetry Receiver & Controller.

Receives binary telemetry frames from ESP32 over UDP and writes CSV.
Also sends control commands (START/STOP/STATUS/PING) to ESP32.

Usage:
    # Full cycle: start streaming, record to CSV, stop on Ctrl+C
    python3 udp_telem.py record --esp 192.168.4.1 --csv output.csv

    # Just listen (streaming already started via WebSocket or other means)
    python3 udp_telem.py listen --csv output.csv

    # Send commands only
    python3 udp_telem.py start --esp 192.168.4.1 --port 5555 --hz 100
    python3 udp_telem.py stop --esp 192.168.4.1
    python3 udp_telem.py status --esp 192.168.4.1
    python3 udp_telem.py ping --esp 192.168.4.1

No external dependencies — uses only Python standard library.
"""

from __future__ import annotations

import argparse
import csv
import json
import signal
import socket
import struct
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Protocol constants
# ---------------------------------------------------------------------------

MAGIC = b"\x52\x54"  # "RT"
PACKET_VERSION = 5  # LOS-599
HEADER_SIZE = 7  # 2 magic + 1 version + 4 seq
FRAME_SIZE = 440  # sizeof(TelemetryLogFrame), static_assert в telemetry_log.hpp
PACKET_SIZE = HEADER_SIZE + FRAME_SIZE  # 447 bytes

CONTROL_PORT = 5556
DEFAULT_DATA_PORT = 5555

# Раскладка TelemetryLogFrame (firmware/common/telemetry_log.hpp), little-endian.
# Те же имена, смещения и биты флагов, что FIELD_OFFSETS в веб-парсере
# (firmware/esp32_common/web/app.js), чтобы CSV по UDP совпадал по колонкам
# с выгрузкой из PSRAM; совпадение проверяет sim/tests/test_udp_telem.py.
# (name, offset, type, bit): type — "u32" | "f32" | "u8"; bit — None или номер бита.
FIELDS: list[tuple[str, int, str, int | None]] = [
    ("ts_ms", 0, "u32", None),
    *[(name, 4 + 4 * i, "f32", None) for i, name in enumerate([
        "ax", "ay", "az",
        "gx", "gy", "gz",
        "vx", "vy",
        "slip_deg", "speed_ms",
        "throttle", "steering",
        "pitch_deg", "roll_deg", "yaw_deg",
        "yaw_rate_dps",
        "oversteer_active",
        "rc_throttle", "rc_steering",
        "cmd_throttle", "cmd_steering",
        "ekf_vx_var", "ekf_vy_var", "ekf_r_var", "ekf_yaw_deg",
        "mx", "my", "mz",
        "heading_deg", "heading_rel_deg",
    ])],
    ("test_marker", 124, "u8", None),
    ("zupt_status", 125, "u8", None),
    ("ekf_diverged", 126, "u8", None),
    ("drive_mode", 127, "u8", None),
    ("stab_enabled", 128, "u8", None),
    ("kids_anti_spin_active", 129, "u8", 0),
    ("kids_accel_limit_active", 129, "u8", 1),
    ("kids_speed_limit_active", 129, "u8", 2),
    ("kids_limiters_enabled", 129, "u8", 3),
    ("mag_rejected", 130, "u8", 0),
    ("mag_gate_active", 130, "u8", 1),
    ("rc_ok", 131, "u8", 0),
    ("wifi_ok", 131, "u8", 1),
    ("failsafe_active", 131, "u8", 2),
    ("rc_init_failed", 131, "u8", 3),
    # LOS-19: телеметрия VESC; при esc_valid == 0 остальные esc_* нули
    ("esc_erpm", 132, "f32", None),
    ("esc_v_in", 136, "f32", None),
    ("esc_i_motor", 140, "f32", None),
    ("esc_i_in", 144, "f32", None),
    ("esc_duty", 148, "f32", None),
    ("esc_t_fet", 152, "f32", None),
    ("esc_valid", 156, "u8", None),
    ("esc_fault", 157, "u8", None),
    ("esc_seq", 160, "u32", None),
    ("esc_rx_ms", 164, "u32", None),
    ("esc_age_ms", 168, "u32", None),
    ("esc_rtt_us", 172, "u32", None),
    ("v_drive", 176, "f32", None),
    ("vx_pred", 180, "f32", None),
    ("vx_after", 184, "f32", None),
    ("vy_pred", 188, "f32", None),
    ("v_motor", 192, "f32", None),
    ("speed_R", 196, "f32", None),
    ("speed_innovation", 200, "f32", None),
    ("speed_nis", 204, "f32", None),
    ("speed_received", 208, "u32", None),
    ("speed_accepted", 212, "u32", None),
    ("speed_rejected", 216, "u32", None),
    ("speed_mode", 220, "u8", None),
    ("speed_source", 221, "u8", None),
    ("speed_reason", 222, "u8", None),
    ("speed_tick", 223, "u8", None),
    ("esc_session", 224, "u32", None),
    ("esc_rx_us_lo", 228, "u32", None),
    ("esc_rx_us_hi", 232, "u32", None),
    ("esc_tachometer", 236, "i32", None),
    ("esc_tachometer_abs", 240, "i32", None),
    ("esc_avg_id", 244, "f32", None),
    ("esc_avg_iq", 248, "f32", None),
    ("esc_t_motor", 252, "f32", None),
    ("esc_ah_ticks", 256, "i32", None),
    ("esc_ah_charged_ticks", 260, "i32", None),
    ("esc_wh_ticks", 264, "i32", None),
    ("esc_wh_charged_ticks", 268, "i32", None),
    ("pack_id", 272, "u32", None),
    ("pack_revision", 276, "u32", None),
    ("energy_trip", 280, "u32", None),
    ("energy_segment", 284, "u32", None),
    ("esc_w", 288, "f32", None),
    ("out_ah", 292, "f32", None),
    ("in_ah", 296, "f32", None),
    ("out_wh", 300, "f32", None),
    ("in_wh", 304, "f32", None),
    ("pack_soc", 308, "f32", None),
    ("pack_reserve_wh", 312, "f32", None),
    ("pack_sag_v", 316, "f32", None),
    ("covered_s", 320, "f32", None),
    ("missing_s", 324, "f32", None),
    ("energy_version", 328, "u8", None),
    ("energy_flags", 329, "u8", None),
    ("energy_quality", 330, "u8", None),
    ("energy_reason", 331, "u8", None),
    ("esc_out_ah", 332, "f32", None),
    ("esc_in_ah", 336, "f32", None),
    ("esc_out_wh", 340, "f32", None),
    ("esc_in_wh", 344, "f32", None),
    ("energy_boot", 348, "u32", None),
    ("pack_remaining_ah", 352, "f32", None),
    ("pack_origin", 356, "u8", None),
    ("pack_calibrated", 357, "u8", None),
    ("soc_source", 358, "u8", None),
    ("guard_revision", 360, "u32", None),
    ("guard_reasons", 364, "u32", None),
    ("guard_first", 368, "u32", None),
    ("guard_worst", 372, "u32", None),
    ("guard_age", 376, "u32", None),
    ("guard_sequence", 380, "u32", None),
    ("guard_transitions", 384, "u32", None),
    ("guard_first_ms", 388, "u32", None),
    ("guard_intent", 392, "f32", None),
    ("guard_before", 396, "f32", None),
    ("guard_after", 400, "f32", None),
    ("guard_forward", 404, "f32", None),
    ("guard_reverse", 408, "f32", None),
    ("guard_measured", 412, "f32", None),
    ("guard_threshold", 416, "f32", None),
    ("guard_pulse", 420, "u32", None),
    ("guard_neutral_ms", 424, "u32", None),
    ("guard_suspect_ms", 428, "u32", None),
    ("guard_mode", 432, "u8", None),
    ("guard_state", 433, "u8", None),
    ("guard_fault", 434, "u8", None),
    ("guard_flags", 435, "u8", None),
    ("guard_channel", 436, "u32", None),
]

FIELD_NAMES = [name for name, _, _, _ in FIELDS]

_TYPE_FMT = {"i32": "<i", "u32": "<I", "f32": "<f", "u8": "<B"}


# ---------------------------------------------------------------------------
# Decode
# ---------------------------------------------------------------------------

def decode_frame(frame: bytes) -> tuple:
    """Decode one TelemetryLogFrame (FRAME_SIZE bytes) into FIELD_NAMES order."""
    values = []
    flags = frame[329] if len(frame) >= 360 else 0
    for name, off, typ, bit in FIELDS:
        if (
            (name == "esc_w" and not flags & 1)
            or (name in ("pack_soc", "pack_reserve_wh", "pack_remaining_ah") and not flags & 16)
            or (name == "pack_sag_v" and flags & 17 != 17)
        ):
            values.append(None)
            continue
        if off >= len(frame):
            values.append(None)  # absent in v2/v3
            continue
        v = struct.unpack_from(_TYPE_FMT[typ], frame, off)[0]
        if bit is not None:
            v = (v >> bit) & 1
        values.append(v)
    return tuple(values)


def decode_packet(data: bytes) -> tuple[int, tuple] | None:
    """Decode a UDP telemetry packet. Returns (seq, field_values) or None."""
    if len(data) < HEADER_SIZE:
        return None
    if data[0:2] != MAGIC:
        return None
    version = data[2]
    size = {2: 160, 3: 224, 4: 360, PACKET_VERSION: FRAME_SIZE}.get(version)
    if size is None or len(data) != HEADER_SIZE + size:
        return None
    seq = struct.unpack_from("<I", data, 3)[0]
    return seq, decode_frame(data[HEADER_SIZE:PACKET_SIZE])


# ---------------------------------------------------------------------------
# Control commands
# ---------------------------------------------------------------------------

def send_command(esp_ip: str, command: str, timeout: float = 2.0) -> dict | None:
    """Send a text command to ESP32 control port and return JSON response."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(command.encode(), (esp_ip, CONTROL_PORT))
        data, _ = sock.recvfrom(512)
        return json.loads(data.decode())
    except socket.timeout:
        print(f"Timeout waiting for response from {esp_ip}:{CONTROL_PORT}", file=sys.stderr)
        return None
    finally:
        sock.close()


def cmd_start(args: argparse.Namespace) -> int:
    cmd = f"START {args.port} {args.hz}"
    resp = send_command(args.esp, cmd)
    if resp is None:
        return 1
    print(json.dumps(resp, indent=2))
    return 0 if resp.get("ok") else 1


def cmd_stop(args: argparse.Namespace) -> int:
    resp = send_command(args.esp, "STOP")
    if resp is None:
        return 1
    print(json.dumps(resp, indent=2))
    return 0 if resp.get("ok") else 1


def cmd_status(args: argparse.Namespace) -> int:
    resp = send_command(args.esp, "STATUS")
    if resp is None:
        return 1
    print(json.dumps(resp, indent=2))
    return 0


def cmd_ping(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    resp = send_command(args.esp, "PING")
    rtt_ms = (time.monotonic() - t0) * 1000
    if resp is None:
        return 1
    print(f"Pong: uptime={resp.get('uptime_ms')} ms, RTT={rtt_ms:.1f} ms")
    return 0


# ---------------------------------------------------------------------------
# Listen / Record
# ---------------------------------------------------------------------------

class Receiver:
    def __init__(self, port: int, csv_path: str | None, quiet: bool = False):
        self.port = port
        self.csv_path = csv_path
        self.quiet = quiet
        self.count = 0
        self.dropped = 0
        self.last_seq: int | None = None
        self.start_time = 0.0
        self._running = True
        self._csv_file = None
        self._writer = None

    def stop(self):
        self._running = False

    def run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", self.port))
        sock.settimeout(1.0)  # allow periodic check of _running

        if self.csv_path:
            self._csv_file = open(self.csv_path, "w", newline="")
            self._writer = csv.writer(self._csv_file)
            self._writer.writerow(FIELD_NAMES)

        self.start_time = time.monotonic()
        print(f"Listening on UDP :{self.port}" +
              (f", writing to {self.csv_path}" if self.csv_path else ""))

        try:
            while self._running:
                try:
                    data, addr = sock.recvfrom(1024)
                except socket.timeout:
                    continue

                result = decode_packet(data)
                if result is None:
                    continue

                seq, values = result

                # Loss detection
                if self.last_seq is not None:
                    if seq == 0 and self.last_seq > 0:
                        # ESP32 restarted
                        if not self.quiet:
                            print(f"\n[RESET] seq reset (ESP32 restarted?)", file=sys.stderr)
                    elif seq > self.last_seq + 1:
                        gap = seq - self.last_seq - 1
                        self.dropped += gap
                        if not self.quiet:
                            print(f"\n[LOSS] expected seq={self.last_seq + 1}, "
                                  f"got {seq} (lost {gap})", file=sys.stderr)
                self.last_seq = seq

                # Write CSV
                if self._writer:
                    self._writer.writerow(values)

                self.count += 1

                # Periodic flush and status
                if self.count % 500 == 0:
                    if self._csv_file:
                        self._csv_file.flush()
                    if not self.quiet:
                        elapsed = time.monotonic() - self.start_time
                        rate = self.count / elapsed if elapsed > 0 else 0
                        print(f"\r  {self.count} frames, {self.dropped} lost, "
                              f"{rate:.0f} Hz", end="", flush=True)

        finally:
            sock.close()
            if self._csv_file:
                self._csv_file.close()

        self._print_summary()

    def _print_summary(self):
        elapsed = time.monotonic() - self.start_time
        total = self.count + self.dropped
        loss_pct = (self.dropped / total * 100) if total > 0 else 0
        rate = self.count / elapsed if elapsed > 0 else 0
        print(f"\n--- Summary ---")
        print(f"  Received:  {self.count}")
        print(f"  Lost:      {self.dropped} ({loss_pct:.1f}%)")
        print(f"  Duration:  {elapsed:.1f}s")
        print(f"  Avg rate:  {rate:.1f} Hz")
        if self.csv_path:
            print(f"  CSV:       {self.csv_path}")


def cmd_listen(args: argparse.Namespace) -> int:
    receiver = Receiver(args.port, args.csv, args.quiet)
    signal.signal(signal.SIGINT, lambda *_: receiver.stop())
    receiver.run()
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    """Full cycle: start streaming, listen, stop on Ctrl+C."""
    # Start streaming
    cmd = f"START {args.port} {args.hz}"
    print(f"Sending START to {args.esp}...")
    resp = send_command(args.esp, cmd)
    if resp is None:
        print("Failed to contact ESP32", file=sys.stderr)
        return 1
    if not resp.get("ok"):
        print(f"START failed: {resp}", file=sys.stderr)
        return 1
    print(f"Streaming started: {resp.get('ip')}:{resp.get('port')} @ {resp.get('hz')} Hz")

    # Listen
    receiver = Receiver(args.port, args.csv, args.quiet)

    def on_signal(*_):
        receiver.stop()

    signal.signal(signal.SIGINT, on_signal)
    receiver.run()

    # Stop streaming
    print(f"Sending STOP to {args.esp}...")
    stop_resp = send_command(args.esp, "STOP")
    if stop_resp:
        print(f"Stopped: {json.dumps(stop_resp)}")

    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="RC Vehicle UDP Telemetry Receiver & Controller",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # record
    p = sub.add_parser("record", help="Start streaming + record to CSV + stop on Ctrl+C")
    p.add_argument("--esp", required=True, help="ESP32 IP address")
    p.add_argument("--port", type=int, default=DEFAULT_DATA_PORT, help="UDP data port (default: 5555)")
    p.add_argument("--hz", type=int, default=100, choices=[10, 20, 50, 100], help="Streaming frequency")
    p.add_argument("--csv", default="telemetry.csv", help="Output CSV file (default: telemetry.csv)")
    p.add_argument("--quiet", "-q", action="store_true", help="Suppress progress output")
    p.set_defaults(func=cmd_record)

    # listen
    p = sub.add_parser("listen", help="Listen for telemetry (streaming must already be active)")
    p.add_argument("--port", type=int, default=DEFAULT_DATA_PORT, help="UDP data port (default: 5555)")
    p.add_argument("--csv", default=None, help="Output CSV file (optional)")
    p.add_argument("--quiet", "-q", action="store_true", help="Suppress progress output")
    p.set_defaults(func=cmd_listen)

    # start
    p = sub.add_parser("start", help="Send START command to ESP32")
    p.add_argument("--esp", required=True, help="ESP32 IP address")
    p.add_argument("--port", type=int, default=DEFAULT_DATA_PORT, help="UDP data port")
    p.add_argument("--hz", type=int, default=100, choices=[10, 20, 50, 100])
    p.set_defaults(func=cmd_start)

    # stop
    p = sub.add_parser("stop", help="Send STOP command to ESP32")
    p.add_argument("--esp", required=True, help="ESP32 IP address")
    p.set_defaults(func=cmd_stop)

    # status
    p = sub.add_parser("status", help="Query streaming status")
    p.add_argument("--esp", required=True, help="ESP32 IP address")
    p.set_defaults(func=cmd_status)

    # ping
    p = sub.add_parser("ping", help="Ping ESP32")
    p.add_argument("--esp", required=True, help="ESP32 IP address")
    p.set_defaults(func=cmd_ping)

    args = parser.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
