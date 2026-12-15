"""The standalone capture tool must decode the same frames as the library."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from harmanrf import ieee802154 as z

spec = importlib.util.spec_from_file_location(
    "harman_capture", Path(__file__).parent.parent / "tools" / "harman_capture.py")
hc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hc)

SENSOR_MPDU = bytes.fromhex("618842563400008100040256340000563481005903ae08563432719a137c9a7c2348")


def to_raw(x):
    x = x / np.max(np.abs(x)) * 0.5
    out = np.empty(2 * len(x), np.int8)
    out[0::2] = np.round(x.real * 127)
    out[1::2] = np.round(x.imag * 127)
    return out.tobytes()


@pytest.mark.parametrize("fs,center,chans", [(20e6, 2472e6, [23, 24, 25, 26]), (10e6, 2472.5e6, [25]),
                                             (10e6, 2477.5e6, [25, 26])])
def test_decoder_finds_sensor_frame(fs, center, chans):
    rng = np.random.default_rng(0)
    bb = z.modulate_frame(SENSOR_MPDU, fs=fs)
    sig = np.concatenate([np.zeros(int(0.05 * fs), np.complex64), bb, np.zeros(int(0.2 * fs), np.complex64)])
    t = np.arange(len(sig))
    sig = sig * np.exp(2j * np.pi * (z.channel_freq(25) - center + 30e3) / fs * t)
    sig = sig + 0.05 * (rng.standard_normal(len(sig)) + 1j * rng.standard_normal(len(sig)))
    raw = to_raw(sig)
    dec = hc.Decoder(center, fs, chans, 10)
    block = int(0.25 * fs) * 2
    found = []
    for i in range(0, len(raw) - block + 1, block):
        frames, _ = dec.feed(raw[i:i + block], i / 2 / fs)
        found += frames
    assert [f["psdu"][:-2] for f in found] == [SENSOR_MPDU]
    f = found[0]
    assert f["channel"] == 25 and f["fcs_ok"]
    mac = hc.parse_mac(f["psdu"][:-2])
    assert mac["dst_pan"] == "0x3456" and mac["src"] == "0x0081"
    rd = hc.sensor_reading(mac["payload"])
    assert (rd["temp_c"], rd["temp_f"], rd["app_sum_ok"], rd["kind"]) == (22.22, 72.0, True, "report")


def test_no_transmit_code():
    src = (Path(__file__).parent.parent / "tools" / "harman_capture.py").read_text()
    assert '"-t"' not in src and "'-t'" not in src


def test_hunt_plans_cover_all_channels():
    for mode in ("fast", "slow"):
        chans = sorted(c for _, _, cs in hc.hunt_plan(mode) for c in cs)
        assert chans == list(range(11, 27))
        for center, fs, cs in hc.hunt_plan(mode):
            assert all(abs(hc.channel_freq(c) - center) <= fs / 2 - 1.4e6 for c in cs)


def test_lower_gain_steps_vga_then_lna():
    seq, g = [], (32, 24)
    while g:
        seq.append(g)
        g = hc.lower_gain(g)
    assert seq == [(32, 24), (32, 18), (32, 12), (32, 8), (24, 8), (16, 8), (8, 8), (0, 8)]


def test_decoder_reports_clipping():
    dec = hc.Decoder(2412e6, 20e6, [11], 10)
    clean = np.full(200_000, 20, np.int8).tobytes()
    dec.feed(clean, 0.0)
    assert dec.last_clip == 0.0
    clipped = np.where(np.arange(200_000) % 2, 127, -128).astype(np.int8).tobytes()
    dec.feed(clipped, 0.01)
    assert dec.last_clip > 0.9


def test_clock_and_stove_broadcast():
    rep = hc.sensor_reading("040256340000563481008503dc0956342f71b4146c9a7c237f")
    assert rep["clock"] == "20:52:26" and rep["app_sum_ok"]
    st = hc.sensor_reading("04025634ffff56340000980870f4146c9a86")
    assert st == {"kind": "stove", "clock": "20:52:27", "app_sum_ok": True}
