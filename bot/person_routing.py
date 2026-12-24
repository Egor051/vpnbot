"""What a person sees of the routing rules in their own subscription and with their own keys
(docs/routing.md). Best effort: a card is shown whatever the rules say."""

from __future__ import annotations

import logging

from bot.container import Services
from i18n import t
from models.dto import KeyBundle, VpnKey
from services.routing_admin import PersonRouting, RoutingService

logger = logging.getLogger(__name__)


async def person_routing(services: Services, bundle: KeyBundle) -> PersonRouting | None:
    """The switch of *bundle*'s card; None: it carries no rules."""
    routing: RoutingService | None = getattr(services, "routing", None)
    if routing is None:
        return None
    try:
        return await routing.person(bundle)
    except Exception:
        logger.warning("the routing rules of bundle_id=%s are not known", bundle.id, exc_info=True)
        return None


async def key_rules_offered(services: Services, key: VpnKey) -> bool:
    """Whether the card of a single key offers «📋 Правила маршрутизации»."""
    routing: RoutingService | None = getattr(services, "routing", None)
    if routing is None or not services.settings.subscription_enabled:
        return False
    try:
        return await routing.for_key(key) is not None
    except Exception:
        logger.warning("the routing rules for key_id=%s are not known", key.id, exc_info=True)
        return False


def _kind(routing: PersonRouting) -> str:
    return "russia" if routing.russia else "rules"


def person_line(routing: PersonRouting) -> str:
    """The line of the subscription's card."""
    return t(f"rt_person_{_kind(routing)}_{'on' if routing.on else 'off'}")


def person_button(routing: PersonRouting) -> str:
    return t(f"btn_rt_person_{_kind(routing)}_{'on' if routing.on else 'off'}")


def person_notices(routing: PersonRouting | None) -> list[str]:
    """Beside the link of a subscription that carries rules: which sites see the real address."""
    return [t(f"rt_person_notice_{_kind(routing)}")] if routing is not None and routing.on else []
