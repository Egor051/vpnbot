"""Key-card titles come from i18n (config_card_title_*), never a Russian literal.

Audit Z03-008 (a2c1cf6) localized the cards; the Hysteria2 «relay switched off»
fallback at creation still built ``f"Hysteria2-ключ #{id}"`` by hand, so an
English-speaking admin got a Russian title on that one screen.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_KEY_SERVICES = ("services/xray.py", "services/hysteria.py", "services/awg.py")
_RUSSIAN_TITLE = re.compile(r"[\"'][^\"'\n]*-ключ #")


def test_no_key_service_hard_codes_a_russian_card_title() -> None:
    offenders = [
        f"{name}:{number}"
        for name in _KEY_SERVICES
        for number, line in enumerate((ROOT / name).read_text(encoding="utf-8").splitlines(), start=1)
        if _RUSSIAN_TITLE.search(line) and "logger." not in line
    ]
    assert offenders == []
