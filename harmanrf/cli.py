"""harmanrf command line. Every command here is receive-only or offline.

    harmanrf decode 6188a1...          decode an 802.15.4 frame (hex, FCS optional)
    harmanrf sniff --channel 25        live HackRF sniffer (receive only)
    harmanrf analyze capture.cs8       offline burst analysis of a recording
    harmanrf accept                    read and accept the risk/authorization terms
"""

from __future__ import annotations

import argparse
import json
import sys

from . import acceptance


def _decode(args) -> int:
    from . import harman, ieee802154 as z
    try:
        raw = bytes.fromhex(args.hex.replace(" ", "").replace(":", ""))
    except ValueError:
        print("not a hex string", file=sys.stderr)
        return 1
    fcs_ok = None
    if len(raw) >= 5 and z.fcs(raw[:-2]) == (raw[-2] | raw[-1] << 8):
        fcs_ok, raw = True, raw[:-2]     # input included a valid FCS
    mac = z.parse_mac(raw)
    out = {"mac": mac}
    if fcs_ok:
        out["fcs_ok"] = True
    app = harman.decode_payload(bytes.fromhex(mac.get("payload", "")))
    if app:
        out["harman"] = app
    print(json.dumps(out, indent=2))
    return 0


def _sniff(args) -> int:
    acceptance.require("receive the stove's 802.15.4 traffic with a HackRF (receive only)")
    from . import ieee802154 as z, sniff
    cfg = sniff.SniffConfig(lna_gain=args.lna, vga_gain=args.vga)
    if args.channel:
        cfg.center_hz, cfg.sample_rate = z.channel_freq(args.channel), 10e6
    elif args.center:
        cfg.center_hz = args.center * 1e6
    try:
        sniff.run(cfg, args.seconds)
    except KeyboardInterrupt:
        pass
    return 0


def _analyze(args) -> int:
    from .analyze import analyze_file
    print(json.dumps(analyze_file(args.file).to_dict(), indent=2))
    return 0


def _accept(args) -> int:
    ok = acceptance.prompt("build, flash and use the pelletlink firmware and tools", force=True)
    if ok:
        print(f"Accepted. Recorded in {acceptance.ack_path()}")
    return 0 if ok else 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="harmanrf", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("decode", help="decode an 802.15.4 frame given as hex")
    p.add_argument("hex", help="PSDU in hex, with or without the 2-byte FCS")
    p.set_defaults(func=_decode)

    p = sub.add_parser("sniff", help="live HackRF 802.15.4 sniffer (receive only)")
    p.add_argument("--channel", type=int, choices=range(11, 27), metavar="11-26",
                   help="one channel (default: the 4 channels around --center)")
    p.add_argument("--center", type=float, help="centre frequency in MHz (default 2472)")
    p.add_argument("--seconds", type=float, help="stop after N seconds (default: until Ctrl+C)")
    p.add_argument("--lna", type=int, default=32, help="HackRF LNA gain dB (default 32)")
    p.add_argument("--vga", type=int, default=24, help="HackRF VGA gain dB (default 24)")
    p.set_defaults(func=_sniff)

    p = sub.add_parser("analyze", help="offline burst analysis of a .cs8 recording")
    p.add_argument("file")
    p.set_defaults(func=_analyze)

    p = sub.add_parser("accept", help="read and accept the risk and authorization terms")
    p.set_defaults(func=_accept)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
