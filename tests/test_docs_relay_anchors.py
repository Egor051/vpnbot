"""Every ``docs/relay.md#<anchor>`` the code points at is a real heading there.

A comment once sent readers to docs/relay.md «Режим фолбэка» — the Russian
heading, which lives in docs/relay.ru.md; the English file calls it
"Fallback mode (hub)". The anchors are GitHub's heading slugs.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_REF = re.compile(r"docs/relay\.md#([\w-]+)")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")


def _slug(heading: str) -> str:
    """GitHub's anchor of a heading: lower case, punctuation dropped, spaces to '-'."""
    text = re.sub(r"[`*_]", "", heading.strip().lower())
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        match = _HEADING.match(line)
        if match and not in_fence:
            anchors.add(_slug(match.group(1)))
    return anchors


def test_the_slug_matches_github() -> None:
    assert _slug("Fallback mode (hub)") == "fallback-mode-hub"
    assert _slug("Bringing a relay to the defaults") == "bringing-a-relay-to-the-defaults"


def test_code_points_only_at_real_relay_doc_anchors() -> None:
    anchors = _anchors(ROOT / "docs" / "relay.md")
    referenced: dict[str, list[str]] = {}
    for folder in ("bot", "services", "repositories", "models", "db", "adapters", "tests"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            for anchor in _REF.findall(path.read_text(encoding="utf-8")):
                referenced.setdefault(anchor, []).append(str(path.relative_to(ROOT)))
    assert "fallback-mode-hub" in referenced
    missing = {anchor: files for anchor, files in referenced.items() if anchor not in anchors}
    assert missing == {}
