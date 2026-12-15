import json

import pytest

from harmanrf import acceptance, cli, harman
from harmanrf import ieee802154 as z

# Example frames from the README (placeholder PAN 0x3456).
REPORT = bytes.fromhex("6188a15634000081000402563400005634810" "07b039d0956342f71f1148c9a7c239d")
STOVE = bytes.fromhex("41887b5634ffff00000402" "5634ffff56340000e00870b8166c9a4c")


def test_decode_sensor_report():
    d = harman.decode_payload(bytes.fromhex(z.parse_mac(REPORT)["payload"]))
    assert d["kind"] == "sensor_report" and d["sum_ok"]
    assert d["temp_c"] == 24.61 and d["clock"] == "20:49:35"
    assert (d["date"]["day"], d["date"]["month"], d["date"]["year"]) == (14, 12, 2026)


def test_decode_stove_broadcast():
    d = harman.decode_payload(bytes.fromhex(z.parse_mac(STOVE)["payload"]))
    assert d["kind"] == "stove_broadcast" and d["sum_ok"] and d["clock"] == "22:56:26"


def test_cli_decode_strips_valid_fcs(capsys):
    f = z.fcs(REPORT)
    assert cli.main(["decode", (REPORT + bytes([f & 0xFF, f >> 8])).hex()]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["fcs_ok"] and out["harman"]["temp_f"] == 76.3


def test_acceptance_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert not acceptance.is_accepted()
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert not acceptance.prompt("test")               # wrong phrase: refused, nothing stored
    assert not acceptance.ack_path().exists()
    monkeypatch.setattr("builtins.input", lambda _: acceptance.PHRASE)
    assert acceptance.prompt("test") and acceptance.is_accepted()
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert acceptance.prompt("again")                  # already on file
    assert not acceptance.prompt("again", force=True)  # forced re-confirmation


def test_acceptance_refuses_without_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(SystemExit):
        acceptance.require("test")
