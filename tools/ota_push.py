#!/usr/bin/env python3
"""Update the bridge firmware over the network (OTA).

Serves the built image over HTTP from this computer, tells the bridge to fetch it
(MQTT harman_stove/ota/set "<url> <sha256>"), and follows its progress on
harman_stove/ota until the new firmware confirms itself after reconnecting to MQTT.
If it doesn't, the bridge rolls back to the previous firmware on its own.

    python3 tools/ota_push.py --mqtt mqtt://192.0.2.10:1883

Needs: the bridge running firmware 1.5 or later (flashed once over USB with the OTA
partition table), and the bridge able to reach this computer on --http-port.

If the bridge cannot reach this computer (many Wi-Fi access points isolate wireless
clients from each other), put the .bin on a machine it can reach, such as the MQTT
broker host, serve it there (python3 -m http.server 8070) and pass --url; the SHA-256
is still computed from --bin here, so the two files must be identical.
No dependencies beyond the Python standard library.
"""
import argparse
import hashlib
import http.server
import importlib.util
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
TOPIC_SET, TOPIC_PROGRESS = "harman_stove/ota/set", "harman_stove/ota"


def load_acceptance():
    p = ROOT / "harmanrf" / "acceptance.py"
    spec = importlib.util.spec_from_file_location("harmanrf_acceptance", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- minimal MQTT 3.1.1 (QoS 0)

def _rl(n):
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _s(x):
    b = x.encode()
    return struct.pack("!H", len(b)) + b


class Mqtt:
    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=10)
        cid = f"pelletlink-ota-{int(time.time()) % 100000}"
        var = _s("MQTT") + bytes([4, 0x02]) + struct.pack("!H", 60)
        self._send(0x10, var + _s(cid))
        if self._read()[0] >> 4 != 2:
            raise SystemExit("MQTT: no CONNACK")
        self.last_ping = time.time()

    def _send(self, hdr, body):
        self.sock.sendall(bytes([hdr]) + _rl(len(body)) + body)

    def _read(self):
        h = self._recv(1)[0]
        mult, n = 1, 0
        while True:
            b = self._recv(1)[0]
            n += (b & 0x7F) * mult
            mult *= 128
            if not b & 0x80:
                break
        return h, self._recv(n)

    def _recv(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise SystemExit("MQTT: connection closed")
            buf += chunk
        return buf

    def subscribe(self, topic):
        self._send(0x82, struct.pack("!H", 1) + _s(topic) + b"\x00")

    def publish(self, topic, msg):
        self._send(0x30, _s(topic) + msg.encode())

    def poll(self, timeout):
        """Return (topic, payload) for the next PUBLISH, or None after timeout."""
        if time.time() - self.last_ping > 30:
            self._send(0xC0, b"")
            self.last_ping = time.time()
        self.sock.settimeout(timeout)
        try:
            h, body = self._read()
        except socket.timeout:
            return None
        if h >> 4 != 3:
            return None
        tl = struct.unpack("!H", body[:2])[0]
        p = 2 + tl + (2 if (h >> 1) & 3 else 0)
        return body[2:2 + tl].decode(), body[p:].decode(errors="replace")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mqtt", required=True, help="broker URI, e.g. mqtt://192.0.2.10:1883")
    ap.add_argument("--bin", default=str(ROOT / "firmware/bridge/build/harman_bridge.bin"))
    ap.add_argument("--http-port", type=int, default=8070)
    ap.add_argument("--host", help="address the bridge should use to reach this computer (default: auto)")
    ap.add_argument("--url", help="fetch the image from this http:// URL instead of serving it from here")
    ap.add_argument("--timeout", type=int, default=420, help="seconds to wait for confirmation")
    a = ap.parse_args()

    load_acceptance().require("update the bridge firmware, which can transmit to and control a pellet stove")

    image = Path(a.bin).read_bytes()
    sha = hashlib.sha256(image).hexdigest()
    u = urlparse(a.mqtt)
    if u.scheme != "mqtt" or not u.hostname:
        ap.error("--mqtt must look like mqtt://host:1883")
    if not a.host and not a.url:   # the local address that routes to the broker, which is on the bridge's network
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((u.hostname, u.port or 1883))
        a.host = s.getsockname()[0]
        s.close()

    name = f"/harman_bridge-{sha[:12]}.bin"
    fetched = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != name:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(image)))
            self.end_headers()
            self.wfile.write(image)
            fetched.set()

        def log_message(self, *args):
            pass

    if a.url:
        if not a.url.startswith("http://"):
            ap.error("--url must start with http://")
        srv, url = None, a.url
    else:
        srv = http.server.ThreadingHTTPServer(("0.0.0.0", a.http_port), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://{a.host}:{a.http_port}{name}"
    print(f"Image  {a.bin} ({len(image)} bytes)\nSHA256 {sha}\nURL    {url}")

    m = Mqtt(u.hostname, u.port or 1883)
    m.subscribe(TOPIC_PROGRESS)
    time.sleep(0.5)
    m.publish(TOPIC_SET, f"{url} {sha}")
    print("Update command sent; waiting for the bridge...")
    end = time.time() + a.timeout
    restarting = False
    while time.time() < end:
        msg = m.poll(2)
        if not msg:
            continue
        topic, payload = msg
        print("  bridge:", payload)
        if payload.startswith("failed"):
            if "cannot connect" in payload and not a.url:
                print(f"The bridge cannot reach {url}. Wi-Fi client isolation? Serve the file from a host"
                      " the bridge can reach (e.g. the MQTT broker) and use --url; see --help.")
            sys.exit(1)
        if payload.startswith("installed"):
            restarting = True
            print("Waiting for the new firmware to reconnect and confirm itself (up to 5 min)...")
        if payload == "new firmware confirmed" and restarting:
            print("Done.")
            if srv:
                srv.shutdown()
            return
    print("No confirmation in time. If the new firmware could not reconnect, the bridge rolls back"
          " to the previous one 5 min after restarting." if restarting else
          "No response: is the bridge online and running firmware 1.5 or later?"
          + ("" if fetched.is_set() or a.url else f" Can it reach {a.host}:{a.http_port}? If not, see --url."))
    sys.exit(2)


if __name__ == "__main__":
    main()
