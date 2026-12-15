"""Protocol description + encoder/modulator.

A protocol file (JSON) captures everything learned from analysis:

{
  "name": "harman-room-sensor",
  "frequency_hz": 433920000,       # measured carrier (target + carrier offset)
  "modulation": "ook",             # ook | fsk
  "deviation_hz": 0,               # fsk only
  "encoding": "pwm",               # pwm | ppm | nrz | manchester
  "timing_us": {"short": 250, "long": 750, "period": 1000},
  "inverted": false,               # swap 1/0 before line coding
  "template": "1010...",           # data bits of a real captured packet
  "prefix_runs": [[1, 500], [0, 4000]],   # sync pulses etc, sent before the bits
  "suffix_runs": [],
  "preamble": "",                  # raw symbols before the bits (nrz/manchester)
  "fields": [
     {"name": "temperature", "start": 16, "length": 8, "scale": 1, "offset": 0,
      "unit": "F", "lsb_first": false, "bcd": false}
  ],
  "checksum": {"kind": "sum", "data_start": 0, "data_end": 24, "position": 24, "width": 8},
  "repeats": 3,
  "repeat_gap_us": 10000
}

Strategy: we *replay a real packet* (the template) and only overwrite the
fields we understand, then recompute the checksum.  That way any bits we
don't understand (sensor ID, flags) stay exactly as the stove expects.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .checksums import ChecksumSpec


@dataclass
class Field:
    name: str
    start: int
    length: int
    scale: float = 1.0
    offset: float = 0.0
    unit: str = ""
    lsb_first: bool = False
    bcd: bool = False
    signed: bool = False

    def encode(self, value: float) -> str:
        raw = int(round(value * self.scale + self.offset))
        if self.bcd:
            digits = f"{abs(raw):0{self.length // 4}d}"[-(self.length // 4):]
            bits = "".join(f"{int(d):04b}" for d in digits)
        else:
            lo = -(1 << (self.length - 1)) if self.signed else 0
            hi = (1 << (self.length - 1)) - 1 if self.signed else (1 << self.length) - 1
            if not lo <= raw <= hi:
                raise ValueError(f"{self.name}={value} encodes to {raw}, outside {lo}..{hi}")
            bits = f"{raw & ((1 << self.length) - 1):0{self.length}b}"
        return bits[::-1] if self.lsb_first else bits

    def decode(self, bits: str) -> float:
        b = bits[self.start: self.start + self.length]
        if self.lsb_first:
            b = b[::-1]
        if self.bcd:
            raw = int("".join(str(int(b[i:i + 4], 2)) for i in range(0, len(b), 4)))
        else:
            raw = int(b, 2)
            if self.signed and raw >= 1 << (self.length - 1):
                raw -= 1 << self.length
        return (raw - self.offset) / self.scale


@dataclass
class Protocol:
    frequency_hz: float
    modulation: str
    encoding: str
    timing_us: dict
    template: str
    name: str = "harman-room-sensor"
    deviation_hz: float = 0.0
    inverted: bool = False
    prefix_runs: list = field(default_factory=list)
    suffix_runs: list = field(default_factory=list)
    preamble: str = ""
    fields: list[Field] = field(default_factory=list)
    checksum: ChecksumSpec = field(default_factory=lambda: ChecksumSpec("none"))
    repeats: int = 3
    repeat_gap_us: float = 10000.0

    # ------------------------------------------------------------ I/O
    @classmethod
    def load(cls, path: str | Path) -> "Protocol":
        d = json.loads(Path(path).read_text())
        d["fields"] = [Field(**f) for f in d.get("fields", [])]
        d["checksum"] = ChecksumSpec(**d.get("checksum", {"kind": "none"}))
        return cls(**d)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2) + "\n")

    def field(self, name: str) -> Field:
        for f in self.fields:
            if f.name == name:
                return f
        raise KeyError(f"protocol has no field {name!r}")

    # ---------------------------------------------------------- encode
    def packet_bits(self, **values: float) -> str:
        bits = self.template
        for name, value in values.items():
            f = self.field(name)
            bits = bits[: f.start] + f.encode(value) + bits[f.start + f.length:]
        return self.checksum.apply(bits)

    def runs(self, bits: str) -> list[tuple[int, float]]:
        if self.inverted:
            bits = bits.translate(str.maketrans("01", "10"))
        t = self.timing_us
        out: list[tuple[int, float]] = [tuple(r) for r in self.prefix_runs]
        if self.encoding == "pwm":
            for b in bits:
                hi = t["long"] if b == "1" else t["short"]
                out += [(1, hi), (0, t["period"] - hi)]
        elif self.encoding == "ppm":
            for b in bits:
                out += [(1, t["pulse"]), (0, t["long_gap"] if b == "1" else t["short_gap"])]
            out.append((1, t["pulse"]))
        elif self.encoding in ("nrz", "manchester"):
            sym = bits if self.encoding == "nrz" else "".join("10" if b == "1" else "01" for b in bits)
            sym = self.preamble + sym
            i = 0
            while i < len(sym):
                j = i
                while j < len(sym) and sym[j] == sym[i]:
                    j += 1
                out.append((int(sym[i]), (j - i) * t["unit"]))
                i = j
        else:
            raise ValueError(f"unknown encoding {self.encoding!r}")
        out += [tuple(r) for r in self.suffix_runs]
        return out

    # -------------------------------------------------------- modulate
    def modulate_runs(self, runs: list[tuple[int, float]], fs: float) -> np.ndarray:
        """Baseband IQ for one packet, centred at 0 Hz."""
        levels = np.empty(0, dtype=np.int8)
        chunks, t_acc, n_acc = [], 0.0, 0
        for level, us in runs:
            t_acc += us * 1e-6
            n = int(round(t_acc * fs)) - n_acc
            n_acc += n
            chunks.append(np.full(n, level, dtype=np.int8))
        levels = np.concatenate(chunks) if chunks else levels
        if self.modulation == "ook":
            return levels.astype(np.complex64)
        if self.modulation == "fsk":
            freq = np.where(levels == 1, self.deviation_hz, -self.deviation_hz)
            phase = 2 * np.pi * np.cumsum(freq) / fs
            iq = np.exp(1j * phase).astype(np.complex64)
            # soften the key-up/key-down edges a little
            ramp = min(len(iq) // 10, int(fs * 20e-6))
            if ramp > 1:
                w = np.hanning(2 * ramp)
                iq[:ramp] *= w[:ramp]
                iq[-ramp:] *= w[ramp:]
            return iq
        raise ValueError(f"unknown modulation {self.modulation!r}")

    def build_iq(self, fs: float = 2e6, offset_hz: float = 0.0, lead_us: float = 2000,
                 **values: float) -> np.ndarray:
        """Full transmission (all repeats) with the signal at ``offset_hz`` from DC."""
        pkt = self.modulate_runs(self.runs(self.packet_bits(**values)), fs)
        gap = np.zeros(int(self.repeat_gap_us * 1e-6 * fs), dtype=np.complex64)
        lead = np.zeros(int(lead_us * 1e-6 * fs), dtype=np.complex64)
        parts = [lead]
        for i in range(self.repeats):
            parts.append(pkt)
            parts.append(gap if i < self.repeats - 1 else lead)
        iq = np.concatenate(parts)
        if offset_hz:
            t = np.arange(len(iq))
            iq = iq * np.exp(2j * np.pi * offset_hz / fs * t).astype(np.complex64)
        return iq
