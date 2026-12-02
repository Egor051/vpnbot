"""«Состав» of a subscription's card is exactly what the subscription serves.

The card used to list every child of the bundle, while the endpoint (sub server,
port 2096) filters a BASIC subscription by «👁 в базовых»: a basic subscription with
the main server hidden still listed its direct keys («VLESS (TCP) #306», «Hysteria2
#307»). Both now go through ONE function, ``services.key_bundles.served_children``.

Pinned here, on a real database with the real services:

* a BASIC subscription with a hidden server: its keys are neither in «Состав» nor in
  what the endpoint serves; unhiding brings them back to both;
* an EXTENDED subscription keeps every key in both;
* the traffic figures (the total and the per-protocol split) do not change — they
  are what was really used, hidden keys included;
* nothing served: a clear line instead of an empty block;
* «Конфиг» hands out the sub-URL (and its QR) only — no key of its own — and that
  URL serves what «Состав» shows.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from test_key_bundle_service import ADMIN, OWNER
from test_key_bundle_ui import _BundleViews, _Callback, _services, _State, _stats, _TrafficStats
from test_relay_subscriptions import _Estate

from bot import bundles as bot_bundles
from bot.availability import FULL_AVAILABILITY
from bot.bundles import bundle_detail_text, subscription_url
from bot.handlers import key_bundles as handlers
from bot.rate_limit import RateLimiter
from db.database import Database
from i18n import t
from models.dto import KeyBundle, KeyTrafficStatsView, TelegramUserProfile, VpnKey
from models.enums import KeyBundleKind, UserRole, VpnKeyStatus, VpnKeyType
from repositories.users import UserRepository
from services import key_bundles as key_bundles_service
from services.relay import RelaySnapshot
from subscription_server import render
from subscription_server.render import render_links

pytestmark = pytest.mark.timeout(60)


@pytest.fixture
async def estate(tmp_path: Path) -> Any:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    users = UserRepository(db)
    for uid in (ADMIN, OWNER):
        await users.upsert_profile(TelegramUserProfile(uid, f"user{uid}", "User"), UserRole.APPROVED_USER, "now")
    try:
        yield _Estate(tmp_path, db)
    finally:
        await db.close()


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any, **__: Any) -> bool:
        return True

    monkeypatch.setattr(handlers, "ensure_private_callback", yes)


def _traffic(keys: list[VpnKey]) -> list[KeyTrafficStatsView]:
    """Every child used 1000 B down / 10 B up — the hidden ones too."""
    return [KeyTrafficStatsView(key=key, owner=None, stats=_stats(key.id, 1000, 10)) for key in keys]


async def _card(estate: _Estate, bundle: KeyBundle) -> str:
    """The card the user opens (``bundle:open``), through the real handler."""
    children = await estate.children(bundle.id)
    services = _services(views=_BundleViews([bundle], keys=children), traffic_stats=_TrafficStats(_traffic(children)))
    services.relays = estate.relays
    callback = _Callback(f"bundle:open:{bundle.id}")
    await handlers.open_bundle(callback, services, RateLimiter())  # type: ignore[arg-type]
    return str(callback.message.last_text)


def _composition(card: str) -> str:
    start = card.index(t("bundle_composition"))
    return card[start:card.index(t("stats_block_title"), start)]


def _traffic_block(card: str) -> str:
    return card[card.index(t("stats_block_title")):]


def _listed(card: str, keys: list[VpnKey]) -> set[int]:
    block = _composition(card)
    return {key.id for key in keys if f"#{key.id}\n" in block + "\n"}


async def _served(estate: _Estate, bundle: KeyBundle) -> set[int]:
    """The children whose link the endpoint serves (its own render of its own view)."""
    body = "\n".join(render_links(await estate.view(bundle.id), estate.settings))
    served = set()
    for key in await estate.children(bundle.id):
        secret = str(key.payload.get("secret") or "") if key.key_type is VpnKeyType.HYSTERIA2 else ""
        uuid = str(key.payload.get("uuid") or key.uuid or "")
        if (secret and secret in body) or (uuid and uuid in body):
            served.add(key.id)
    return served


async def _setup(estate: _Estate, kind: KeyBundleKind) -> tuple[KeyBundle, list[VpnKey], list[VpnKey]]:
    """A subscription with direct keys and keys through ru1: (bundle, direct, via ru1)."""
    await estate.add_relay("ru1", in_subscriptions=True)
    bundle = await estate.create(kind)
    children = await estate.children(bundle.id)
    direct = [key for key in children if key.relay is None]
    relayed = [key for key in children if key.relay == "ru1"]
    assert direct and relayed
    return bundle, direct, relayed


async def test_basic_with_the_main_server_hidden(estate: _Estate) -> None:
    bundle, direct, relayed = await _setup(estate, KeyBundleKind.BASIC)
    before = await _card(estate, bundle)
    assert _listed(before, direct + relayed) == {k.id for k in direct + relayed}

    await estate.relays.set_main_basic_visible(ADMIN, False)
    after = await _card(estate, bundle)
    hidden = {key.id for key in direct}
    assert _listed(after, direct + relayed) == {key.id for key in relayed}, "«Состав» lists a hidden key"
    assert await _served(estate, bundle) == {key.id for key in relayed}, "the endpoint serves a hidden key"
    assert not hidden & await _served(estate, bundle)
    # The traffic is what was really used — the hidden keys' included, unchanged.
    assert _traffic_block(after) == _traffic_block(before)
    assert t("bundle_stats_total") in _traffic_block(after)


async def test_basic_with_a_relay_hidden(estate: _Estate) -> None:
    bundle, direct, relayed = await _setup(estate, KeyBundleKind.BASIC)
    ru1 = await estate.relay("ru1")
    await estate.relays.update(ADMIN, ru1.id, basic_visible=False)
    card = await _card(estate, bundle)
    assert _listed(card, direct + relayed) == {key.id for key in direct}
    assert await _served(estate, bundle) == {key.id for key in direct}


async def test_extended_keeps_every_key(estate: _Estate) -> None:
    bundle, direct, relayed = await _setup(estate, KeyBundleKind.EXTENDED)
    await estate.relays.set_main_basic_visible(ADMIN, False)
    card = await _card(estate, bundle)
    every = {key.id for key in direct + relayed}
    assert _listed(card, direct + relayed) == every
    assert await _served(estate, bundle) == every


async def test_unhiding_brings_the_keys_back(estate: _Estate) -> None:
    bundle, direct, relayed = await _setup(estate, KeyBundleKind.BASIC)
    every = {key.id for key in direct + relayed}
    await estate.relays.set_main_basic_visible(ADMIN, False)
    assert _listed(await _card(estate, bundle), direct + relayed) == {key.id for key in relayed}
    await estate.relays.set_main_basic_visible(ADMIN, True)
    assert _listed(await _card(estate, bundle), direct + relayed) == every
    assert await _served(estate, bundle) == every


def _child(key_id: int, *, relay: str | None, status: VpnKeyStatus = VpnKeyStatus.ACTIVE) -> VpnKey:
    from test_key_bundle_ui import _key

    return dataclasses.replace(_key(key_id), relay=relay, status=status)


def _bundle(kind: KeyBundleKind) -> KeyBundle:
    from test_key_bundle_ui import _bundle as make

    return dataclasses.replace(make(), kind=kind)


def test_nothing_served_says_so() -> None:
    """Every child behind a relay that is switched off (or revoked): no empty block."""
    from conftest import make_relay

    off = RelaySnapshot.of([make_relay(1, "ru1", enabled=False)])
    keys = [_child(1, relay="ru1"), _child(2, relay=None, status=VpnKeyStatus.REVOKED)]
    text = bundle_detail_text(
        _bundle(KeyBundleKind.BASIC), keys, viewer_user_id=OWNER, available=FULL_AVAILABILITY,
        relays=off, main_basic_visible=True,
    )
    block = _composition(text)
    assert t("bundle_composition_nothing_served") in block
    assert "#1" not in block and "#2" not in block


def test_every_server_hidden_is_served_and_listed_as_the_endpoint_does() -> None:
    """The endpoint's fail-open (an empty subscription would 404): the card shows it too."""
    from conftest import make_relay

    hidden = RelaySnapshot.of([make_relay(1, "ru1", basic_visible=False)])
    keys = [_child(1, relay=None), _child(2, relay="ru1")]
    text = bundle_detail_text(
        _bundle(KeyBundleKind.BASIC), keys, viewer_user_id=OWNER, available=FULL_AVAILABILITY,
        relays=hidden, main_basic_visible=False,
    )
    assert "#1" in _composition(text) and "#2" in _composition(text)


