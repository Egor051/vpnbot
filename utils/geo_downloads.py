"""``geo.json``: how many geo files the subscription endpoint sent, hour by hour (docs/geo-files.md).

The endpoint writes it (subscription_server/geo.py), the bot reads it (services/geo_admin.py).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

GEO_DOWNLOADS_NAME = "geo.json"
GEO_DOWNLOADS_FILE = Path("/run/vpn-bot-subscription") / GEO_DOWNLOADS_NAME
KEEP_HOURS = 25
_MAX_BYTES = 16 * 1024


def read_downloads(path: Path) -> dict[int, dict[str, int]]:
    """Hour (unix time // 3600) → file → copies; {} when there is no such file or it is damaged."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(_MAX_BYTES + 1)
        data = json.loads(raw) if len(raw) <= _MAX_BYTES else None
        hours = data.get("hours") if isinstance(data, dict) else None
        return {int(hour): {str(kind): int(count) for kind, count in counts.items()} for hour, counts in (hours or {}).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def last_day(hours: Mapping[int, Mapping[str, int]], now: float) -> dict[str, int]:
    """The copies of each file in the last 24 hours."""
    total: dict[str, int] = {}
    for hour, counts in hours.items():
        if 0 <= int(now) // 3600 - hour < 24:
            for kind, count in counts.items():
                total[kind] = total.get(kind, 0) + count
    return total
