"""Terminal colors for the v2 demo's tables (2026-12-31). Display only, and never the only signal: every colored
word also says what it means.

Color is on only when printing to a terminal. ``NO_COLOR`` (any value) turns it off, and ``DEMO_COLOR=1`` or
``DEMO_COLOR=0`` forces it either way. ``demo_v2.sh`` decides once, from its own output, and passes the answer on as
``DEMO_COLOR``. Colors go on after a line is laid out, so widths and wrapping never count the codes.
"""

from __future__ import annotations

import os
import re
import sys

# 256-color codes chosen for a dark terminal: each is at least 7:1 against black (tests/test_v2_demo.py). On white
# they are paler, about 2.3:1 to 3:1; DEMO_COLOR=0 is there for that. demo_v2.sh uses the same ones.
CODES = {
    "head": "1",  # table headers: bold, in the terminal's own text color
    "label": "38;5;37",  # cyan: labels in the mock messages
    "alert": "38;5;34",  # green: an alert (and PASS)
    "held": "38;5;172",  # amber: held, or no alert
    "revops": "38;5;206",  # magenta: RevOps
}
RESET = "\033[0m"
ANSI = re.compile(r"\033\[[0-9;]*m")


def enabled() -> bool:
    forced = os.environ.get("DEMO_COLOR", "")
    if forced in ("0", "1"):
        return forced == "1"
    return not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb" and sys.stdout.isatty()


def paint(text: str, style: str | None) -> str:
    """``text`` in ``style`` when color is on; spaces around it stay outside the codes."""
    core = text.strip()
    if not style or not core or not enabled():
        return text
    start = text.index(core)
    return f"{text[:start]}\033[{CODES[style]}m{core}{RESET}{text[start + len(core) :]}"
