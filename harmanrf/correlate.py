"""Find the temperature field and checksum from labelled packets.

Input: several (temperature, bits) pairs, ideally 4+ distinct temperatures
(warm the sensor in your hand / cool it near a window and capture each time).

* Temperature field: every (start, length, bit order, binary/BCD) window is
  fitted to ``raw = a * temp + b``; windows that fit within tolerance are
  reported, best first.
* Checksum: for each candidate checksum position we try sums, XORs (bytes and
  nibbles) and every 8-bit CRC polynomial over the data immediately before
  it.  For a fixed-length packet a CRC's init value and final XOR collapse
  into one constant, and a sum's "+k" is likewise one constant, so we solve
  for that constant instead of searching it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .checksums import ChecksumSpec, bits_to_words


@dataclass
class FieldHit:
    start: int
    length: int
    lsb_first: bool
    bcd: bool
    scale: float
    offset: float
    max_err: float  # worst residual, in temperature units

    def describe(self) -> str:
        order = "LSB-first" if self.lsb_first else "MSB-first"
        kind = "BCD" if self.bcd else "binary"
        return (f"bits {self.start}..{self.start + self.length - 1} ({self.length} bits, {order}, "
                f"{kind}): raw = {self.scale:g} * T + {self.offset:g}  (max err {self.max_err:.2f})")


def _value(bits: str, lsb_first: bool, bcd: bool) -> int | None:
    if lsb_first:
        bits = bits[::-1]
    if not bcd:
        return int(bits, 2)
    digits = [int(bits[i:i + 4], 2) for i in range(0, len(bits), 4)]
    if any(d > 9 for d in digits):
        return None
    return int("".join(map(str, digits)))


NICE_SCALES = [1, 2, 10, 5, 0.5, 20, 100, 1.8, 1 / 1.8, 18]


def find_temperature_fields(samples: list[tuple[float, str]], tolerance: float = 0.6,
                            min_len: int = 4, max_len: int = 16,
                            exclude: set[int] | None = None) -> list[FieldHit]:
    """``exclude``: bit indices known not to be temperature (e.g. the checksum)."""
    exclude = exclude or set()
    temps = np.array([t for t, _ in samples], dtype=float)
    if len(set(temps)) < 2:
        raise ValueError("need packets for at least two different temperatures")
    n = min(len(b) for _, b in samples)
    hits: list[FieldHit] = []
    for length in range(min_len, max_len + 1):
        for start in range(0, n - length + 1):
            if exclude.intersection(range(start, start + length)):
                continue
            for lsb_first in (False, True):
                for bcd in ((False, True) if length % 4 == 0 else (False,)):
                    vals = [_value(b[start:start + length], lsb_first, bcd) for _, b in samples]
                    if any(v is None for v in vals):
                        continue
                    v = np.array(vals, dtype=float)
                    if len(set(v)) < 2:
                        continue
                    a, b0 = np.polyfit(temps, v, 1)
                    if abs(a) < 0.3 or abs(a) > 200:
                        continue
                    # snap to a "nice" scale if one fits as well
                    fits = [(float(a), float(b0))]
                    nice = min((sg * s for s in NICE_SCALES for sg in (1, -1)),
                               key=lambda c: abs(c - a))
                    if abs(nice - a) / abs(a) < 0.05:
                        r = v - nice * temps
                        fits.insert(0, (nice, float((r.max() + r.min()) / 2)))
                    for a, b0 in fits:  # snapped "nice" scale first, if it fits
                        err = float(np.max(np.abs(v - (a * temps + b0))) / abs(a))
                        if err <= tolerance:
                            break
                    if err <= tolerance:
                        hits.append(FieldHit(start, length, lsb_first, bcd, float(a),
                                             round(b0, 3), err))
    # A window that fits *and* contains more of the varying bits is better: a
    # window that drops the LSB still fits (at half resolution) but explains
    # less.  Then: nice scale, small error, tight window, MSB-first, binary.
    vary = set(varying_bits([b for _, b in samples]))

    def rank(h: FieldHit):
        covered = sum(1 for i in range(h.start, h.start + h.length) if i in vary)
        nice = 0 if any(abs(abs(h.scale) - s) < 1e-9 for s in NICE_SCALES) else 1
        return (-covered, nice, round(h.max_err, 1), h.length % 4 != 0, h.length, h.lsb_first,
                h.bcd, h.start)
    hits.sort(key=rank)
    return _dedupe(hits)


def _dedupe(hits: list[FieldHit]) -> list[FieldHit]:
    """Drop windows that are just a wider copy of a better hit (padded with constant bits)."""
    out: list[FieldHit] = []
    for h in hits:
        if any(o.lsb_first == h.lsb_first and o.bcd == h.bcd and abs(o.scale) == abs(h.scale)
               and o.start >= h.start and o.start + o.length <= h.start + h.length
               for o in out):
            continue
        out.append(h)
    return out


# ------------------------------------------------------------- checksums

def _crc_table(poly: int) -> list[int]:
    table = []
    for byte in range(256):
        reg = byte
        for _ in range(8):
            reg = ((reg << 1) ^ poly) & 0xFF if reg & 0x80 else (reg << 1) & 0xFF
        table.append(reg)
    return table


_REFLECT8 = [int(f"{i:08b}"[::-1], 2) for i in range(256)]
_TABLES = {p: _crc_table(p) for p in range(1, 256)}


def _crc8_fast(words: list[int], poly: int, reflected: bool) -> int:
    t = _TABLES[poly]
    reg = 0
    for w in words:
        reg = t[reg ^ (_REFLECT8[w] if reflected else w)]
    return _REFLECT8[reg] if reflected else reg


def find_checksums(packets: list[str], width: int = 8, max_results: int = 20
                   ) -> list[ChecksumSpec]:
    """Search for checksum algorithms consistent with every packet.

    ``packets`` should contain at least three *different* bit strings of the
    same length, otherwise almost anything "fits".
    """
    distinct = sorted(set(packets))
    if len(distinct) < 2:
        raise ValueError("need at least two different packets to search for a checksum")
    n = min(len(p) for p in distinct)
    distinct = [p[:n] for p in distinct]
    mask = (1 << width) - 1
    found: list[ChecksumSpec] = []

    def consistent(fn) -> int | None:
        k = None
        for p in distinct:
            c = fn(p)
            if c is None:
                return None
            if k is None:
                k = c
            elif c != k:
                return None
        return k

    for pos in range(n - width, 7, -1):  # last bits first: most likely spot
        chk = [int(p[pos:pos + width], 2) for p in distinct]
        if len(set(chk)) < 2:
            continue  # constant field can't be a checksum over varying data
        for start in range(pos - 8, -1, -1):
            data_bits = pos - start
            if data_bits % 4:
                continue

            def words(p, w):
                return bits_to_words(p[start:pos], w)

            cands = []
            if data_bits % 8 == 0:
                cands += [
                    ("sum", lambda p: (int(p[pos:pos + width], 2) - sum(words(p, 8))) & mask),
                    ("xor", lambda p: (int(p[pos:pos + width], 2) ^ _xor(words(p, 8))) & mask),
                ]
            cands += [
                ("sum_nibbles", lambda p: (int(p[pos:pos + width], 2) - sum(words(p, 4))) & mask),
                ("xor_nibbles", lambda p: (int(p[pos:pos + width], 2) ^ _xor(words(p, 4))) & mask),
            ]
            for kind, fn in cands:
                k = consistent(fn)
                if k is not None:
                    found.append(ChecksumSpec(kind, start, pos, pos, width, add=k))
            if width == 8 and data_bits % 8 == 0:
                for poly in range(1, 256):
                    for refl in (False, True):
                        k = consistent(lambda p: int(p[pos:pos + 8], 2) ^ _crc8_fast(
                            words(p, 8), poly, refl))
                        if k is not None:
                            found.append(ChecksumSpec("crc8", start, pos, pos, 8, add=k,
                                                      poly=poly, init=0, reflected=refl))
            if len(found) >= max_results * 5:
                break
    # Prefer: checksum at the very end, data covering the most bits, simple kinds.
    order = {"sum": 0, "xor": 1, "crc8": 2, "sum_nibbles": 3, "xor_nibbles": 4}
    found.sort(key=lambda c: (n - c.position - c.width, -(c.data_end - c.data_start),
                              order[c.kind], c.add != 0))
    return found[:max_results]


def _xor(words: list[int]) -> int:
    v = 0
    for w in words:
        v ^= w
    return v


def varying_bits(packets: list[str]) -> list[int]:
    n = min(len(p) for p in packets)
    return [i for i in range(n) if len({p[i] for p in packets}) > 1]
