"""Checksum algorithms common in cheap RF sensors.

All work on a bit string (MSB-first) so the data region does not have to be
byte aligned with the start of the packet.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


def bits_to_words(bits: str, width: int) -> list[int]:
    return [int(bits[i: i + width], 2) for i in range(0, len(bits) - width + 1, width)]


def reflect(value: int, width: int) -> int:
    return int(f"{value:0{width}b}"[::-1], 2)


def crc(words: list[int], width: int, poly: int, init: int, xorout: int, refin: bool,
        refout: bool) -> int:
    mask = (1 << width) - 1
    top = 1 << (width - 1)
    reg = init
    for w in words:
        if refin:
            w = reflect(w, 8)
        for b in range(7, -1, -1):
            bit = (w >> b) & 1
            fb = bool(reg & top) ^ bool(bit)
            reg = (reg << 1) & mask
            if fb:
                reg ^= poly
    if refout:
        reg = reflect(reg, width)
    return reg ^ xorout


@dataclass
class ChecksumSpec:
    kind: str  # none | sum | xor | crc8 | sum_nibbles | xor_nibbles
    data_start: int = 0  # bit index (inclusive)
    data_end: int = 0  # bit index (exclusive)
    position: int = 0  # bit index where the checksum lives
    width: int = 8
    add: int = 0  # constant added (sum) or xored (xor) at the end
    poly: int = 0
    init: int = 0
    reflected: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    def compute(self, bits: str) -> int:
        data = bits[self.data_start: self.data_end]
        mask = (1 << self.width) - 1
        if self.kind == "none":
            return 0
        if self.kind == "sum":
            return (sum(bits_to_words(data, 8)) + self.add) & mask
        if self.kind == "xor":
            v = 0
            for w in bits_to_words(data, 8):
                v ^= w
            return (v ^ self.add) & mask
        if self.kind == "sum_nibbles":
            return (sum(bits_to_words(data, 4)) + self.add) & mask
        if self.kind == "xor_nibbles":
            v = 0
            for w in bits_to_words(data, 4):
                v ^= w
            return (v ^ self.add) & mask
        if self.kind == "crc8":
            return crc(bits_to_words(data, 8), 8, self.poly, self.init, self.add,
                       self.reflected, self.reflected)
        raise ValueError(f"unknown checksum kind {self.kind!r}")

    def apply(self, bits: str) -> str:
        if self.kind == "none":
            return bits
        v = self.compute(bits)
        field = f"{v:0{self.width}b}"
        return bits[: self.position] + field + bits[self.position + self.width:]

    def verify(self, bits: str) -> bool:
        if self.kind == "none":
            return True
        got = bits[self.position: self.position + self.width]
        return len(got) == self.width and int(got, 2) == self.compute(bits)
