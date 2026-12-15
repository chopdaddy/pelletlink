#!/usr/bin/env python3
"""Read and accept the project's risk and authorization terms.

Required once (per user, and again when the terms change) before the firmware
builds or the receive tools will run. Stored in ~/.config/harmanrf/risk-acknowledged.

    python3 tools/accept_risks.py
"""
import importlib.util
import sys
from pathlib import Path

_p = Path(__file__).resolve().parent.parent / "harmanrf" / "acceptance.py"
_spec = importlib.util.spec_from_file_location("harmanrf_acceptance", _p)
acc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(acc)

if __name__ == "__main__":
    if acc.prompt("build, flash and use the pelletlink firmware and tools", force=True):
        print(f"Accepted. Recorded in {acc.ack_path()}")
    else:
        sys.exit(2)
