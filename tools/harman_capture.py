#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy>=1.24"]
# ///
"""Harman room-sensor capture tool (RECEIVE ONLY).

Standalone: needs Python 3.10+, numpy, and the HackRF host tools
(hackrf_transfer on PATH).  It never transmits; it only runs
``hackrf_transfer -r``.

What it does
  * HUNT: cycles through all sixteen 2.4 GHz IEEE 802.15.4 channels (4 at a
    time) until it hears the stove's network (the PAN given with --pan).
  * LOCK: sits on that channel, decodes every frame live, logs them, saves a
    short raw-IQ snippet around each stove-network frame, and prints the
    decoded room temperature as reports arrive.
  * If the network goes quiet for --lost-after seconds (it changes channel
    now and then), it goes back to HUNT.
  * Type a note and press Enter at any time; it is timestamped into the log.
  * Ctrl+C stops it and zips the session folder for hand-off.

Usage
  uv run harman_capture.py                 # or: python3 harman_capture.py
  python3 harman_capture.py --help
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import queue
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np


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

VERSION = "1.4"
CHIP_RATE = 2e6
SYMBOL_S = 16e-6


# ============================================================ 802.15.4 PHY

def channel_freq(ch: int) -> float:
    return 2405e6 + 5e6 * (ch - 11)


def _chip_table() -> np.ndarray:
    base = [int(c) for c in "11011001110000110101001000101110"]
    t = [base[-4 * k:] + base[:-4 * k] if k else base for k in range(8)]
    t += [[c ^ (i & 1) for i, c in enumerate(t[k])] for k in range(8)]
    return np.array(t, dtype=np.int8)


CHIPS = _chip_table()


def fcs16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


def _modulate_symbols(symbols, sps):
    chips = np.concatenate([CHIPS[s] for s in symbols]).astype(np.float32) * 2 - 1
    pulse = np.sin(np.pi * np.arange(2 * sps) / (2 * sps)).astype(np.float32)
    n = len(chips)
    i = np.zeros((n + 2) * sps, np.float32)
    q = np.zeros((n + 2) * sps, np.float32)
    for k in range(n):
        (i if k % 2 == 0 else q)[k * sps:k * sps + 2 * sps] += chips[k] * pulse
    return (i + 1j * q).astype(np.complex64)


def _disc(x):
    return np.concatenate([[0.0], np.angle(x[1:] * np.conj(x[:-1]))]).astype(np.float32)


_TPL = {}


def templates(sps):
    if sps not in _TPL:
        out = np.zeros((16, 32), np.float32)
        for s in range(16):
            for prev in range(16):
                d = _disc(_modulate_symbols([prev, s, 0], sps))
                out[s] += np.sign(d[(32 + np.arange(32)) * sps + sps])
        _TPL[sps] = out / 16
    return _TPL[sps]


def demodulate(iq, fs):
    """Return list of (start_sample, psdu bytes, fcs_ok, rssi_db, symbol_err)."""
    sps = int(round(fs / CHIP_RATE))
    tpl = templates(sps)
    d = _disc(iq)
    d -= np.median(d)
    pat = np.concatenate([tpl[0], tpl[0], tpl[7], tpl[10]])
    plen = len(pat)
    n = len(d)
    mag = np.abs(iq)
    out = []
    pos = 0
    while pos < n - plen * sps:
        window = min(n - pos, 400_000)
        seg = np.sign(d[pos:pos + window])
        hits = []
        for ph in range(sps):
            s = seg[ph::sps]
            if len(s) < plen:
                continue
            c = np.correlate(s, pat, mode="valid") / plen
            above = np.flatnonzero(c >= 0.75)
            if len(above):
                k0 = above[0]
                k = k0 + int(np.argmax(c[k0:k0 + 4]))
                hits.append((pos + ph + k * sps, c[k]))
        if not hits:
            pos += max(1, window - plen * sps)
            continue
        first = min(h[0] for h in hits)
        sfd = max((h for h in hits if h[0] - first <= 2 * sps), key=lambda h: h[1])[0]
        data0 = sfd + 4 * 32 * sps

        def sym(j):
            a = data0 + j * 32 * sps
            if a + 32 * sps > n:
                return -1, 1.0
            sc = tpl @ np.sign(d[a:a + 32 * sps:sps]) / 32
            s = int(np.argmax(sc))
            return s, (1 - sc[s]) / 2

        lo, e1 = sym(0)
        hi, e2 = sym(1)
        if lo < 0 or hi < 0:
            break
        length = ((hi << 4) | lo) & 0x7F
        if length < 5:
            pos = sfd + plen * sps
            continue
        syms, errs = [], [e1, e2]
        for j in range(2, 2 + 2 * length):
            s, e = sym(j)
            if s < 0:
                break
            syms.append(s)
            errs.append(e)
        if len(syms) < 2 * length:
            break
        psdu = bytes((syms[2 * k + 1] << 4) | syms[2 * k] for k in range(length))
        ok = fcs16(psdu[:-2]) == (psdu[-2] | psdu[-1] << 8)
        end = data0 + (2 + 2 * length) * 32 * sps
        rssi = float(20 * np.log10(np.median(mag[sfd:end]) + 1e-9))
        out.append((sfd - int(8 * SYMBOL_S * fs), psdu, ok, rssi, float(np.mean(errs))))
        pos = end
    return out


def parse_mac(m: bytes) -> dict:
    if len(m) < 3:
        return {"type": "short"}
    fcf = m[0] | m[1] << 8
    info = {"type": {0: "beacon", 1: "data", 2: "ack", 3: "command"}.get(fcf & 7, "reserved"),
            "security": bool(fcf >> 3 & 1), "pending": bool(fcf >> 4 & 1),
            "ack_req": bool(fcf >> 5 & 1), "pan_compress": bool(fcf >> 6 & 1),
            "dst_mode": fcf >> 10 & 3, "src_mode": fcf >> 14 & 3, "seq": m[2]}
    p = 3

    def take(k):
        nonlocal p
        v = m[p:p + k] if p + k <= len(m) else None
        p += k
        return v

    def addr(mode):
        v = take(2 if mode == 2 else 8) if mode in (2, 3) else None
        return None if v is None else ("0x" + v[::-1].hex() if mode == 2 else ":".join(f"{b:02x}" for b in v[::-1]))

    dst_pan = None
    if info["dst_mode"]:
        v = take(2)
        dst_pan = None if v is None else "0x" + v[::-1].hex()
        info["dst_pan"] = dst_pan
        info["dst"] = addr(info["dst_mode"])
    if info["src_mode"]:
        if info["pan_compress"]:
            info["src_pan"] = dst_pan
        else:
            v = take(2)
            info["src_pan"] = None if v is None else "0x" + v[::-1].hex()
        info["src"] = addr(info["src_mode"])
    info["payload"] = m[p:].hex() if p <= len(m) else ""
    return info


def sensor_reading(payload_hex: str) -> dict | None:
    """Best-effort decode of a Harman sensor report (hypothesis, see README)."""
    try:
        b = bytes.fromhex(payload_hex)
    except ValueError:
        return None
    if len(b) < 18 or b[0] != 0x04 or b[1] != 0x02:
        return None
    if len(b) >= 25 and b[11] == 0x03:  # sensor report
        c = (b[12] | b[13] << 8) / 100.0
        return {"kind": "report", "temp_c": round(c, 2), "temp_f": round(c * 9 / 5 + 32, 2),
                "clock": _clock(b[18], b[19], b[20]), "b16": b[16],
                "app_sum_ok": (sum(b[11:24]) & 0xFF) == b[24]}
    if b[11] == 0x08:  # stove broadcast (clock)
        return {"kind": "stove", "clock": _clock(b[13], b[14], b[15]),
                "app_sum_ok": (sum(b[11:-1]) & 0xFF) == b[-1]}
    return {"kind": f"type{b[11]:02x}", "app_sum_ok": (sum(b[11:-1]) & 0xFF) == b[-1]}


def _clock(b0, b1, b2):
    """Time of day packed in 3 bytes: minute = b0 & 0x3f, hour = b1 & 0x1f,
    second = (b2 >> 4) << 2 | b0 >> 6. The stove broadcasts its clock; the sensor echoes it."""
    return f"{b1 & 0x1f:02d}:{b0 & 0x3f:02d}:{((b2 >> 4) << 2) | (b0 >> 6):02d}"


# ================================================================ DSP

def lowpass(cutoff, fs, ntaps=129):
    n = np.arange(ntaps) - (ntaps - 1) / 2
    h = np.sinc(2 * cutoff / fs * n) * np.blackman(ntaps)
    return (h / h.sum()).astype(np.float32)


def channelize(x, fs, offset, bw=2.6e6, out_fs=10e6):
    d = max(1, int(round(fs / out_fs)))
    t = np.arange(len(x), dtype=np.float64)
    y = x * np.exp(-2j * np.pi * offset / fs * t).astype(np.complex64)
    h = lowpass(bw / 2, fs)
    m = len(h)
    nfft = 1 << int(np.ceil(np.log2(len(y) + m - 1)))
    z = np.fft.ifft(np.fft.fft(y, nfft) * np.fft.fft(h, nfft))[(m - 1) // 2:(m - 1) // 2 + len(y)]
    return z[::d].astype(np.complex64), fs / d


class Decoder:
    NFFT = 64

    def __init__(self, center, fs, channels, threshold_db):
        self.center, self.fs, self.chans, self.thr = center, fs, channels, threshold_db
        f = center + (np.arange(self.NFFT) - self.NFFT / 2) * fs / self.NFFT
        self.bins = {c: np.flatnonzero(np.abs(f - channel_freq(c)) <= 0.9e6) for c in channels}
        self.adj = {}
        for c in channels:
            lo = np.flatnonzero((f - channel_freq(c) <= -2.6e6) & (f - channel_freq(c) >= -4.5e6))
            hi = np.flatnonzero((f - channel_freq(c) >= 2.6e6) & (f - channel_freq(c) <= 4.5e6))
            # Wi-Fi rejection needs both shoulders inside the captured band
            self.adj[c] = np.concatenate([lo, hi]) if len(lo) and len(hi) else np.zeros(0, int)
        self.floor = {c: None for c in channels}
        self.tail = np.zeros(0, np.int8)  # raw interleaved I/Q carried over between blocks
        self.recent: dict = {}
        self.win = np.hanning(self.NFFT).astype(np.float32)

    def reset(self):
        """Forget the carried-over samples (call after skipping blocks)."""
        self.tail = np.zeros(0, np.int8)

    DECIM = 4  # analyse one FFT frame in DECIM for burst detection (frames >= 350 us anyway)

    def feed(self, raw: bytes, t_block: float):
        r = np.concatenate([self.tail, np.frombuffer(raw, dtype=np.int8)])
        probe = np.abs(r[len(self.tail)::17].astype(np.int16))
        peak = int(probe.max()) if len(probe) else 0
        self.last_clip = float(np.mean(probe >= 126)) if len(probe) else 0.0
        nsamp = len(r) // 2
        t0 = t_block - (len(self.tail) // 2) / self.fs
        # Burst detection on every DECIM-th 64-sample frame only: cheap, and still
        # 12.8 us time resolution at 20 Msps.
        n = nsamp // self.NFFT
        frames = r[: n * self.NFFT * 2].reshape(n, self.NFFT, 2)[:: self.DECIM].astype(np.float32)
        xf = (frames[..., 0] + 1j * frames[..., 1]).astype(np.complex64) * self.win
        F = np.fft.fftshift(np.fft.fft(xf, axis=1), axes=1)
        P = F.real ** 2 + F.imag ** 2
        fr_s = self.NFFT * self.DECIM / self.fs
        step = self.NFFT * self.DECIM  # samples per analysed frame
        out = []
        for ch in self.chans:
            p = 10 * np.log10(P[:, self.bins[ch]].mean(axis=1) + 1e-9)
            fl = float(np.median(p))
            self.floor[ch] = fl if self.floor[ch] is None else 0.9 * self.floor[ch] + 0.1 * fl
            hot = np.flatnonzero(p > self.floor[ch] + self.thr)
            if not len(hot):
                continue
            adj = 10 * np.log10(P[:, self.adj[ch]].mean(axis=1) + 1e-9) if len(self.adj[ch]) else None
            groups = [[hot[0], hot[0]]]
            for k in hot[1:]:
                if k - groups[-1][1] <= int(300e-6 / fr_s):
                    groups[-1][1] = k
                else:
                    groups.append([k, k])
            for a, b in groups:
                if (b - a + 1) * fr_s < 200e-6:
                    continue
                if adj is not None and np.median(p[a:b + 1] - adj[a:b + 1]) < 8:
                    continue
                s0 = max(0, a * step - int(250e-6 * self.fs))
                s1 = min(nsamp, (b + 1) * step + int(250e-6 * self.fs))
                if s1 >= nsamp - step:
                    continue  # may continue into the next block; it's in the carried-over tail
                seg = r[2 * s0: 2 * s1].astype(np.float32) / 128.0
                x = (seg[0::2] + 1j * seg[1::2]).astype(np.complex64)
                y, fs2 = channelize(x, self.fs, channel_freq(ch) - self.center)
                for st, psdu, ok, rssi, err in demodulate(y, fs2):
                    t = t0 + s0 / self.fs + st / fs2
                    key = (ch, psdu)
                    if key in self.recent and abs(self.recent[key] - t) < 0.01:
                        continue
                    self.recent[key] = t
                    out.append({"t": t, "channel": ch, "psdu": psdu, "fcs_ok": ok, "rssi_db": rssi,
                                "sym_err": err, "iq": y, "iq_fs": fs2, "iq_start": st})
        if len(self.recent) > 4000:
            self.recent = {k: v for k, v in self.recent.items() if v > t_block - 5}
        keep = int(0.006 * self.fs) * 2
        self.tail = r[-keep:].copy() if len(r) > keep else r.copy()
        return sorted(out, key=lambda d: d["t"]), peak


# ============================================================== session

def _cpu_model():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


class Session:
    def __init__(self, root: Path, args):
        self.dir = root / datetime.now().strftime("session_%Y%m%d_%H%M%S")
        (self.dir / "snippets").mkdir(parents=True)
        self.frames = open(self.dir / "frames.jsonl", "a", buffering=1)
        self.events = open(self.dir / "events.jsonl", "a", buffering=1)
        self.args = args
        self.n_frames = 0
        self.n_target = 0
        self.n_snip = 0
        info = {"tool": "harman_capture", "version": VERSION, "started": datetime.now().isoformat(),
                "host": platform.platform(), "python": sys.version.split()[0],
                "numpy": np.__version__, "cpu_count": os.cpu_count(), "cpu": _cpu_model(),
                "args": vars(args)}
        try:
            info["hackrf_info"] = subprocess.run(["hackrf_info"], capture_output=True, text=True,
                                                 timeout=10).stdout
        except Exception as e:  # noqa: BLE001
            info["hackrf_info"] = f"unavailable: {e}"
        (self.dir / "session.json").write_text(json.dumps(info, indent=2))

    def event(self, kind, **kw):
        rec = {"wall": datetime.now().isoformat(timespec="milliseconds"), "event": kind, **kw}
        self.events.write(json.dumps(rec) + "\n")
        return rec

    def frame(self, f, target_pan, log_all=False):
        mac = parse_mac(f["psdu"][:-2])
        wall = datetime.fromtimestamp(f["t"]).isoformat(timespec="milliseconds")
        rec = {"wall": wall, "t": round(f["t"], 6), "channel": f["channel"], "rssi_db": round(f["rssi_db"], 1),
               "fcs_ok": f["fcs_ok"], "sym_err": round(f["sym_err"], 3), "psdu": f["psdu"].hex(), "mac": mac}
        is_target = mac.get("dst_pan") == target_pan or mac.get("src_pan") == target_pan
        # Joining traffic (beacons, beacon requests, association) may carry no PAN of ours.
        joining = mac.get("type") == "beacon" or (
            mac.get("type") == "command" and mac.get("dst_pan") in (None, "0xffff", target_pan))
        rec["joining"] = joining and not is_target
        if is_target:
            rd = sensor_reading(mac.get("payload", ""))
            if rd:
                rec["reading"] = rd
        rec["target"] = is_target
        # ACKs carry no PAN: keep all of them; tools can match them by seq/timing.
        if is_target or joining or log_all or mac.get("type") == "ack" or self.args.all_frames:
            self.frames.write(json.dumps(rec) + "\n")
            self.n_frames += 1
        if is_target:
            self.n_target += 1
            if not self.args.no_snippets and self.n_snip < self.args.max_snippets:
                a = max(0, f["iq_start"] - int(0.0005 * f["iq_fs"]))
                seg = f["iq"][a:a + int(0.006 * f["iq_fs"])]
                name = f"{wall.replace(':', '').replace('.', '_')}_ch{f['channel']}.npy"
                np.save(self.dir / "snippets" / name, seg)
                (self.dir / "snippets" / (name + ".json")).write_text(json.dumps(
                    {"sample_rate": f["iq_fs"], "channel": f["channel"],
                     "center_freq": channel_freq(f["channel"]), "wall": wall}))
                self.n_snip += 1
        return rec, is_target

    def close_and_zip(self):
        self.frames.close()
        self.events.close()
        zpath = self.dir.with_suffix(".zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in self.dir.rglob("*"):
                zf.write(p, p.relative_to(self.dir.parent))
        return zpath


# ================================================================ radio

class HackRFGone(RuntimeError):
    pass


def preflight(args):
    """Make sure the tools are installed and a HackRF answers before starting."""
    for tool in ("hackrf_info", "hackrf_transfer"):
        if not shutil.which(tool):
            sys.exit(f"'{tool}' not found on PATH. Install the HackRF tools first (see README).")
    try:
        res = subprocess.run(["hackrf_info"], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        sys.exit("hackrf_info hung. Unplug and replug the HackRF, then try again.")
    text = res.stdout + res.stderr
    if "Found HackRF" not in text:
        sys.exit("No HackRF found. Check the USB cable (try another port), then run hackrf_info.\n"
                 + text.strip()[-400:])
    if args.serial and args.serial not in text:
        sys.exit(f"HackRF with serial {args.serial} not found.\n" + text.strip()[-400:])
    return text


def start_rx(center, fs, args, stderr_file, gain):
    exe = shutil.which("hackrf_transfer")
    if not exe:
        sys.exit("hackrf_transfer not found on PATH. Install the HackRF tools first (see README).")
    cmd = [exe, "-r", "-", "-f", str(int(center)), "-s", str(int(fs)),
           # explicit anti-alias filter: 15 MHz at 20 Msps, 7 MHz at 10 Msps
           "-b", str(15_000_000 if fs >= 20e6 else 7_000_000),
           "-l", str(gain[0]), "-g", str(gain[1]), "-a", "1" if args.amp else "0"]
    if args.serial:
        cmd += ["-d", args.serial]
    # stderr goes to a file: hackrf_transfer prints a line every second, and an
    # unread pipe would eventually fill up and freeze it.
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=stderr_file, bufsize=0)


def stop_rx(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def hunt_plan(mode):
    """List of (center_hz, sample_rate, channels) slices to cycle through."""
    if mode == "fast":  # 4 channels per slice at 20 Msps
        return [(2412e6, 20e6, [11, 12, 13, 14]), (2432e6, 20e6, [15, 16, 17, 18]),
                (2452e6, 20e6, [19, 20, 21, 22]), (2472e6, 20e6, [23, 24, 25, 26])]
    # "slow": 2 channels per slice at 10 Msps (half the CPU per second)
    return [((channel_freq(c) + channel_freq(c + 1)) / 2, 10e6, [c, c + 1]) for c in range(11, 27, 2)]


def benchmark(seconds=1.0):
    """Real-time factor of the decoder at 20 Msps on synthetic noise plus a few bursts."""
    fs = 20e6
    rng = np.random.default_rng(1)
    raw = rng.integers(-6, 7, size=int(2 * fs * seconds), dtype=np.int8)
    dec = Decoder(2412e6, fs, [11, 12, 13, 14], 10)
    block = int(0.25 * fs) * 2
    t = time.time()
    for i in range(0, len(raw) - block + 1, block):
        dec.feed(raw[i:i + block].tobytes(), i / 2 / fs)
    return seconds / max(1e-6, time.time() - t)


REGAIN = "regain"


def lower_gain(gain):
    """One 6 dB step down: VGA first (keeps the noise figure), then LNA. None if at minimum."""
    lna, vga = gain
    if vga > 8:
        return (lna, max(8, vga - 6))
    if lna > 0:
        return (lna - 8, vga)
    return None


def listen(center, fs, chans, seconds, args, sess, stats, notes, stop_on_target=False, gain=None):
    """Run one hackrf_transfer session. Returns channel of first target frame (if stop_on_target),
    or REGAIN if the ADC is clipping too often at this gain."""
    gain = gain or (args.lna, args.vga)
    errlog = open(sess.dir / "hackrf_transfer.log", "ab")
    errlog.write(f"\n=== {datetime.now().isoformat()} center={center} fs={fs} ch={chans} "
                 f"lna={gain[0]} vga={gain[1]}\n".encode())
    errlog.flush()
    proc = start_rx(center, fs, args, errlog, gain)
    clip_sum, clip_n = 0.0, 0
    dec = Decoder(center, fs, chans, args.threshold)
    block = int(args.block * fs) * 2
    blocks: queue.Queue = queue.Queue(maxsize=max(2, int(2.0 / args.block)))  # <= 2 s backlog
    counters = {"read": 0, "dropped": 0, "eof": False}

    def reader():
        buf = bytearray()
        while True:
            chunk = proc.stdout.read(block - len(buf))
            if not chunk:
                counters["eof"] = True
                blocks.put(None)
                return
            buf += chunk
            if len(buf) < block:
                continue
            item = (time.time() - (block // 2) / fs, bytes(buf))
            buf.clear()
            counters["read"] += 1
            while True:
                try:
                    blocks.put_nowait(item)
                    break
                except queue.Full:
                    try:
                        blocks.get_nowait()  # drop the oldest block: stay real-time
                        counters["dropped"] += 1
                    except queue.Empty:
                        pass

    threading.Thread(target=reader, daemon=True).start()
    start = time.time()
    last_status = time.time()
    found = None
    processed = 0
    dropped_seen = 0
    busy = 0.0
    try:
        while time.time() - start < seconds:
            while not notes.empty():
                txt = notes.get()
                sess.event("note", text=txt)
                print(f"  [note saved] {txt}")
            try:
                item = blocks.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                proc.wait(timeout=5)
                errlog.flush()
                tail = (sess.dir / "hackrf_transfer.log").read_text(errors="replace")[-800:]
                sess.event("hackrf_exit", returncode=proc.returncode, stderr_tail=tail)
                print("hackrf_transfer stopped unexpectedly:\n" + tail)
                stats["fail_streak"] = stats.get("fail_streak", 0) + (1 if processed == 0 else 0)
                if stats["fail_streak"] >= 3:
                    raise HackRFGone(tail)
                time.sleep(2)
                break
            if counters["dropped"] != dropped_seen:
                dec.reset()  # samples are no longer contiguous
                dropped_seen = counters["dropped"]
            t_block, data = item
            stats["fail_streak"] = 0
            t0 = time.time()
            frames, peak = dec.feed(data, t_block)
            busy += time.time() - t0
            processed += 1
            clip_sum += dec.last_clip
            clip_n += 1
            if args.auto_gain and clip_n == int(2.0 / args.block) and clip_sum / clip_n > args.max_clip:
                sess.event("clipping", channels=chans, lna=gain[0], vga=gain[1],
                           clip_pct=round(100 * clip_sum / clip_n, 3))
                if lower_gain(gain):
                    found = REGAIN
                    break
            stats["peak"] = max(stats.get("peak", 0), peak)
            for f in frames:
                # On a single channel log everything (cheap), so nothing around a rejoin is missed.
                rec, is_target = sess.frame(f, args.pan, log_all=len(chans) == 1)
                if is_target or rec.get("joining"):
                    if is_target:
                        stats["last_target"] = time.time()
                    m = rec["mac"]
                    rd = rec.get("reading") or {}
                    temp = ""
                    if rd.get("kind") == "report":
                        temp = (f"  temp {rd['temp_f']:.2f}F ({rd['temp_c']:.2f}C) clock {rd['clock']} "
                                f"sum={'ok' if rd['app_sum_ok'] else 'BAD'}")
                    elif rd.get("kind") == "stove":
                        temp = f"  stove clock {rd['clock']} sum={'ok' if rd['app_sum_ok'] else 'BAD'}"
                    elif rec.get("joining"):
                        temp = f"  [join traffic, payload {m.get('payload', '')}]"
                    print(f"{rec['wall'][11:]} ch{rec['channel']} {rec['rssi_db']:6.1f}dB "
                          f"{'FCS-ok ' if rec['fcs_ok'] else 'FCS-BAD'} {m.get('type')} "
                          f"{m.get('src')}->{m.get('dst')} seq={m.get('seq')}{temp}")
                    # Lock only on a clean (FCS-ok) frame of the stove network. In hunt mode a
                    # channel 20 MHz away can alias onto a slice's edge channel, so a damaged
                    # frame's channel is not trustworthy.
                    if stop_on_target and found is None and is_target and rec["fcs_ok"]:
                        found = rec["channel"]
                        sess.event("lock_reason", channel=found, psdu=rec["psdu"])
            if time.time() - last_status > 15:
                el = time.time() - last_status
                last_status = time.time()
                total = counters["read"]
                drop_pct = 100.0 * counters["dropped"] / total if total else 0.0
                load = 100.0 * busy / el
                busy = 0.0
                st = sess.event("status", channels=chans, lna=gain[0], vga=gain[1],
                                clip_pct=round(100 * clip_sum / max(1, clip_n), 3), frames_logged=sess.n_frames,
                                stove_frames=sess.n_target, adc_peak=stats["peak"],
                                cpu_load_pct=round(load), dropped_pct=round(drop_pct, 1))
                print(f"  .. {st['wall'][11:19]} ch{chans} | logged {sess.n_frames}, stove {sess.n_target} | "
                      f"gain {gain[0]}/{gain[1]} | ADC peak {stats['peak']}/127, clipped "
                      f"{100 * clip_sum / max(1, clip_n):.2f}%"
                      f" | cpu {load:.0f}% | dropped {drop_pct:.0f}%")
                stats["peak"] = 0
            if found is not None and stop_on_target:
                break
    finally:
        stop_rx(proc)
        errlog.close()
    sess.event("listen_end", channels=chans, blocks_read=counters["read"], blocks_processed=processed,
               blocks_dropped=counters["dropped"])
    return found


def main():
    ap = argparse.ArgumentParser(description="Harman room-sensor capture tool (receive only).")
    ap.add_argument("--out", default="captures", help="folder for session output (default ./captures)")
    ap.add_argument("--pan", help="your stove network's PAN ID, e.g. 0x1234 (needed for hunting; see README)")
    ap.add_argument("--channel", type=int, help="skip hunting and lock on this channel (11-26)")
    ap.add_argument("--minutes", type=float, default=0, help="stop after N minutes (0 = until Ctrl+C)")
    ap.add_argument("--lna", type=int, default=32, choices=range(0, 41, 8), metavar="{0,8,..,40}",
                    help="HackRF LNA gain dB (default 32)")
    ap.add_argument("--vga", type=int, default=24, help="HackRF VGA gain dB, 0-62 step 2 (default 24)")
    ap.add_argument("--amp", action="store_true", help="enable HackRF RF amp (+14 dB; risk of overload)")
    ap.add_argument("--serial", help="HackRF serial number if several are connected")
    ap.add_argument("--dwell", type=float, default=40, help="hunt seconds per 4-channel slice (default 40)")
    ap.add_argument("--lost-after", type=float, default=45, help="re-hunt after N s without stove frames")
    ap.add_argument("--threshold", type=float, default=10, help="burst detection threshold dB (default 10)")
    ap.add_argument("--block", type=float, default=0.25, help=argparse.SUPPRESS)
    ap.add_argument("--no-auto-gain", dest="auto_gain", action="store_false",
                    help="don't lower the gain automatically when the ADC clips")
    ap.add_argument("--max-clip", type=float, default=0.002, help=argparse.SUPPRESS)
    ap.add_argument("--hunt-mode", choices=["auto", "fast", "slow"], default="auto",
                    help="fast = 4 channels at 20 Msps, slow = 2 channels at 10 Msps (auto picks by CPU)")
    ap.add_argument("--all-frames", action="store_true", help="also log other networks' data frames")
    ap.add_argument("--no-snippets", action="store_true", help="don't save raw IQ snippets")
    ap.add_argument("--max-snippets", type=int, default=2000)
    args = ap.parse_args()
    if args.pan is None:
        if args.channel is None:
            ap.error("--pan is required for hunting. To find your stove's PAN, run with --channel N "
                     "(logs every frame on that channel) and pull/reinsert the sensor batteries; see README.")
        args.pan = "none"  # matches no frame: everything on the channel is logged as non-target
    else:
        args.pan = "0x%04x" % int(args.pan, 16)
    if args.vga % 2 or not 0 <= args.vga <= 62:
        ap.error("--vga must be even, 0..62")

    load_acceptance().require("receive the stove's 802.15.4 traffic with a HackRF (receive only)")
    preflight(args)
    sess = Session(Path(args.out), args)
    print(f"Harman capture v{VERSION} (RECEIVE ONLY). Saving to {sess.dir}")
    print("Type a note + Enter at any time (e.g. 'warming sensor in hand'). Ctrl+C to stop and zip.\n")
    sess.event("start", args=vars(args))
    speed = benchmark()
    mode = args.hunt_mode if args.hunt_mode != "auto" else ("fast" if speed >= 2.5 else "slow")
    plan = hunt_plan(mode)
    sess.event("benchmark", realtime_factor_20msps=round(speed, 2), hunt_mode=mode)
    print(f"CPU benchmark: decoder runs {speed:.1f}x real time at 20 Msps -> hunt mode '{mode}'")
    if speed < 1.0:
        print("  Warning: this computer is slow for live decoding; some blocks will be skipped "
              "(the log records how many).")

    notes: queue.Queue = queue.Queue()

    def reader():
        for line in sys.stdin:
            if line.strip():
                notes.put(line.strip())
    threading.Thread(target=reader, daemon=True).start()

    stats = {"peak": 0, "last_target": 0.0}
    deadline = time.time() + args.minutes * 60 if args.minutes else None
    locked = args.channel
    gains: dict = {}  # per-slice (lna, vga) after automatic clipping reduction
    try:
        while deadline is None or time.time() < deadline:
            remaining = (deadline - time.time()) if deadline else 1e9
            if locked is None:
                print(f"HUNT: scanning all 16 channels for PAN {args.pan} "
                      f"({args.dwell:.0f}s per {len(plan[0][2])} channels)")
                sess.event("hunt")
                for center, fs, chans in plan:
                    if deadline and time.time() >= deadline:
                        break
                    while True:
                        g = gains.get(center, (args.lna, args.vga))
                        found = listen(center, fs, chans, min(args.dwell, remaining), args, sess, stats, notes,
                                       stop_on_target=True, gain=g)
                        if found != REGAIN:
                            break
                        gains[center] = lower_gain(g)
                        print(f"  clipping on ch{chans}: lowering gain to LNA {gains[center][0]} / "
                              f"VGA {gains[center][1]} for these channels")
                    if found:
                        locked = found
                        break
                if locked is None:
                    print("  stove network not heard on any channel this pass; repeating. "
                          "(Move the HackRF closer / clearer path if this persists.)")
                    continue
            # LOCK: narrower capture centred 2.5 MHz below the channel (keeps DC spike off it)
            print(f"LOCK: following channel {locked} ({channel_freq(locked) / 1e6:.0f} MHz)")
            sess.event("lock", channel=locked)
            stats["last_target"] = time.time()
            center = channel_freq(locked) - 2.5e6
            while deadline is None or time.time() < deadline:
                seg = min(args.lost_after, (deadline - time.time()) if deadline else args.lost_after)
                g = gains.get(center, (args.lna, args.vga))
                if listen(center, 10e6, [locked], seg, args, sess, stats, notes, gain=g) == REGAIN:
                    gains[center] = lower_gain(g)
                    print(f"  clipping on ch{locked}: lowering gain to LNA {gains[center][0]} / VGA {gains[center][1]}")
                    stats["last_target"] = max(stats["last_target"], time.time() - args.lost_after / 2)
                if time.time() - stats["last_target"] > args.lost_after:
                    print(f"  no stove frames for {args.lost_after:.0f}s on ch{locked}: network probably moved.")
                    sess.event("lost", channel=locked)
                    locked = None if not args.channel else locked
                    break
    except KeyboardInterrupt:
        print("\nStopping...")
    except HackRFGone as e:
        sess.event("abort", reason="hackrf_transfer failed 3 times in a row", detail=str(e)[-400:])
        print("\nStopping: the HackRF stopped responding (unplugged?). Saving what was captured.")
    sess.event("stop", frames=sess.n_frames, stove_frames=sess.n_target, snippets=sess.n_snip)
    z = sess.close_and_zip()
    print(f"\nDone. {sess.n_target} stove-network frames, {sess.n_frames} frames logged.")
    print(f"Send this file back: {z}  ({z.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
