"""Family purchases replayed as Stripe sends them, using the SDK's own objects.

Handler inputs follow the pinned API version, where a subscription's billing
period is only on its items. Plain mocks accept any attribute and hide a shape
change that would stop a paying family getting its membership.
"""

from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
import stripe
from sqlalchemy import delete, select

from app.models.parent import Parent
from app.models.product import Product
from app.models.subscription import Subscription, SubscriptionType
from app.models.user import UserAccountType
from app.services.family_membership import get_membership
from app.services.stripe_events import process_stripe_event


@pytest.fixture
def purchase(session):
    suffix = uuid4().hex
    parent = Parent(
        email=f"parent-{suffix}@test.com",
        name="Test Parent",
        type=UserAccountType.PARENT,
        is_active=True,
    )
    session.add(parent)
    session.commit()
    period_end = int((datetime.utcnow() + timedelta(days=365)).timestamp())
    ids = {
        "parent_id": str(parent.id),
        "subscription_id": f"sub_{suffix}",
        "customer_id": f"cus_{suffix}",
        "price_id": f"price_{suffix}",
        "period_end": period_end,
    }
    customer = {
        "id": ids["customer_id"],
        "object": "customer",
        "email": parent.email,
        "name": parent.name,
        "metadata": {},
    }

    def subscription(**overrides):
        return {
            "id": ids["subscription_id"],
            "object": "subscription",
            "customer": ids["customer_id"],
            "status": "active",
            "collection_method": "charge_automatically",
            "metadata": {"wriveted_parent_id": ids["parent_id"]},
            "latest_invoice": f"in_{suffix}",
            "items": {
                "object": "list",
                "data": [
                    {
                        "id": f"si_{suffix}",
                        "object": "subscription_item",
                        "current_period_end": ids["period_end"],
                        "price": {"id": ids["price_id"], "object": "price"},
                    }
                ],
            },
            **overrides,
        }

    def save_customer(self, *args, **kwargs):
        customer["metadata"] = self.metadata.to_dict()
        return self

    def build(cls, payload):
        return lambda *args, **kwargs: cls.construct_from(payload(), "sk_test")

    ids["subscription"] = subscription
    ids["invoice_id"] = f"in_{suffix}"
    with (
        patch.object(
            stripe.Subscription, "retrieve", build(stripe.Subscription, subscription)
        ),
        patch.object(
            stripe.Customer, "retrieve", build(stripe.Customer, lambda: customer)
        ),
        patch.object(stripe.Customer, "save", save_customer),
        patch.object(
            stripe.Price,
            "retrieve",
            build(
                stripe.Price,
                lambda: {"id": ids["price_id"], "object": "price", "product": "prod_1"},
            ),
        ),
        patch.object(
            stripe.Product,
            "retrieve",
            build(
                stripe.Product,
                lambda: {"id": "prod_1", "object": "product", "name": "Family"},
            ),
        ),
    ):
        yield ids

    session.rollback()
    session.execute(
        delete(Subscription).where(Subscription.id == ids["subscription_id"])
    )
    session.execute(delete(Product).where(Product.id == ids["price_id"]))
    session.delete(session.get(Parent, ids["parent_id"]))
    session.commit()


def _deliver(event_type, payload):
    result = process_stripe_event(
        event_type,
        payload,
        event_id=f"evt_{uuid4().hex}",
        event_created=int(datetime.utcnow().timestamp()),
    )
    assert result == {"status": "processed"}


def _checkout(purchase):
    return {
        "id": f"cs_test_{uuid4().hex}",
        "object": "checkout.session",
        "mode": "subscription",
        "payment_status": "paid",
        "subscription": purchase["subscription_id"],
        "customer": purchase["customer_id"],
        "client_reference_id": purchase["parent_id"],
        "metadata": {},
    }


def _invoice(purchase):
    return {
        "id": purchase["invoice_id"],
        "object": "invoice",
        "customer": purchase["customer_id"],
        "status": "paid",
        "metadata": {},
        "parent": {
            "type": "subscription_details",
            "subscription_details": {
                "subscription": purchase["subscription_id"],
                "metadata": {"wriveted_parent_id": purchase["parent_id"]},
            },
        },
    }


def _assert_supporting(session, purchase):
    session.expire_all()
    stored = session.scalar(
        select(Subscription).where(Subscription.id == purchase["subscription_id"])
    )
    assert stored is not None
    assert str(stored.parent_id) == purchase["parent_id"]
    assert stored.type == SubscriptionType.FAMILY
    assert stored.is_active
    assert stored.expiration == datetime.utcfromtimestamp(purchase["period_end"])


@pytest.mark.parametrize(
    "order",
    [
        ("created", "checkout", "invoice", "updated"),
        ("checkout", "created", "invoice", "updated"),
        ("invoice", "created", "updated", "checkout"),
        # checkout.session.completed delayed or lost: the metadata still links the parent.
        ("created", "invoice", "updated"),
        ("invoice", "updated"),
    ],
)
def test_family_purchase_gives_membership_in_any_event_order(session, purchase, order):
    events = {
        "created": ("customer.subscription.created", purchase["subscription"]),
        "updated": ("customer.subscription.updated", purchase["subscription"]),
        "checkout": ("checkout.session.completed", lambda: _checkout(purchase)),
        "invoice": ("invoice.paid", lambda: _invoice(purchase)),
    }
    for name in order:
        event_type, payload = events[name]
        _deliver(event_type, payload())
    _assert_supporting(session, purchase)


@pytest.mark.asyncio
async def test_purchase_and_cancellation_reach_the_membership_api(
    async_session, session, purchase
):
    parent = await async_session.get(Parent, purchase["parent_id"])
    assert not (await get_membership(async_session, parent)).supporting

    _deliver("checkout.session.completed", _checkout(purchase))
    membership = await get_membership(async_session, parent)
    assert membership.supporting and membership.can_manage

    ended_at = int(datetime.utcnow().timestamp())
    _deliver(
        "customer.subscription.deleted",
        purchase["subscription"](status="canceled", ended_at=ended_at),
    )
    async_session.expire_all()
    parent = await async_session.get(Parent, purchase["parent_id"])
    assert not (await get_membership(async_session, parent)).supporting


def test_family_renewal_extends_membership(session, purchase):
    _deliver("checkout.session.completed", _checkout(purchase))
    purchase["period_end"] += 365 * 24 * 60 * 60
    _deliver("customer.subscription.updated", purchase["subscription"]())
    _assert_supporting(session, purchase)
    purchase["period_end"] += 365 * 24 * 60 * 60
    _deliver("invoice.paid", _invoice(purchase))
    _assert_supporting(session, purchase)
