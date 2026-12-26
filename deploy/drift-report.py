#!/usr/bin/env python3
"""What differs between a file of the host and the repo's copy — for a person, without secrets.

deploy.sh (drift_sides) and the wizard's `drift` mode run it from the checkout they
compare with: ``python3 -I deploy/drift-report.py files <host file> <repo file>``. Output:

* line 1 — a JSON list, up to three lines the host has and the repo does not;
* line 2 — the same the other way round;
* the rest — the unified diff, host (``-``) to repo (``+``), capped.

Every line goes through ``utils/redact.py`` of the same checkout: what this prints
reaches the deploy log and Telegram. Stdlib only, reads two files, writes nothing.
"""

from __future__ import annotations

import difflib
import importlib.util
import json
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

MAX_READ_BYTES = 1024 * 1024
MAX_DIFF_LINES = 400
MAX_SIDE_LINES = 3
MAX_LINE_CHARS = 160
COMMENT_STARTS = ("#", ";", "//")


def load_redact(root: Path) -> Callable[[str], str]:
    """``redact_value`` of the checkout's utils/redact.py (python3 -I has no sys.path to it)."""
    spec = importlib.util.spec_from_file_location("vpnbot_redact", root / "utils" / "redact.py")
    if spec is None or spec.loader is None:
        raise ImportError("utils/redact.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    redact: Callable[[str], str] = module.redact_value
    return redact


def read_lines(path: Path) -> list[str]:
    """The file's lines; an absent file has none."""
    try:
        with path.open("rb") as handle:
            return handle.read(MAX_READ_BYTES).decode("utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []


def side(lines: Iterable[str]) -> list[str]:
    """Up to three of the changed lines: settings first, comments only when nothing else changed."""
    stripped = [line.strip() for line in lines if line.strip()]
    settings = [line for line in stripped if not line.startswith(COMMENT_STARTS)]
    return [line[:MAX_LINE_CHARS] for line in (settings or stripped)[:MAX_SIDE_LINES]]


def report(host: Path, repo: Path, redact: Callable[[str], str]) -> str:
    def clean(line: str) -> str:
        indent = line[: len(line) - len(line.lstrip())]
        return indent + redact(line)

    diff = list(difflib.unified_diff(read_lines(host), read_lines(repo), "host", "repo", lineterm="", n=2))
    changed = [line for line in diff[2:] if not line.startswith("@@")]  # [:2]: the ---/+++ header
    on_host = side(redact(line[1:]) for line in changed if line.startswith("-"))
    in_repo = side(redact(line[1:]) for line in changed if line.startswith("+"))
    shown = [line[:1] + clean(line[1:]) if line[:1] in "-+ " else line for line in diff[:MAX_DIFF_LINES]]
    if len(diff) > MAX_DIFF_LINES:
        shown.append(f"… {len(diff) - MAX_DIFF_LINES} more line(s)")
    return "\n".join([json.dumps(on_host, ensure_ascii=False), json.dumps(in_repo, ensure_ascii=False), *shown])


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] != "files":
        print("usage: drift-report.py files <host file> <repo file>", file=sys.stderr)
        return 2
    print(report(Path(argv[1]), Path(argv[2]), load_redact(Path(__file__).resolve().parents[1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
