"""IEEE 802.15.4 (2.4 GHz O-QPSK) modulator, demodulator and MAC frame parser.

PHY: 250 kbit/s, each 4-bit symbol spread to 32 chips at 2 Mchip/s, O-QPSK
with half-sine pulses (equivalent to MSK).  Frame on air:

    preamble (4 x 0x00) | SFD 0xA7 | PHR (length, 7 bits) | PSDU (MPDU, incl. 2-byte FCS)

Bytes go out least-significant nibble first.  The FCS is CRC-16/KERMIT
(ITU-T poly 0x1021, reflected, init 0) over the MPDU without the FCS,
transmitted low byte first.

Demodulation strategy (no carrier recovery needed): an FM discriminator
turns O-QPSK/MSK into a +/- frequency sequence, one value per chip.  Each
symbol's expected frequency signature is derived by *synthesising* it with
the modulator below, so the demodulator can't disagree with the modulator
about chip mapping conventions.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

CHIP_RATE = 2e6
SYMBOL_US = 16.0

_SYM0 = "11011001110000110101001000101110"


def _chip_table() -> np.ndarray:
    base = [int(c) for c in _SYM0]
    table = []
    for k in range(8):
        table.append(base[-4 * k:] + base[:-4 * k] if k else base)
    for k in range(8):
        s = list(table[k])
        table.append([c ^ (i & 1) for i, c in enumerate(s)])  # invert odd-indexed chips
    return np.array(table, dtype=np.int8)


CHIPS = _chip_table()


def channel_freq(channel: int) -> float:
    if not 11 <= channel <= 26:
        raise ValueError("2.4 GHz 802.15.4 channels are 11..26")
    return 2405e6 + 5e6 * (channel - 11)


# ------------------------------------------------------------------ CRC

def fcs(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


# -------------------------------------------------------------- modulator

def bytes_to_symbols(data: bytes) -> list[int]:
    out = []
    for b in data:
        out += [b & 0xF, b >> 4]
    return out


def ppdu(mpdu_without_fcs: bytes) -> bytes:
    """Wrap a MAC frame (no FCS) into the full on-air byte sequence."""
    f = fcs(mpdu_without_fcs)
    psdu = mpdu_without_fcs + bytes([f & 0xFF, f >> 8])
    if len(psdu) > 127:
        raise ValueError("PSDU longer than 127 bytes")
    return b"\x00\x00\x00\x00\xA7" + bytes([len(psdu)]) + psdu


def modulate_symbols(symbols: list[int], fs: float = 8e6) -> np.ndarray:
    sps = int(round(fs / CHIP_RATE))  # samples per chip
    if sps < 2 or abs(fs / CHIP_RATE - sps) > 1e-9:
        raise ValueError("fs must be an integer multiple (>=2) of 2 MHz")
    chips = np.concatenate([CHIPS[s] for s in symbols]).astype(np.float32) * 2 - 1
    n = len(chips)
    pulse = np.sin(np.pi * np.arange(2 * sps) / (2 * sps)).astype(np.float32)
    total = (n + 2) * sps
    i = np.zeros(total, np.float32)
    q = np.zeros(total, np.float32)
    for k in range(n):
        start = k * sps
        (i if k % 2 == 0 else q)[start:start + 2 * sps] += chips[k] * pulse
    return (i + 1j * q).astype(np.complex64)


def modulate_frame(mpdu_without_fcs: bytes, fs: float = 8e6) -> np.ndarray:
    return modulate_symbols(bytes_to_symbols(ppdu(mpdu_without_fcs)), fs)


# ------------------------------------------------------------ demodulator

def _discriminator(iq: np.ndarray) -> np.ndarray:
    return np.concatenate([[0.0], np.angle(iq[1:] * np.conj(iq[:-1]))]).astype(np.float32)


def _templates(sps: int) -> np.ndarray:
    """Expected discriminator sign per chip for each symbol, from synthesis."""
    out = np.zeros((16, 32), np.float32)
    for s in range(16):
        for prev in range(16):  # average over the preceding symbol
            x = modulate_symbols([prev, s, 0], fs=sps * CHIP_RATE)
            d = _discriminator(x)
            idx = (32 + np.arange(32)) * sps + sps  # sample at end of each chip
            out[s] += np.sign(d[idx])
    return out / 16


_TEMPLATE_CACHE: dict[int, np.ndarray] = {}


def templates(sps: int) -> np.ndarray:
    if sps not in _TEMPLATE_CACHE:
        _TEMPLATE_CACHE[sps] = _templates(sps)
    return _TEMPLATE_CACHE[sps]


@dataclass
class Frame:
    start_s: float
    psdu: bytes
    fcs_ok: bool
    symbol_errors: float  # mean chip mismatch fraction of decoded symbols
    rssi_db: float = 0.0
    mac: dict = field(default_factory=dict)

    @property
    def mpdu(self) -> bytes:
        return self.psdu[:-2]


def demodulate(iq: np.ndarray, fs: float, max_frames: int = 1000) -> list[Frame]:
    """Find and decode every 802.15.4 frame in channel-centred baseband ``iq``."""
    sps = int(round(fs / CHIP_RATE))
    tpl = templates(sps)
    d = _discriminator(iq)
    d -= np.median(d)  # remove carrier offset (roughly balanced +/- for MSK)
    # Search pattern: last 2 preamble symbols (0,0) + SFD (7, A).
    pat = np.concatenate([tpl[0], tpl[0], tpl[7], tpl[10]])
    frames: list[Frame] = []
    pos = 0
    n = len(d)
    mag = np.abs(iq)
    plen = len(pat)
    while pos < n - plen * sps and len(frames) < max_frames:
        # Correlate the discriminator sign (one sample per chip, every sps
        # phase) with the preamble+SFD pattern; take the EARLIEST position that
        # clears the threshold, then the best phase/offset right around it.
        window = min(n - pos, 400_000)
        seg = np.sign(d[pos: pos + window])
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
        best = max((h for h in hits if h[0] - first <= 2 * sps), key=lambda h: h[1])
        best = (best[1], best[0])
        sfd_start = best[1]
        data_start = sfd_start + 4 * 32 * sps  # after (0,0,7,A)

        def symbol_at(j: int) -> tuple[int, float]:
            a = data_start + j * 32 * sps
            if a + 32 * sps > n:
                return -1, 1.0
            v = np.sign(d[a: a + 32 * sps: sps])
            scores = tpl @ v / 32
            s = int(np.argmax(scores))
            return s, (1 - scores[s]) / 2

        lo, e1 = symbol_at(0)
        hi, e2 = symbol_at(1)
        if lo < 0 or hi < 0:
            break
        length = ((hi << 4) | lo) & 0x7F
        if length < 5:
            pos = sfd_start + plen * sps
            continue
        syms, errs = [], [e1, e2]
        for j in range(2, 2 + 2 * length):
            s, e = symbol_at(j)
            if s < 0:
                break
            syms.append(s)
            errs.append(e)
        if len(syms) < 2 * length:
            break
        psdu = bytes((syms[2 * k + 1] << 4) | syms[2 * k] for k in range(length))
        ok = fcs(psdu[:-2]) == (psdu[-2] | psdu[-1] << 8)
        end = data_start + (2 + 2 * length) * 32 * sps
        rssi = 20 * np.log10(np.median(mag[sfd_start:end]) + 1e-9)
        fr = Frame(sfd_start / fs - 8 * SYMBOL_US * 1e-6, psdu, ok, float(np.mean(errs)), rssi)
        fr.mac = parse_mac(fr.mpdu)
        frames.append(fr)
        pos = end
    return frames


# ------------------------------------------------------------ MAC parsing

FRAME_TYPES = {0: "beacon", 1: "data", 2: "ack", 3: "command"}


def parse_mac(m: bytes) -> dict:
    if len(m) < 3:
        return {"error": "too short"}
    fcf = m[0] | m[1] << 8
    info = {
        "type": FRAME_TYPES.get(fcf & 7, f"reserved{fcf & 7}"),
        "security": bool(fcf >> 3 & 1),
        "pending": bool(fcf >> 4 & 1),
        "ack_req": bool(fcf >> 5 & 1),
        "pan_compress": bool(fcf >> 6 & 1),
        "dst_mode": fcf >> 10 & 3,
        "version": fcf >> 12 & 3,
        "src_mode": fcf >> 14 & 3,
        "seq": m[2],
    }
    p = 3

    def take(nbytes: int) -> bytes | None:
        nonlocal p
        if p + nbytes > len(m):
            return None
        v = m[p:p + nbytes]
        p += nbytes
        return v

    def addr(mode: int) -> str | None:
        if mode == 2:
            v = take(2)
            return None if v is None else f"0x{v[1]:02x}{v[0]:02x}"
        if mode == 3:
            v = take(8)
            return None if v is None else ":".join(f"{b:02x}" for b in v[::-1])
        return None

    dst_pan = None
    if info["dst_mode"]:
        v = take(2)
        dst_pan = None if v is None else f"0x{v[1]:02x}{v[0]:02x}"
        info["dst_pan"] = dst_pan
        info["dst"] = addr(info["dst_mode"])
    if info["src_mode"]:
        if not info["pan_compress"]:
            v = take(2)
            info["src_pan"] = None if v is None else f"0x{v[1]:02x}{v[0]:02x}"
        else:
            info["src_pan"] = dst_pan
        info["src"] = addr(info["src_mode"])
    info["payload"] = m[p:].hex()
    return info
