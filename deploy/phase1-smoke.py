#!/usr/bin/env python3
"""The short check deploy.sh's Phase 1 runs in place of the whole suite when CI is green for the
commit (``phase1_smoke``): does the new version load on THIS host?

* ``imports <checkout>`` (main) — with the interpreter of the test venv: compiles every runtime
  package of the bot and imports every module of them, ``main`` and ``init_db`` in one process.
  CI ran on another machine, with another OpenSSL, glibc and set of wheels.
* ``compile <checkout> <file>…`` (relay) — with the system's ``python3 -I``: the Python helpers of
  the relay role parse on the interpreter that runs them. A relay has no venv of the bot.

Run it with ``-I`` and an empty environment: it reads the checkout and nothing of the live host.
Nothing here starts, connects or writes outside the checkout. Exit 0 with the time and the peak
memory; else 1, and the LAST line says what failed (deploy.sh puts it into its message).
"""

from __future__ import annotations

import compileall
import importlib
import resource
import sys
import time
from collections.abc import Sequence
from pathlib import Path

# Every top-level package the bot, the two sidecars and init_db.py are made of
# (tests/test_phase1_smoke.py compares it with the tree).
RUNTIME_PACKAGES = (
    "adapters", "bot", "config", "db", "hy2_auth", "i18n", "models", "repositories", "services",
    "subscription_server", "utils", "warp",
)
RUNTIME_FILES = ("main.py", "init_db.py")
MAX_SHOWN = 5
MAX_CHARS = 200


def module_names(root: Path) -> list[str]:
    """The dotted name of every module of the runtime packages, then the two entry points."""
    names: list[str] = []
    for package in RUNTIME_PACKAGES:
        for path in sorted((root / package).rglob("*.py")):
            parts = path.relative_to(root).with_suffix("").parts
            names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return names + [Path(name).stem for name in RUNTIME_FILES]


def why(exc: BaseException) -> str:
    return " ".join(f"{type(exc).__name__}: {exc}".split())[:MAX_CHARS]


def compile_packages(root: Path) -> list[str]:
    """The packages (or files) that do not compile; compileall prints the error itself."""
    bad = [name for name in RUNTIME_PACKAGES if not compileall.compile_dir(root / name, quiet=1, maxlevels=20)]
    return bad + [name for name in RUNTIME_FILES if not compileall.compile_file(root / name, quiet=1)]


def import_all(names: Sequence[str]) -> list[str]:
    """«<module> (<error>)» for every module that does not import — a sys.exit() at import too."""
    failed: list[str] = []
    for name in names:
        try:
            importlib.import_module(name)
        except (Exception, SystemExit) as exc:
            failed.append(f"{name} ({why(exc)})")
    return failed


def compile_helpers(root: Path, files: Sequence[str]) -> list[str]:
    failed: list[str] = []
    for name in files:
        try:
            compile((root / name).read_bytes(), name, "exec", dont_inherit=True)
        except (OSError, SyntaxError, ValueError) as exc:
            failed.append(f"{name} ({why(exc)})")
    return failed


def report(total: int, what: str, failed: Sequence[str], started: float) -> int:
    if failed:
        rest = f" and {len(failed) - MAX_SHOWN} more" if len(failed) > MAX_SHOWN else ""
        print(f"{len(failed)} of {total} {what} fail: {'; '.join(failed[:MAX_SHOWN])}{rest}")
        return 1
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    print(f"{total} {what} load in {time.monotonic() - started:.1f} s, peak {peak} MB")
    return 0


def main(argv: list[str]) -> int:
    started = time.monotonic()
    if len(argv) == 2 and argv[0] == "imports":
        root = Path(argv[1]).resolve()
        absent = [name for name in (*RUNTIME_PACKAGES, *RUNTIME_FILES) if not (root / name).exists()]
        if absent:
            print(f"the checkout has no {', '.join(absent)}")
            return 1
        broken = compile_packages(root)
        if broken:
            return report(len(RUNTIME_PACKAGES) + len(RUNTIME_FILES), "packages", broken, started)
        sys.path.insert(0, str(root))
        names = module_names(root)
        return report(len(names), "modules", import_all(names), started)
    if len(argv) >= 2 and argv[0] == "compile":
        root, files = Path(argv[1]).resolve(), argv[2:]
        return report(len(files), "helpers", compile_helpers(root, files), started)
    print("usage: phase1-smoke.py imports <checkout> | compile <checkout> <file>…", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
