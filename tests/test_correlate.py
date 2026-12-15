import pytest

from harmanrf.checksums import ChecksumSpec
from harmanrf.correlate import find_checksums, find_temperature_fields, varying_bits
from harmanrf.protocol import Field, Protocol

TEMPLATE = "1011001011110000" + "0101" + "00000000" + "1100" + "00000000"


def proto(checksum, temp_field):
    return Protocol(433.92e6, "ook", "pwm", {"short": 300, "long": 900, "period": 1200},
                    TEMPLATE, fields=[temp_field], checksum=checksum)


CHECKSUMS = [
    ChecksumSpec("sum", 0, 32, 32, 8, add=0x5A),
    ChecksumSpec("xor", 0, 32, 32, 8),
    ChecksumSpec("crc8", 0, 32, 32, 8, poly=0x31, init=0xFF, reflected=False),
    ChecksumSpec("crc8", 8, 32, 32, 8, poly=0x07, init=0x00, reflected=True),
]


@pytest.mark.parametrize("chk", CHECKSUMS, ids=lambda c: f"{c.kind}-{c.poly:02x}")
def test_finds_checksum(chk):
    p = proto(chk, Field("temperature", 20, 8, scale=2, offset=-40))
    pkts = [p.packet_bits(temperature=t) for t in (61, 64.5, 68, 70, 73.5, 77)]
    found = find_checksums(pkts)
    assert found, "no checksum found"
    # Whatever we found must regenerate every packet exactly.
    best = found[0]
    assert all(best.verify(b) for b in pkts)
    # ...and must produce correct checksums for temperatures it never saw.
    for t in (55, 80):
        assert best.verify(p.packet_bits(temperature=t))


def test_finds_temperature_field():
    p = proto(ChecksumSpec("sum", 0, 32, 32, 8), Field("temperature", 20, 8, scale=2, offset=-40))
    samples = [(t, p.packet_bits(temperature=t)) for t in (61, 64.5, 68, 70, 73.5, 77)]
    chk = find_checksums([b for _, b in samples])[0]
    hits = find_temperature_fields(samples, exclude=set(range(chk.position, chk.position + chk.width)))
    best = hits[0]
    assert (best.start, best.length, best.scale, best.offset) == (20, 8, 2, -40), best
    assert 22 in varying_bits([b for _, b in samples])


def test_temperature_with_reading_noise():
    """Labels from a separate thermometer won't match the sensor exactly."""
    p = proto(ChecksumSpec("none"), Field("temperature", 20, 8))
    true = [62, 65, 68, 71, 74]
    labels = [62.3, 64.6, 68.4, 70.7, 74.2]
    samples = [(lab, p.packet_bits(temperature=t)) for lab, t in zip(labels, true)]
    best = find_temperature_fields(samples)[0]
    assert (best.start, best.length, best.scale) == (20, 8, 1)