def test_one_function_decides_for_the_card_and_the_endpoint() -> None:
    assert bot_bundles.served_children is key_bundles_service.served_children
    assert render.served_children is key_bundles_service.served_children


async def test_the_config_button_hands_out_the_url_only(estate: _Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    """«Конфиг»: the sub-URL and a QR of it — no key of the bundle, hidden or not; the
    URL serves what «Состав» shows (the tests above)."""
    bundle, _, _ = await _setup(estate, KeyBundleKind.BASIC)
    await estate.relays.set_main_basic_visible(ADMIN, False)
    children = await estate.children(bundle.id)
    services = _services(views=_BundleViews([bundle], keys=children))
    services.relays = estate.relays
    sent: list[str] = []

    async def capture(*_: Any, qr_content: str, **__: Any) -> list[int]:
        sent.append(qr_content)
        return [1]

    monkeypatch.setattr(handlers, "send_config_with_qr", capture)
    callback = _Callback(f"bundle:show:{bundle.id}")
    await handlers.show_bundle_config(callback, _State(), services, RateLimiter(), None)  # type: ignore[arg-type]
    url = subscription_url(services.settings, bundle.token)
    assert url is not None and sent == [url]
    text = str(callback.message.last_text)
    assert url in text
    assert t("bundle_composition") not in text, "no list of keys on the config screen"
    for key in children:
        for secret in (key.uuid, key.email_label, key.payload.get("uuid"), key.payload.get("secret")):
            assert not secret or str(secret) not in text + "".join(sent), f"key #{key.id} handed out"


def test_every_card_of_the_bot_passes_the_main_servers_flag() -> None:
    """A screen that shows «Состав» without the flag would list the main server's keys
    of a basic subscription that hides it — the bug this file pins."""
    import ast

    root = Path(__file__).resolve().parents[1] / "bot"
    missing = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in {"bundle_detail_text", "bundle_created_text"}
                    and "main_basic_visible" not in {kw.arg for kw in node.keywords}):
                missing.append(f"{path.relative_to(root.parent)}:{node.lineno}")
    assert missing == []
