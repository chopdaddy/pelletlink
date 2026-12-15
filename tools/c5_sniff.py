#!/usr/bin/env python3
"""Read the ESP32-C5 sniffer's JSON lines from USB serial, decode and log them.

Receive only: the only thing sent to the board is an optional "c<N>" / "h" line
to choose a channel or restart hunting.

    python3 tools/c5_sniff.py [--port /dev/ttyACM0] [--channel 12] [--all]
"""
import argparse
import importlib.util
import json
import os
import sys
import termios
import tty
from datetime import datetime
from pathlib import Path

_spec = importlib.util.spec_from_file_location("hc", Path(__file__).with_name("harman_capture.py"))
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)


def main():
    sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--channel", type=int, help="lock on this channel instead of hunting")
    ap.add_argument("--all", action="store_true", help="print other networks' frames too")
    ap.add_argument("--log", default=None, help="JSONL log file (default captures/c5_<time>.jsonl)")
    args = ap.parse_args()
    hc.load_acceptance().require("receive the stove's 802.15.4 traffic with the ESP32 sniffer (receive only)")
    log = Path(args.log or f"captures/c5_{datetime.now():%Y%m%d_%H%M%S}.jsonl")
    log.parent.mkdir(parents=True, exist_ok=True)

    fd = os.open(args.port, os.O_RDWR | os.O_NOCTTY)
    tty.setraw(fd)
    termios.tcflush(fd, termios.TCIFLUSH)
    if args.channel:
        os.write(fd, f"c{args.channel}\n".encode())
    print(f"Listening on {args.port}, logging to {log}. Ctrl+C to stop.")
    buf = b""
    with open(log, "a", buffering=1) as out:
        try:
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line.startswith(b"{"):
                        if line:
                            print("  [board]", line.decode(errors="replace"))
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    ev["wall"] = datetime.now().isoformat(timespec="milliseconds")
                    if ev.get("ev") != "frame":
                        out.write(json.dumps(ev) + "\n")
                        print(f"  .. {ev['wall'][11:19]} {json.dumps({k: v for k, v in ev.items() if k != 'wall'})}")
                        continue
                    mac = hc.parse_mac(bytes.fromhex(ev["psdu"]))
                    ev["mac"] = mac
                    rd = hc.sensor_reading(mac.get("payload", "")) if ev["stove"] else None
                    if rd:
                        ev["reading"] = rd
                    out.write(json.dumps(ev) + "\n")
                    if not (ev["stove"] or args.all):
                        continue
                    extra = ""
                    if rd and rd.get("kind") == "report":
                        extra = (f"  temp {rd['temp_f']:.2f}F ({rd['temp_c']:.2f}C) clock {rd['clock']} "
                                 f"sum={'ok' if rd['app_sum_ok'] else 'BAD'}")
                    elif rd and rd.get("kind") == "stove":
                        extra = f"  stove clock {rd['clock']} sum={'ok' if rd['app_sum_ok'] else 'BAD'}"
                    print(f"{ev['wall'][11:23]} ch{ev['ch']} {ev['rssi']:4d}dBm lqi{ev['lqi']:3d} "
                          f"{mac.get('type')} {mac.get('src')}->{mac.get('dst')} seq={mac.get('seq')}{extra}")
        except KeyboardInterrupt:
            print(f"\nStopped. Log: {log}")
        finally:
            os.close(fd)


if __name__ == "__main__":
    main()
