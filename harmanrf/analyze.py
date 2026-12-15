"""Capture file -> list of decoded packets."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import dsp
from .decode import Packet, decode_runs, split_packets
from .iq import CaptureMeta, read_meta


@dataclass
class Observation:
    time_s: float
    duration_ms: float
    packet: Packet

    def to_dict(self) -> dict:
        return {"time_s": round(self.time_s, 4), "duration_ms": round(self.duration_ms, 2),
                **self.packet.to_dict()}


@dataclass
class Analysis:
    path: str
    meta: CaptureMeta
    observations: list[Observation] = field(default_factory=list)
    bursts: int = 0

    def consensus(self) -> list[tuple[str, int]]:
        """Distinct bit strings, most frequent first."""
        return Counter(o.packet.bits for o in self.observations).most_common()

    def to_dict(self) -> dict:
        best = self.consensus()
        return {
            "path": self.path,
            "label": self.meta.label,
            "target_freq": self.meta.target_freq,
            "bursts": self.bursts,
            "packets": [o.to_dict() for o in self.observations],
            "distinct": [{"bits": b, "count": n} for b, n in best],
        }


def analyze_iq(iq_or_raw: np.ndarray, meta: CaptureMeta, threshold_db: float = 8.0,
               bandwidth_hz: float = 200e3, force_modulation: str | None = None,
               path: str = "<memory>") -> Analysis:
    x, fs = dsp.channelize(iq_or_raw, meta.sample_rate, meta.offset_hz, bandwidth_hz)
    mag = dsp.moving_average(np.abs(x), max(1, int(fs * 4e-6)))
    floor = dsp.noise_floor(mag)
    det_floor = dsp.noise_floor(dsp.moving_average(np.abs(x), max(4, int(fs * 20e-6))))
    bursts = dsp.find_bursts(x, fs, threshold_db=threshold_db, floor=det_floor)
    result = Analysis(path, meta, bursts=len(bursts))
    pad = int(fs * 50e-6)
    for b in bursts:
        seg = b.slice(x, pad)
        demod = dsp.demodulate(seg, fs, floor, force=force_modulation)
        if demod.modulation == "fsk":
            # FSK has no silences inside a packet; repeated packets are separate
            # carrier bursts, so split on the envelope and demodulate each.
            subs = dsp.find_bursts(seg, fs, threshold_db=threshold_db, merge_gap_s=200e-6,
                                   floor=det_floor) or [
                dsp.Burst(0, len(seg), b.snr_db)]
            pieces = [(b.start - pad + s.start, dsp.demodulate(s.slice(seg, pad), fs, floor, "fsk"))
                      for s in subs]
        else:
            pieces = [(b.start - pad, demod)]
        for offset, dm in pieces:
            t = max(0, offset) / fs
            # FSK packets were already isolated by their envelope; long runs of
            # one tone are data, not gaps, so don't split them further.
            chunks = split_packets(dm.runs_us) if dm.modulation == "ook" else [dm.runs_us]
            for runs in chunks:
                if len(runs) < 8:
                    continue
                pkt = decode_runs(runs, dm.modulation, carrier_offset_hz=dm.carrier_offset_hz,
                                  deviation_hz=dm.deviation_hz, snr_db=round(dm.snr_db, 1))
                pkt.notes.extend(dm.notes)
                dur = sum(d for _, d in runs) / 1000
                result.observations.append(Observation(t, dur, pkt))
                t += dur / 1000
    return result


def analyze_file(path: str | Path, meta: CaptureMeta | None = None, **kw) -> Analysis:
    meta = meta or read_meta(path)
    if meta is None:
        raise ValueError(f"{path}: no .json sidecar; pass --rate/--center/--target")
    raw = np.memmap(path, dtype=np.int8, mode="r")
    return analyze_iq(raw, meta, path=str(path), **kw)
