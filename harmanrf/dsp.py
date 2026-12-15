"""Signal processing: burst detection, modulation classification, demodulation.

Everything here works on complex baseband numpy arrays and needs only numpy.
The goal is to turn a raw capture into a list of *run lengths* (how long the
signal stayed in state 1 / state 0, in microseconds) per burst; decode.py
turns those into bits.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


# ---------------------------------------------------------------- filtering

def lowpass_taps(cutoff_hz: float, fs: float, ntaps: int = 129) -> np.ndarray:
    ntaps |= 1
    n = np.arange(ntaps) - (ntaps - 1) / 2
    h = np.sinc(2 * cutoff_hz / fs * n) * np.blackman(ntaps)
    return (h / h.sum()).astype(np.float32)


def shift(iq: np.ndarray, freq_hz: float, fs: float) -> np.ndarray:
    """Move a signal at +freq_hz down to 0 Hz."""
    if freq_hz == 0:
        return iq
    t = np.arange(len(iq), dtype=np.float64)
    return iq * np.exp(-2j * np.pi * freq_hz / fs * t).astype(np.complex64)


def channelize(iq: np.ndarray, fs: float, offset_hz: float, bandwidth_hz: float = 200e3,
               decimate_to: float = 500e3, chunk: int = 1 << 21) -> tuple[np.ndarray, float]:
    """Shift the target to DC, low-pass it, and decimate. Returns (iq, new_fs).

    Streams through the input with overlap-save FFT convolution so a 30 s,
    2 Msps capture doesn't need gigabytes of RAM or minutes of CPU.  ``iq``
    may be complex samples or a raw interleaved int8 (cs8) array/memmap.
    """
    raw = iq.dtype == np.int8
    total = len(iq) // 2 if raw else len(iq)
    d = max(1, int(fs // decimate_to))
    taps = lowpass_taps(min(bandwidth_hz / 2, 0.45 * fs / d), fs)
    m = len(taps)
    chunk = min(chunk, 1 << int(np.ceil(np.log2(max(total, 64)))))  # don't pad tiny inputs
    chunk = max(chunk - chunk % d, d * 64)
    nfft = 1 << int(np.ceil(np.log2(chunk + m - 1)))
    H = np.fft.fft(taps, nfft)
    out = []
    history = np.zeros(m - 1, dtype=np.complex64)
    w = -2j * np.pi * offset_hz / fs
    delay = (m - 1) // 2  # keep output aligned with input sample indices
    for start in range(0, total, chunk):
        if raw:
            r = np.asarray(iq[2 * start: 2 * (start + chunk)], dtype=np.float32) / 128.0
            x = r[0::2] + 1j * r[1::2]
        else:
            x = iq[start: start + chunk]
        n = np.arange(start, start + len(x), dtype=np.float64)
        x = (x * np.exp(w * n)).astype(np.complex64)
        buf = np.concatenate([history, x])
        y = np.fft.ifft(np.fft.fft(buf, nfft) * H)[m - 1: m - 1 + len(x)]
        out.append(y.astype(np.complex64))
        history = buf[-(m - 1):]
    y = np.concatenate(out) if out else np.zeros(0, np.complex64)
    y = np.concatenate([y[delay:], np.zeros(delay, np.complex64)])
    return y[::d], fs / d


def moving_average(x: np.ndarray, n: int) -> np.ndarray:
    if n <= 1:
        return x
    return np.convolve(x, np.ones(n, dtype=np.float32) / n, mode="same")


# ---------------------------------------------------------- burst detection

@dataclass
class Burst:
    start: int
    stop: int
    snr_db: float

    def slice(self, x: np.ndarray, pad: int = 0) -> np.ndarray:
        return x[max(0, self.start - pad): self.stop + pad]


def noise_floor(mag: np.ndarray) -> float:
    """Median of the (smoothed) magnitude.

    Bursts from a room sensor occupy well under half of any sensible capture,
    so the median sits on the noise.  (A low percentile would sit *below*
    typical Rayleigh-distributed noise and make noise look like signal.)
    """
    return float(np.median(mag)) + 1e-9


def find_bursts(iq: np.ndarray, fs: float, threshold_db: float = 8.0,
                merge_gap_s: float = 0.010, min_len_s: float = 0.001,
                floor: float | None = None) -> list[Burst]:
    """Find regions where power rises ``threshold_db`` above the floor.

    Gaps shorter than ``merge_gap_s`` are bridged so an OOK packet (which is
    full of short silences) comes out as one burst.
    """
    mag = moving_average(np.abs(iq), max(4, int(fs * 20e-6)))
    if floor is None:
        floor = noise_floor(mag)
    thresh = floor * 10 ** (threshold_db / 20)
    above = mag > thresh
    if not above.any():
        return []
    edges = np.flatnonzero(np.diff(above.astype(np.int8)))
    starts = list(edges[~above[edges]] + 1)
    stops = list(edges[above[edges]] + 1)
    if above[0]:
        starts.insert(0, 0)
    if above[-1]:
        stops.append(len(above))
    merge_gap = int(merge_gap_s * fs)
    regions: list[list[int]] = []
    for s, e in zip(starts, stops):
        if regions and s - regions[-1][1] <= merge_gap:
            regions[-1][1] = e
        else:
            regions.append([s, e])
    bursts = []
    for s, e in regions:
        if e - s < min_len_s * fs:
            continue
        seg = mag[s:e]
        on = np.percentile(seg, 90)
        bursts.append(Burst(int(s), int(e), float(20 * np.log10(on / floor))))
    return bursts


# --------------------------------------------------- modulation & demod

@dataclass
class Demod:
    modulation: str  # "ook" or "fsk"
    runs_us: list[tuple[int, float]]  # (level, duration in microseconds)
    carrier_offset_hz: float
    deviation_hz: float = 0.0
    snr_db: float = 0.0
    notes: list[str] = field(default_factory=list)


def estimate_carrier(iq: np.ndarray, fs: float) -> float:
    n = 1 << int(np.ceil(np.log2(max(len(iq), 1024))))
    spec = np.abs(np.fft.fftshift(np.fft.fft(iq * np.hanning(len(iq)), n)))
    freqs = np.fft.fftshift(np.fft.fftfreq(n, 1 / fs))
    return float(freqs[np.argmax(spec)])


def inst_freq(iq: np.ndarray, fs: float) -> np.ndarray:
    ph = np.angle(iq[1:] * np.conj(iq[:-1]))
    return np.concatenate([[0.0], ph]) * fs / (2 * np.pi)


def _runs(bits: np.ndarray, fs: float) -> list[tuple[int, float]]:
    if len(bits) == 0:
        return []
    change = np.flatnonzero(np.diff(bits.astype(np.int8))) + 1
    bounds = np.concatenate([[0], change, [len(bits)]])
    return [(int(bits[a]), float((b - a) / fs * 1e6)) for a, b in zip(bounds[:-1], bounds[1:])]


def _deglitch(bits: np.ndarray, min_samples: int) -> np.ndarray:
    """Remove runs shorter than min_samples (noise spikes at transitions)."""
    if min_samples <= 1 or len(bits) == 0:
        return bits
    bits = bits.copy()
    for _ in range(3):
        change = np.flatnonzero(np.diff(bits.astype(np.int8))) + 1
        bounds = np.concatenate([[0], change, [len(bits)]])
        lengths = np.diff(bounds)
        short = np.flatnonzero(lengths < min_samples)
        if len(short) == 0:
            break
        for i in short:
            a, b = bounds[i], bounds[i + 1]
            bits[a:b] = bits[a - 1] if a > 0 else bits[b] if b < len(bits) else bits[a]
    return bits


def demodulate(burst_iq: np.ndarray, fs: float, floor: float,
               force: str | None = None) -> Demod:
    """Classify a burst as OOK or FSK and slice it into run lengths."""
    mag = moving_average(np.abs(burst_iq), max(1, int(fs * 4e-6)))
    on_level = float(np.percentile(mag, 95))
    snr = 20 * np.log10(on_level / floor)
    # OOK threshold: geometric midpoint between noise and the on level.
    ook_thresh = np.sqrt(on_level * floor) if snr > 6 else on_level / 2
    ook_bits = mag > ook_thresh
    off_fraction = 1.0 - ook_bits.mean()

    carrier = estimate_carrier(burst_iq[ook_bits] if ook_bits.sum() > 64 else burst_iq, fs)
    min_glitch = max(1, int(fs * 8e-6))

    ook_clean = _deglitch(ook_bits, min_glitch)
    ook_runs = _runs(ook_clean, fs)
    # OOK keys the carrier for every bit; FSK only keys at packet boundaries.
    on_runs = sum(1 for lv, _ in ook_runs if lv == 1)
    modulation = force
    if modulation is None:
        modulation = "ook" if (on_runs > 6 and off_fraction > 0.1) else "fsk"

    if modulation == "ook":
        return Demod("ook", ook_runs, carrier, snr_db=snr)

    # FSK: frequency discriminator over the active part of the burst only.
    active = np.flatnonzero(ook_bits)
    seg = burst_iq[active[0]: active[-1] + 1] if len(active) else burst_iq
    f = inst_freq(seg, fs)
    f = moving_average(f, max(1, int(fs * 6e-6)))
    lo, hi = np.percentile(f, [10, 90])
    center = (lo + hi) / 2
    bits = _deglitch(f > center, min_glitch)
    notes = []
    if hi - lo < 2e3:
        notes.append("frequency spread is tiny; this may not really be FSK")
    return Demod("fsk", _runs(bits, fs), float(center), deviation_hz=float((hi - lo) / 2),
                 snr_db=snr, notes=notes)
