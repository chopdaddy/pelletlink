#!/usr/bin/env python3
"""Store Wi-Fi credentials (and optionally the MQTT URI) on the Harman bridge over USB.

The password is read with getpass and written only to the board's flash (NVS).

    python3 tools/bridge_setup.py [--port /dev/ttyACM0] [--ssid MyNetwork] --mqtt mqtt://192.0.2.10:1883
"""
import argparse
import re
import getpass
import os
import select
import time
import sys
import tty
from pathlib import Path


def load_acceptance():
    """Load harmanrf/acceptance.py (risk acknowledgement) from next to this file or ../harmanrf/."""
    import importlib.util
    here = Path(__file__).resolve().parent
    for cand in (here / "acceptance.py", here.parent / "harmanrf" / "acceptance.py"):
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("harmanrf_acceptance", cand)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    sys.exit("acceptance.py not found: keep the repository layout, or copy harmanrf/acceptance.py "
             "next to this tool.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--ssid")
    ap.add_argument("--mqtt", help="broker URI, e.g. mqtt://192.0.2.10:1883 (needed on first setup)")
    ap.add_argument("--hostname", help='network hostname (default "pelletlink"); letters, digits, hyphens, max 32')
    a = ap.parse_args()
    if a.hostname is not None and not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,30}[A-Za-z0-9])?", a.hostname):
        ap.error("--hostname: 1-32 letters, digits or hyphens, not starting or ending with a hyphen")
    # Always ask again here: this prepares a board that can transmit to the stove.
    load_acceptance().require("configure the bridge, which can transmit to and control a pellet stove",
                              force=True)
    fd = os.open(a.port, os.O_RDWR | os.O_NOCTTY)
    tty.setraw(fd)
    # Record the acceptance on the board too; the firmware refuses to transmit without it.
    os.write(fd, b"accept\n")
    time.sleep(0.5)
    if a.hostname:
        os.write(fd, f"host\t{a.hostname}\n".encode())   # applied by the restart after the Wi-Fi step
        time.sleep(0.5)
    if a.mqtt:
        os.write(fd, f"mqtt\t{a.mqtt}\n".encode())
        time.sleep(3)
    ssid = a.ssid or input("Wi-Fi SSID: ")
    pw = getpass.getpass(f"Password for {ssid}: ")
    if "\t" in ssid or "\t" in pw or "\n" in ssid + pw:
        raise SystemExit("SSID/password may not contain tabs or newlines")
    os.write(fd, f"wifi\t{ssid}\t{pw}\n".encode())
    print("Sent. The board restarts and joins Wi-Fi (5 GHz preferred). Watching for 60 s...")
    end, buf = time.time() + 60, b""
    while time.time() < end:
        r, _, _ = select.select([fd], [], [], 1)
        if r:
            try:
                buf += os.read(fd, 4096)
            except OSError:          # USB re-enumerates on restart
                os.close(fd)
                time.sleep(2)
                fd = os.open(a.port, os.O_RDWR | os.O_NOCTTY)
                tty.setraw(fd)
                continue
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                s = line.decode(errors="replace").strip()
                if '"ev":"wifi"' in s or '"ev":"mqtt"' in s or '"ev":"saved"' in s:
                    print(" ", s)
                    if '"connected"' in s:
                        print("Done: the bridge is on Wi-Fi and MQTT.")
                        return
    print("No MQTT connection seen yet; check the SSID/password and broker.")


if __name__ == "__main__":
    main()
