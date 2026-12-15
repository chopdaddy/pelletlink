"""Risk and authorization acknowledgement required before using this project.

Standard library only, so the standalone tools in tools/ can load this file
directly. The acknowledgement is stored per user in
~/.config/harmanrf/risk-acknowledged (also read by the firmware builds).
Raising TERMS_VERSION makes everyone accept again.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

TERMS_VERSION = 1
PHRASE = "I ACCEPT"

TERMS = f"""\
==============================================================================
 pelletlink: RISK AND AUTHORIZATION ACKNOWLEDGEMENT (v{TERMS_VERSION})
==============================================================================
This is experimental, hobbyist, proof-of-concept software. It is NOT
production quality and has been tested on a single stove.

The bridge firmware impersonates a pellet stove's wireless room sensor and
changes how the stove decides to heat, in a way the manufacturer did not
intend. Errors can make the stove heat when it should not, heat for too long,
or stop heating when it is needed.

By continuing you confirm that:

  1. You have read the disclaimer at the top of README.md and the MIT License.
  2. You use this software entirely at your own risk. It comes with NO WARRANTY,
     and the authors accept NO LIABILITY for damage, injury, fire, carbon
     monoxide exposure, property loss or any other harm.
  3. You will only receive from, and only transmit to, equipment that you OWN
     or are explicitly AUTHORIZED by its owner to use this software with.
  4. You will keep the stove's built-in safety controls and working smoke and
     carbon monoxide detectors in place, and you will comply with the radio
     regulations where you live.
==============================================================================
"""


def ack_path() -> Path:
    """Where the acknowledgement is stored (the firmware CMake files use the same path)."""
    home = os.environ.get("HOME") or os.environ.get("USERPROFILE") or str(Path.home())
    return Path(home) / ".config" / "harmanrf" / "risk-acknowledged"


def is_accepted() -> bool:
    try:
        text = ack_path().read_text(encoding="utf-8")
    except OSError:
        return False
    return f"terms_version={TERMS_VERSION}\n" in text


def prompt(purpose: str, *, force: bool = False) -> bool:
    """Show the terms and ask for the typed phrase. Returns True if accepted.

    With force=False an acknowledgement already on file is enough. With
    force=True the user must type the phrase again (used before enabling
    a transmitter).
    """
    if not force and is_accepted():
        return True
    if not sys.stdin.isatty():
        hint = ("This step always asks again: run it from a terminal." if force else
                "Run it from a terminal, or first run:  python3 tools/accept_risks.py")
        print("This step needs an interactive acknowledgement of the project's risks.\n" + hint,
              file=sys.stderr)
        return False
    print(TERMS)
    print(f"About to: {purpose}")
    try:
        answer = input(f'Type "{PHRASE}" to confirm all of the above, anything else to quit: ')
    except EOFError:
        answer = ""
    if answer.strip() != PHRASE:
        print("Not accepted. Nothing was done.")
        return False
    _record(purpose)
    return True


def _record(purpose: str) -> None:
    p = ack_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with p.open("a", encoding="utf-8") as f:
        f.write(f"terms_version={TERMS_VERSION}\naccepted_utc={stamp}\npurpose={purpose}\n\n")


def require(purpose: str, *, force: bool = False) -> None:
    """Exit unless the user has accepted (or now accepts) the terms."""
    if not prompt(purpose, force=force):
        sys.exit(2)

