"""Live 802.15.4 sniffer: stream IQ from hackrf_transfer, decode frames on the fly.

Receive only.  Covers every 802.15.4 channel inside the captured bandwidth
(4 channels at 20 Msps).  To keep up in real time it measures per-channel
energy with a short FFT and only runs the demodulator on bursts.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import dataclass

import numpy as np

from . import dsp
from . import ieee802154 as z
from .hackrf import _require, _snap


@dataclass
class SniffConfig:
    center_hz: float = 2472e6
    sample_rate: float = 20e6
    lna_gain: int = 32
    vga_gain: int = 24
    amp: bool = False
    block_s: float = 0.25
    threshold_db: float = 10.0
    pan_filter: int | None = None  # only report frames on this PAN (None = all)


def channels_in(center_hz: float, fs: float) -> list[int]:
    return [n for n in range(11, 27) if abs(z.channel_freq(n) - center_hz) < fs / 2 - 1.5e6]


class BlockDecoder:
    """Decode frames from consecutive raw cs8 blocks (keeps a small overlap)."""

    NFFT = 64

    def __init__(self, cfg: SniffConfig):
        self.cfg = cfg
        self.fs = cfg.sample_rate
        self.chans = channels_in(cfg.center_hz, self.fs)
        freqs = cfg.center_hz + (np.arange(self.NFFT) - self.NFFT / 2) * self.fs / self.NFFT
        self.bins = {n: np.flatnonzero(np.abs(freqs - z.channel_freq(n)) <= 0.9e6) for n in self.chans}
        # "shoulders" 2.6-4.5 MHz away: wideband Wi-Fi fills them, 802.15.4 doesn't
        self.adj = {n: np.flatnonzero((np.abs(freqs - z.channel_freq(n)) >= 2.6e6)
                                      & (np.abs(freqs - z.channel_freq(n)) <= 4.5e6)) for n in self.chans}
        self.floor = {n: None for n in self.chans}
        self.overlap = int(0.006 * self.fs)  # > longest frame (4.3 ms)
        self.tail = np.zeros(0, np.complex64)
        self.tail_t0 = 0.0
        self.seen: dict[int, float] = {}

    def feed(self, raw: bytes, t_block: float) -> list[dict]:
        r = np.frombuffer(raw, dtype=np.int8).astype(np.float32) / 128.0
        x = (r[0::2] + 1j * r[1::2]).astype(np.complex64)
        x = np.concatenate([self.tail, x])
        t0 = t_block - len(self.tail) / self.fs
        out = []
        n = len(x) // self.NFFT
        P = np.abs(np.fft.fftshift(np.fft.fft(x[: n * self.NFFT].reshape(n, self.NFFT), axis=1), axes=1)) ** 2
        frame_s = self.NFFT / self.fs
        for ch in self.chans:
            p = 10 * np.log10(P[:, self.bins[ch]].mean(axis=1) + 1e-9)
            p = np.convolve(p, np.ones(4) / 4, mode="same")
            fl = float(np.median(p))
            self.floor[ch] = fl if self.floor[ch] is None else 0.9 * self.floor[ch] + 0.1 * fl
            hot = np.flatnonzero(p > self.floor[ch] + self.cfg.threshold_db)
            if not len(hot):
                continue
            # group into bursts
            groups = [[hot[0], hot[0]]]
            for k in hot[1:]:
                if k - groups[-1][1] <= int(300e-6 / frame_s):
                    groups[-1][1] = k
                else:
                    groups.append([k, k])
            adj = (10 * np.log10(P[:, self.adj[ch]].mean(axis=1) + 1e-9)
                   if len(self.adj[ch]) else None)
            for a, b in groups:
                if (b - a + 1) * frame_s < 250e-6:
                    continue
                if adj is not None and np.median(p[a:b + 1] - adj[a:b + 1]) < 8:
                    continue  # wideband burst (Wi-Fi), not 802.15.4
                s0 = max(0, a * self.NFFT - int(200e-6 * self.fs))
                s1 = min(len(x), (b + 1) * self.NFFT + int(200e-6 * self.fs))
                if s1 >= len(x) - self.NFFT:  # might continue in next block
                    continue
                seg = x[s0:s1]
                y, fs2 = dsp.channelize(seg, self.fs, z.channel_freq(ch) - self.cfg.center_hz,
                                        bandwidth_hz=2.6e6, decimate_to=10e6)
                for fr in z.demodulate(y, fs2):
                    t = t0 + s0 / self.fs + fr.start_s
                    key = hash((ch, fr.psdu))
                    if key in self.seen and abs(self.seen[key] - t) < 0.01:
                        continue
                    self.seen[key] = t
                    pan = fr.mac.get("dst_pan")
                    if self.cfg.pan_filter is not None and pan != f"0x{self.cfg.pan_filter:04x}":
                        if fr.mac.get("type") != "ack":
                            continue
                    out.append({
                        "time": float(t), "wall": time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t % 1 * 1000):03d}",
                        "channel": ch, "rssi_db": round(float(fr.rssi_db), 1), "fcs_ok": fr.fcs_ok,
                        "psdu": fr.psdu.hex(), "mac": fr.mac,
                    })
        # prune dedupe table
        if len(self.seen) > 5000:
            cutoff = t_block - 10
            self.seen = {k: v for k, v in self.seen.items() if v > cutoff}
        self.tail = x[-self.overlap:]
        return sorted(out, key=lambda d: d["time"])


def run(cfg: SniffConfig, seconds: float | None, emit=None) -> None:
    emit = emit or (lambda d: print(json.dumps(d), flush=True))
    cmd = [_require("hackrf_transfer"), "-r", "-", "-f", str(int(cfg.center_hz)),
           "-s", str(int(cfg.sample_rate)), "-l", str(_snap(cfg.lna_gain, 8, 0, 40)),
           "-g", str(_snap(cfg.vga_gain, 2, 0, 62)), "-a", "1" if cfg.amp else "0"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    dec = BlockDecoder(cfg)
    block_bytes = int(cfg.block_s * cfg.sample_rate) * 2
    start = time.time()
    samples = 0
    lag_warned = False
    try:
        assert proc.stdout is not None
        buf = bytearray()
        while seconds is None or time.time() - start < seconds:
            chunk = proc.stdout.read(block_bytes - len(buf))
            if not chunk:
                break
            buf += chunk
            if len(buf) < block_bytes:
                continue
            t_block = start + samples / cfg.sample_rate
            samples += block_bytes // 2
            for d in dec.feed(bytes(buf), t_block):
                emit(d)
            buf.clear()
            lag = (time.time() - start) - samples / cfg.sample_rate
            if lag > 2 and not lag_warned:
                print(json.dumps({"warning": f"decoder falling behind by {lag:.1f}s"}), file=sys.stderr)
                lag_warned = True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
