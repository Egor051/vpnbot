"""Shared helpers of the relay tests.

:func:`pair` completes a pairing the way the bot does (bot/handlers/admin_relays.py):
the relay's address → the host key's fingerprint (services/relays.py
``probe_host_key``) → «✅ Совпадает» (``complete`` with the probe's tag). A test of
the confirmation itself (tests/test_relay_host_key.py) takes the two steps apart.
"""

from __future__ import annotations

from typing import Any


async def pair(service: Any, actor: int, pairing_id: int, address: str) -> Any:
    probe = await service.probe_host_key(actor, pairing_id, address)
    return await service.complete(actor, pairing_id, confirmed=probe.tag)
