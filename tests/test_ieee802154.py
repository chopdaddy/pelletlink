import numpy as np

from harmanrf import ieee802154 as z


def mac_data(seq, payload, pan=0x1234, dst=0xFFFF, src=0x0001):
    fcf = 0x0001 | (1 << 5) | (1 << 6) | (2 << 10) | (2 << 14)  # data, ack req, pan comp, short/short
    return bytes([fcf & 0xFF, fcf >> 8, seq, pan & 0xFF, pan >> 8, dst & 0xFF, dst >> 8,
                  src & 0xFF, src >> 8]) + payload


def test_fcs_known_vector():
    # 802.15.4 ACK frame 02 00 <seq> ; FCS for seq 0x37 is well known in examples
    assert z.fcs(b"123456789") == 0x2189  # CRC-16/KERMIT check value


def test_chip_table_properties():
    assert z.CHIPS.shape == (16, 32)
    # all 16 sequences distinct, nearly orthogonal (in +/-1 form)
    s = z.CHIPS.astype(int) * 2 - 1
    cross = s @ s.T
    assert (np.diag(cross) == 32).all()
    assert np.abs(cross - np.diag(np.diag(cross))).max() <= 16


def test_roundtrip_with_noise_and_offset():
    rng = np.random.default_rng(3)
    fs = 8e6
    frames = [mac_data(7, b"\x48\x01\x02"), mac_data(8, bytes(range(20)))]
    parts = [np.zeros(4000, np.complex64)]
    for f in frames:
        parts += [z.modulate_frame(f, fs), np.zeros(3000, np.complex64)]
    x = np.concatenate(parts)
    t = np.arange(len(x))
    x = x * np.exp(2j * np.pi * 40e3 / fs * t)  # 40 kHz carrier offset
    x = x + 0.15 * (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x)))
    got = z.demodulate(x.astype(np.complex64), fs)
    assert [g.mpdu for g in got] == frames, [(g.psdu.hex(), g.fcs_ok) for g in got]
    assert all(g.fcs_ok for g in got)
    assert got[0].mac["type"] == "data" and got[0].mac["src"] == "0x0001"
    assert got[0].mac["dst_pan"] == "0x1234" and got[0].mac["payload"] == "480102"
