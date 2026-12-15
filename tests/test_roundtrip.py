"""End-to-end: synthesize a sensor transmission, add noise, decode it back."""

import numpy as np
import pytest

from harmanrf.analyze import analyze_iq
from harmanrf.checksums import ChecksumSpec
from harmanrf.iq import CaptureMeta, to_cs8
from harmanrf.protocol import Field, Protocol

FS = 2e6
OFFSET = 250e3
TEMPLATE = "1011001011110000" + "01000110" + "00000000"  # id, temp=70, checksum


def make_protocol(modulation, encoding, timing, **kw):
    return Protocol(
        frequency_hz=433.92e6, modulation=modulation, encoding=encoding, timing_us=timing,
        template=TEMPLATE, fields=[Field("temperature", 16, 8, unit="F")],
        checksum=ChecksumSpec("sum", 0, 24, 24, 8), repeats=3, repeat_gap_us=8000, **kw)


def capture(proto, snr_db=20.0, carrier_err=12e3, seed=1, **values):
    rng = np.random.default_rng(seed)
    iq = proto.build_iq(FS, OFFSET + carrier_err, lead_us=20000, **values)
    noise_amp = 10 ** (-snr_db / 20)
    iq = iq + noise_amp * (rng.standard_normal(len(iq)) + 1j * rng.standard_normal(len(iq))) / np.sqrt(2)
    raw = np.frombuffer(to_cs8(iq, peak=0.5), dtype=np.int8)
    meta = CaptureMeta(sample_rate=FS, center_freq=433.92e6 - OFFSET, target_freq=433.92e6)
    return analyze_iq(raw, meta)


CASES = [
    ("ook", "pwm", {"short": 300, "long": 900, "period": 1200}, {}),
    ("ook", "ppm", {"pulse": 400, "short_gap": 800, "long_gap": 1800}, {}),
    ("fsk", "manchester", {"unit": 100}, {"deviation_hz": 30e3, "preamble": "1010101010101010"}),
    ("fsk", "nrz", {"unit": 50}, {"deviation_hz": 25e3, "preamble": "10101010101010101010"}),
    ("ook", "manchester", {"unit": 250}, {"preamble": "1010101010"}),
]


@pytest.mark.parametrize("mod,enc,timing,kw", CASES, ids=[f"{c[0]}-{c[1]}" for c in CASES])
def test_roundtrip(mod, enc, timing, kw):
    proto = make_protocol(mod, enc, timing, **kw)
    want = proto.packet_bits(temperature=68)
    res = capture(proto, temperature=68)
    assert len(res.observations) == 3, [o.to_dict() for o in res.observations]
    for o in res.observations:
        p = o.packet
        assert p.modulation == mod
        assert p.encoding == enc, p.to_dict()
        assert want in p.bits, (want, p.bits)
        assert abs(p.carrier_offset_hz - 12e3) < 6e3


def test_field_and_checksum():
    proto = make_protocol("ook", "pwm", {"short": 300, "long": 900, "period": 1200})
    bits = proto.packet_bits(temperature=72)
    assert proto.field("temperature").decode(bits) == 72
    assert proto.checksum.verify(bits)
    assert not proto.checksum.verify(bits[:-1] + ("0" if bits[-1] == "1" else "1"))
