"""Refuse to run under ``python -O`` / ``PYTHONOPTIMIZE`` (audit Z12-035).

The code keeps ``assert`` for internal invariants: type narrowing and states that
cannot happen. ``-O`` strips every assert, so the program would go on without those
checks. Each long-running entrypoint (main.py, init_db.py, ``python -m
subscription_server``, ``python -m hy2_auth``) calls :func:`refuse_optimized` before
anything else. An assert never guards untrusted input: that is an explicit raise.

The root helpers run as ``#!/usr/bin/python3 -I``: ``-I`` ignores every ``PYTHON*``
variable, PYTHONOPTIMIZE included, so only an explicit ``-O`` (root's own command
line) could strip their asserts. deploy.sh refuses a PYTHONOPTIMIZE in .env in Phase 1,
before it changes anything.
"""

from __future__ import annotations

import sys
from typing import TextIO

# EX_CONFIG (sysexits.h): a configuration error, not a crash.
EXIT_OPTIMIZED = 78


def optimized() -> bool:
    """True when asserts are stripped (``-O``, ``-OO`` or a PYTHONOPTIMIZE level)."""
    return sys.flags.optimize > 0


def refuse_optimized(program: str, *, stream: TextIO | None = None) -> None:
    """Exit with :data:`EXIT_OPTIMIZED` and a clear reason when asserts are stripped."""
    if not optimized():
        return
    out = sys.stderr if stream is None else stream
    out.write(
        f"{program}: refusing to start under python -O / PYTHONOPTIMIZE "
        f"(sys.flags.optimize={sys.flags.optimize}): asserts check this program's invariants "
        "and -O strips them. Drop -O and remove PYTHONOPTIMIZE from the environment "
        "(/opt/vpn-service/.env).\n"
    )
    out.flush()
    raise SystemExit(EXIT_OPTIMIZED)
