"""Thin wrappers around the hackrf command-line tools.

Using hackrf_transfer / hackrf_sweep as subprocesses (rather than libhackrf
bindings) keeps the dependency footprint at "the hackrf package from your
distro" and means the device is only held open while a command is running,
so other programs can use it between captures.

Receive only: this module never transmits.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .iq import CaptureMeta, write_meta


class HackRFError(RuntimeError):
    pass


def _require(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise HackRFError(
            f"'{tool}' not found on PATH. Install the HackRF host tools "
            "(Fedora: sudo dnf install hackrf; Debian/Ubuntu: sudo apt install hackrf)."
        )
    return path


def info() -> str:
    res = subprocess.run([_require("hackrf_info")], capture_output=True, text=True)
    if res.returncode != 0:
        raise HackRFError(res.stderr.strip() or "hackrf_info failed")
    return res.stdout


def _snap(value: int, step: int, lo: int, hi: int) -> int:
    return int(min(hi, max(lo, round(value / step) * step)))


def record(
    path: str | Path,
    target_freq: float,
    seconds: float,
    sample_rate: float = 2e6,
    offset_hz: float = 250e3,
    lna_gain: int = 32,
    vga_gain: int = 20,
    amp: bool = False,
    label: str | None = None,
) -> CaptureMeta:
    """Record ``seconds`` of IQ around ``target_freq``.

    The LO is tuned ``offset_hz`` below the target so the HackRF's DC spike
    doesn't land on top of the signal; analysis shifts it back.
    """
    lna_gain = _snap(lna_gain, 8, 0, 40)
    vga_gain = _snap(vga_gain, 2, 0, 62)
    center = target_freq - offset_hz
    n = int(seconds * sample_rate)
    cmd = [
        _require("hackrf_transfer"),
        "-r", str(path),
        "-f", str(int(center)),
        "-s", str(int(sample_rate)),
        "-n", str(n),
        "-l", str(lna_gain),
        "-g", str(vga_gain),
        "-a", "1" if amp else "0",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise HackRFError(f"hackrf_transfer failed:\n{res.stderr.strip()}")
    meta = CaptureMeta(
        sample_rate=sample_rate,
        center_freq=center,
        target_freq=target_freq,
        lna_gain=lna_gain,
        vga_gain=vga_gain,
        amp=amp,
        label=label,
    )
    write_meta(path, meta)
    return meta


# Bands where a battery-powered room sensor plausibly lives (MHz).
DEFAULT_BANDS = [(300, 320), (340, 350), (420, 440), (860, 870), (900, 930)]


@dataclass
class ScanHit:
    freq_hz: float
    peak_db: float
    floor_db: float
    hits: int  # number of sweeps in which the bin rose well above its floor
    sweeps: int

    @property
    def excess_db(self) -> float:
        return self.peak_db - self.floor_db


def scan(
    seconds: float = 60.0,
    bands: list[tuple[int, int]] | None = None,
    bin_width: int = 50_000,
    lna_gain: int = 32,
    vga_gain: int = 20,
    amp: bool = False,
    threshold_db: float = 12.0,
    progress=None,
) -> list[ScanHit]:
    """Run hackrf_sweep and look for *intermittent* emitters.

    A room sensor transmits a short burst every ~15-60 s, so we rank bins by
    how far their peak rises above their own median (constant carriers like
    broadcast or the HackRF's own spurs have a high median and rank low).
    """
    bands = bands or DEFAULT_BANDS
    exe = _require("hackrf_sweep")
    cmd = [exe, "-w", str(bin_width), "-l", str(_snap(lna_gain, 8, 0, 40)),
           "-g", str(_snap(vga_gain, 2, 0, 62)), "-a", "1" if amp else "0"]
    for lo, hi in bands:
        cmd += ["-f", f"{lo}:{hi}"]
    samples: dict[float, list[float]] = defaultdict(list)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    start = time.monotonic()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            parts = line.strip().split(",")
            if len(parts) < 7:
                continue
            try:
                hz_low = float(parts[2])
                width = float(parts[4])
                dbs = [float(x) for x in parts[6:]]
            except ValueError:
                continue
            for i, db in enumerate(dbs):
                samples[round(hz_low + (i + 0.5) * width)].append(db)
            if progress and time.monotonic() - start > 0:
                progress(time.monotonic() - start)
            if time.monotonic() - start >= seconds:
                break
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    if not samples:
        err = proc.stderr.read() if proc.stderr else ""
        raise HackRFError(f"hackrf_sweep produced no data:\n{err.strip()}")

    hits: list[ScanHit] = []
    for f, vals in samples.items():
        a = np.asarray(vals)
        floor = float(np.median(a))
        peak = float(a.max())
        n_hits = int(np.sum(a > floor + threshold_db))
        if peak - floor >= threshold_db:
            hits.append(ScanHit(f, peak, floor, n_hits, len(a)))
    return merge_hits(hits, bin_width)


def merge_hits(hits: list[ScanHit], bin_width: float) -> list[ScanHit]:
    """Collapse runs of adjacent bins into one hit (keeping the strongest bin)."""
    clusters: list[list[ScanHit]] = []
    for h in sorted(hits, key=lambda h: h.freq_hz):
        if clusters and h.freq_hz - clusters[-1][-1].freq_hz <= 2.5 * bin_width:
            clusters[-1].append(h)
        else:
            clusters.append([h])
    merged = []
    for c in clusters:
        best = max(c, key=lambda h: h.excess_db)
        merged.append(ScanHit(best.freq_hz, best.peak_db, best.floor_db,
                              max(h.hits for h in c), best.sweeps))
    return sorted(merged, key=lambda h: -h.excess_db)
