"""Would the bot start with this .env? — run by the wizard's ``settings`` mode (docs/parameters.md).

    <venv python> -I config/settings_check.py FILE [KEY ...]

A process of its own with an empty environment: the candidate file goes through the REAL
``load_settings`` of this checkout, so a value the bot would refuse, a missing partner of a
value (ANOMALY_HYSTERIA2_MAX_CONN needs the statistics secret) and a broken line are found
before anything on the host changes. One JSON line on stdout:

    {"ok": true, "values": {KEY: the value the bot would run with}}
    {"ok": false, "error": why, "protocol": the switched-on protocol that lacks its data, or ""}

Only parameters of the catalogue and the protocols' switches may be asked for: no secret can
get into the answer.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import Settings, SettingsError, load_settings
from config.settings_catalog import PARAMETERS, PROTOCOL_FLAGS

FLAGS = {flag: protocol for protocol, flag in PROTOCOL_FLAGS.items()}


def spell(value: object) -> str:
    """A value as .env spells it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, tuple):
        return ",".join(str(item) for item in value)
    return str(value)


def value_of(settings: Settings, name: str) -> str:
    return spell(getattr(settings, name.lower()))


def protocol_problem(settings: Settings, names: list[str]) -> tuple[str, str]:
    """(protocol, why) of a switched-on protocol that has no address yet."""
    if "HYSTERIA2_ENABLED" in names and settings.hysteria2_enabled:
        try:
            settings.validate_hysteria2_ready()
        except SettingsError as exc:
            return "hysteria2", str(exc)
    return "", ""


def check(path: Path, names: list[str]) -> dict[str, object]:
    unknown = [name for name in names if name not in PARAMETERS and name not in FLAGS]
    if unknown:
        return {"ok": False, "error": f"not a parameter: {unknown[0][:48]}", "protocol": ""}
    try:
        settings = load_settings(path)
        if settings.subscription_enabled:
            settings.validate_subscription_ready()
    except SettingsError as exc:
        # A protocol switched on without its address: load_settings itself refuses.
        asked = next((FLAGS[name] for name in names if name in FLAGS), "")
        return {"ok": False, "error": str(exc), "protocol": asked}
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "protocol": ""}
    protocol, why = protocol_problem(settings, names)
    if protocol:
        return {"ok": False, "error": why, "protocol": protocol}
    return {"ok": True, "values": {name: value_of(settings, name) for name in names}}


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: settings_check.py FILE [KEY ...]", file=sys.stderr)
        return 2
    logging.disable(logging.CRITICAL)  # stdout and stderr are the caller's: one JSON line
    # Nothing of the caller's environment may stand in for a line of the file.
    for name in [name for name in os.environ if name not in ("PATH", "LANG", "LC_ALL", "HOME")]:
        del os.environ[name]
    answer = check(Path(argv[0]), argv[1:])
    print(json.dumps(answer, ensure_ascii=False, sort_keys=True))
    return 0 if answer["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
