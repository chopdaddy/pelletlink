"""IQ file I/O.

HackRF's native format is interleaved signed 8-bit I/Q ("cs8").  Every capture
we write gets a JSON sidecar (``<file>.json``) holding the tuning metadata so
later steps don't need it repeated on the command line.  The cs8 file itself
opens directly in inspectrum / URH / GNU Radio for manual inspection.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np


@dataclass
class CaptureMeta:
    sample_rate: float
    center_freq: float  # frequency the HackRF LO was tuned to
    target_freq: float  # frequency of the signal of interest
    lna_gain: int = 32
    vga_gain: int = 20
    amp: bool = False
    label: str | None = None  # free-form, e.g. the temperature shown on the sensor
    extra: dict = field(default_factory=dict)

    @property
    def offset_hz(self) -> float:
        """Where the target sits relative to the recorded baseband."""
        return self.target_freq - self.center_freq


def sidecar_path(path: str | Path) -> Path:
    return Path(str(path) + ".json")


def write_meta(path: str | Path, meta: CaptureMeta) -> None:
    sidecar_path(path).write_text(json.dumps(asdict(meta), indent=2) + "\n")


def read_meta(path: str | Path) -> CaptureMeta | None:
    p = sidecar_path(path)
    if not p.exists():
        return None
    return CaptureMeta(**json.loads(p.read_text()))


def load_cs8(path: str | Path, max_samples: int | None = None) -> np.ndarray:
    count = -1 if max_samples is None else 2 * max_samples
    raw = np.fromfile(path, dtype=np.int8, count=count)
    raw = raw[: len(raw) // 2 * 2].astype(np.float32)
    return (raw[0::2] + 1j * raw[1::2]) / 128.0


def to_cs8(iq: np.ndarray, peak: float = 0.9) -> bytes:
    """Convert complex baseband to cs8 bytes, normalising to ``peak`` full scale."""
    m = np.max(np.abs(iq)) if len(iq) else 0.0
    if m > 0:
        iq = iq * (peak / m)
    out = np.empty(2 * len(iq), dtype=np.int8)
    out[0::2] = np.clip(np.round(iq.real * 127), -127, 127)
    out[1::2] = np.clip(np.round(iq.imag * 127), -127, 127)
    return out.tobytes()


def save_cs8(path: str | Path, iq: np.ndarray, peak: float = 0.9) -> None:
    Path(path).write_bytes(to_cs8(iq, peak))
