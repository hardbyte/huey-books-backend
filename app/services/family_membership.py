"""The optional supporting-family plan: a parent pays to support Huey.

Every family feature stays free. Paying only records a subscription on the
parent, which the existing Stripe webhook links through the checkout
session's ``client_reference_id``.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime

import stripe
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.config import get_settings
from app.models.subscription import Subscription
from app.models.user import User
from app.services.family import _require_parent
from app.services.stripe_client import configure_stripe
from app.services.workspace_errors import WorkspaceConflict, WorkspaceNotFound

logger = get_logger()

_price_cache: dict[str, "Plan"] = {}


@dataclass(frozen=True)
class Plan:
    price_id: str
    interval: str | None
    unit_amount: int | None
    currency: str


@dataclass(frozen=True)
class Membership:
    supporting: bool
    expiration: datetime | None
    can_manage: bool
    plans: list[Plan]
    # Another grown-up on one of the parent's children who pays, if the
    # parent doesn't.
    supported_by: str | None = None


class FamilyBillingUnavailable(Exception):
    pass


def _configure() -> list[str]:
    settings = get_settings()
    if not settings.STRIPE_SECRET_KEY:
        return []
    configure_stripe()
    return list(settings.STRIPE_FAMILY_PRICE_IDS)


async def _plan(price_id: str) -> Plan:
    if price_id not in _price_cache:
        price = await asyncio.to_thread(stripe.Price.retrieve, price_id)
        recurring = price.recurring
        _price_cache[price_id] = Plan(
            price_id=price_id,
            interval=recurring.interval if recurring else None,
            unit_amount=price.unit_amount,
            currency=price.currency or "",
        )
    return _price_cache[price_id]


async def _subscription(session: AsyncSession, parent: User) -> Subscription | None:
    # Cancelled subscriptions are kept, so a parent who resubscribes has
    # several rows; the active, latest-ending one is the current plan.
    return await session.scalar(
        select(Subscription)
        .where(Subscription.parent_id == parent.id)
        .order_by(Subscription.is_active.desc(), Subscription.expiration.desc())
        .limit(1)
    )


def _is_supporting(subscription: Subscription | None) -> bool:
    return bool(
        subscription
        and subscription.is_active
        and subscription.stripe_customer_id
        and subscription.expiration > datetime.utcnow()
    )


async def get_membership(session: AsyncSession, parent: User) -> Membership:
    _require_parent(parent)
    subscription = await _subscription(session, parent)
    plans: list[Plan] = []
    for price_id in _configure():
        try:
            plans.append(await _plan(price_id))
        except Exception as e:
            logger.error("Family price lookup failed", price_id=price_id, error=str(e))
    supported_by = None
    if not _is_supporting(subscription):
        from app.services.guardians import list_co_guardians

        for other in await list_co_guardians(session, parent):
            if _is_supporting(await _subscription(session, other)):
                supported_by = other.name
                break
    return Membership(
        supporting=_is_supporting(subscription),
        expiration=subscription.expiration if subscription else None,
        can_manage=bool(subscription and subscription.stripe_customer_id),
        plans=plans,
        supported_by=supported_by,
    )


async def start_checkout(session: AsyncSession, parent: User, price_id: str) -> str:
    _require_parent(parent)
    if price_id not in _configure():
        raise WorkspaceNotFound("That plan isn't available")
    subscription = await _subscription(session, parent)
    if _is_supporting(subscription):
        raise WorkspaceConflict("Your family is already a supporting family")

    app_url = get_settings().HUEY_BOOKS_APP_URL.rstrip("/")
    params: dict = {
        "mode": "subscription",
        "line_items": [{"price": price_id, "quantity": 1}],
        "client_reference_id": str(parent.id),
        "success_url": f"{app_url}/family/?supporting=thanks",
        "cancel_url": f"{app_url}/family/",
        "allow_promotion_codes": True,
        "subscription_data": {"metadata": {"wriveted_parent_id": str(parent.id)}},
    }
    if subscription and subscription.stripe_customer_id:
        params["customer"] = subscription.stripe_customer_id
    elif parent.email:
        params["customer_email"] = parent.email

    try:
        checkout = await asyncio.to_thread(stripe.checkout.Session.create, **params)
    except Exception as e:
        logger.error("Family checkout failed", parent_id=str(parent.id), error=str(e))
        raise FamilyBillingUnavailable("Could not start checkout. Please try again.")
    return checkout.url


async def billing_portal_url(session: AsyncSession, parent: User) -> str:
    _require_parent(parent)
    subscription = await _subscription(session, parent)
    # Existing supporters can manage their plan even when new offers are hidden.
    _configure()
    if not get_settings().STRIPE_SECRET_KEY or not (
        subscription and subscription.stripe_customer_id
    ):
        raise WorkspaceNotFound("There's no family plan to manage")
    app_url = get_settings().HUEY_BOOKS_APP_URL.rstrip("/")
    try:
        portal = await asyncio.to_thread(
            stripe.billing_portal.Session.create,
            customer=subscription.stripe_customer_id,
            return_url=f"{app_url}/family/",
        )
    except Exception as e:
        logger.error(
            "Family billing portal failed", parent_id=str(parent.id), error=str(e)
        )
        raise FamilyBillingUnavailable("Could not open billing. Please try again.")
    return portal.url
