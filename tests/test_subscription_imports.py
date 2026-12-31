"""What the subscription's process imports: never aiogram (docs/subscription.md «Start-to-bind delay»).

It binds its port only after its imports, and aiogram was nine tenths of them: 21 of the seconds after
a boot in which a client gets no subscription, and 117 MB of a server with 1 GB."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# The first module on the way that imports aiogram is named, not only the fact.
CODE = """
import sys

class Refuse:
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] == "aiogram":
            raise SystemExit("aiogram is imported by " + next(
                f.f_globals["__name__"] for f in frames() if not f.f_globals["__name__"].startswith(("importlib", "__main__"))))
        return None

def frames():
    frame = sys._getframe(1)
    while frame is not None:
        yield frame
        frame = frame.f_back

sys.meta_path.insert(0, Refuse())
import {module}
print("ok")
"""


@pytest.mark.parametrize("module", ["subscription_server.__main__", "hy2_auth.__main__"])
def test_a_sidecar_starts_without_aiogram(module: str) -> None:
    done = subprocess.run([sys.executable, "-c", CODE.replace("{module}", module)], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert (done.stdout.strip(), done.returncode) == ("ok", 0), done.stderr[-2000:]
