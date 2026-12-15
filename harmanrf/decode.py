"""Turn run lengths into bits.

Cheap 433/315 MHz sensors almost always use one of a handful of line codes:

* PWM  - every bit is a pulse + gap with a constant period; the pulse width
         (short/long) carries the bit.  Typical of OOK remotes/sensors.
* PPM  - constant pulse width, the gap length carries the bit.
* NRZ  - each symbol period is simply high or low (common with FSK, usually
         preceded by a 1010... preamble and a sync word).
* Manchester - NRZ symbols taken in pairs, 10 / 01.

We infer the scheme from the clusters of run durations and decode with it,
but we also always keep the raw NRZ symbol string so a human can override.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np


@dataclass
class Cluster:
    center: float
    count: int


def cluster(values: list[float], tol: float = 0.3) -> list[Cluster]:
    """Greedy 1-D clustering: a value joins a cluster if within ``tol`` of its mean."""
    groups: list[list[float]] = []
    for v in sorted(values):
        if groups and v <= np.mean(groups[-1]) * (1 + tol):
            groups[-1].append(v)
        else:
            groups.append([v])
    return [Cluster(float(np.median(g)), len(g)) for g in groups]


def significant(clusters: list[Cluster], total: int, frac: float = 0.05) -> list[Cluster]:
    keep = [c for c in clusters if c.count >= max(2, frac * total)]
    return keep or clusters


@dataclass
class Packet:
    modulation: str
    encoding: str
    bits: str
    symbols: str  # raw NRZ symbols at the unit rate (always present)
    timing_us: dict
    carrier_offset_hz: float = 0.0
    deviation_hz: float = 0.0
    snr_db: float = 0.0
    alternates: dict = field(default_factory=dict)  # other plausible decodings
    notes: list[str] = field(default_factory=list)

    @property
    def hex(self) -> str:
        return bits_to_hex(self.bits)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["hex"] = self.hex
        d["nbits"] = len(self.bits)
        return d


def bits_to_hex(bits: str) -> str:
    if not bits:
        return ""
    padded = bits + "0" * (-len(bits) % 4)
    return "".join(f"{int(padded[i:i + 4], 2):x}" for i in range(0, len(padded), 4))


def split_packets(runs: list[tuple[int, float]], gap_us: float | None = None
                  ) -> list[list[tuple[int, float]]]:
    """Split on long low runs and strip leading/trailing silence."""
    if not runs:
        return []
    if gap_us is None:
        durations = [d for _, d in runs]
        short = np.percentile(durations, 50)
        gap_us = max(8 * short, 1500.0)
    packets: list[list[tuple[int, float]]] = [[]]
    for level, d in runs:
        if level == 0 and d >= gap_us:
            if packets[-1]:
                packets.append([])
            continue
        packets[-1].append((level, d))
    out = []
    for p in packets:
        while p and p[0][0] == 0:
            p = p[1:]
        while p and p[-1][0] == 0:
            p = p[:-1]
        if len(p) >= 8:
            out.append(p)
    return out


def unit_period(durations: list[float]) -> float:
    """Estimate the base symbol period T from runs that are ~integer multiples of it."""
    cl = significant(cluster(durations), len(durations))
    t0 = min(c.center for c in cl)
    mult = np.maximum(1, np.round(np.asarray(durations) / t0))
    keep = mult <= 12
    return float(np.sum(np.asarray(durations)[keep]) / np.sum(mult[keep]))


def to_symbols(runs: list[tuple[int, float]], t: float) -> str:
    return "".join(str(level) * max(1, int(round(d / t))) for level, d in runs)


def manchester(symbols: str, one: str = "10") -> tuple[str, int]:
    """Best-alignment Manchester decode. Returns (bits, invalid_pair_count)."""
    zero = one[::-1]
    best = ("", 10**9)
    for off in (0, 1):
        bits, bad = [], 0
        for i in range(off, len(symbols) - 1, 2):
            pair = symbols[i: i + 2]
            if pair == one:
                bits.append("1")
            elif pair == zero:
                bits.append("0")
            else:
                bad += 1
        if bad < best[1]:
            best = ("".join(bits), bad)
    return best


def _is_multiple_set(centers: list[float], t: float, tol: float = 0.2) -> bool:
    return all(abs(c / t - round(c / t)) <= tol for c in centers)


def decode_runs(runs: list[tuple[int, float]], modulation: str, **meta) -> Packet:
    highs = [d for lv, d in runs if lv == 1]
    lows = [d for lv, d in runs if lv == 0]
    hc = significant(cluster(highs), len(highs))
    lc = significant(cluster(lows), len(lows)) if lows else []
    t = unit_period(highs + lows)
    symbols = to_symbols(runs, t)
    timing = {"unit": round(t, 1),
              "high_clusters": [round(c.center, 1) for c in hc],
              "low_clusters": [round(c.center, 1) for c in lc]}
    alternates: dict = {"nrz": symbols}
    notes: list[str] = []

    # --- Manchester: every run is 1T or 2T and pairs decode cleanly.  Checked
    # first because the validity test is strict; PWM with long=2*short would
    # otherwise look similar.
    centers = [c.center for c in hc + lc]
    clean_multiples = _is_multiple_set(centers, t)
    mults = sorted({int(round(c / t)) for c in centers})
    man_bits, bad = manchester(symbols)
    alternates["manchester_ieee"] = manchester(symbols, one="01")[0]
    if clean_multiples and mults and max(mults) <= 2 and bad <= max(1, len(symbols) // 40):
        if bad:
            notes.append(f"{bad} invalid Manchester pairs (often the preamble/sync)")
        return Packet(modulation, "manchester", man_bits, symbols, timing,
                      alternates=alternates, notes=notes, **meta)

    # --- PWM: two pulse widths, roughly constant pulse+gap period.
    if len(hc) == 2 and len(lc) in (1, 2) and hc[1].center / hc[0].center > 1.5:
        split = (hc[0].center + hc[1].center) / 2
        periods = [runs[i][1] + runs[i + 1][1] for i in range(len(runs) - 1)
                   if runs[i][0] == 1 and runs[i + 1][0] == 0]
        period = float(np.median(periods)) if periods else 0.0
        steady = bool(periods) and np.mean(
            np.abs(np.asarray(periods) - period) <= 0.15 * period) >= 0.8
        if steady:
            bits = "".join("1" if d > split else "0" for lv, d in runs if lv == 1)
            timing.update(short=round(hc[0].center, 1), long=round(hc[1].center, 1),
                          period=round(period, 1))
            alternates["pwm_inverted"] = bits.translate(str.maketrans("01", "10"))
            return Packet(modulation, "pwm", bits, symbols, timing, alternates=alternates,
                          notes=notes, **meta)

    # --- PPM: one pulse width, two gap widths.
    if len(hc) == 1 and len(lc) == 2 and lc[1].center / lc[0].center > 1.5:
        split = (lc[0].center + lc[1].center) / 2
        bits = "".join("1" if d > split else "0" for lv, d in runs if lv == 0)
        timing.update(pulse=round(hc[0].center, 1), short_gap=round(lc[0].center, 1),
                      long_gap=round(lc[1].center, 1))
        return Packet(modulation, "ppm", bits, symbols, timing, alternates=alternates,
                      notes=notes, **meta)

    # --- NRZ: anything else that is a multiple of one period.
    if not clean_multiples:
        notes.append("run lengths are not clean multiples of one period; timing guess is shaky")
    return Packet(modulation, "nrz", symbols, symbols, timing, alternates=alternates,
                  notes=notes, **meta)


def strip_preamble(bits: str, min_len: int = 8) -> tuple[str, str]:
    """Split a leading 1010... (or 0101...) run off the front. Returns (preamble, rest)."""
    i = 0
    while i + 1 < len(bits) and bits[i] != bits[i + 1]:
        i += 1
    if i + 1 >= min_len:
        return bits[: i + 1], bits[i + 1:]
    return "", bits
