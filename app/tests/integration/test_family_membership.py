"""The optional supporting-family plan: checkout, status and billing portal."""

from datetime import datetime, timedelta

import pytest
import stripe
from sqlalchemy import delete

from app.models.product import Product
from app.models.subscription import Subscription
from app.services import family_membership
from app.tests.integration.test_family_api import parent as parent  # noqa: F401

MONTHLY = "price_family_monthly_test"


class _FakeStripe:
    def __init__(self):
        self.checkouts = []
        self.portals = []
        stub = self

        class Price:
            @staticmethod
            def retrieve(price_id):
                return stripe.Price.construct_from(
                    {
                        "id": price_id,
                        "recurring": {"interval": "month"},
                        "unit_amount": 1200,
                        "currency": "aud",
                    },
                    "sk_test_family",
                )

        class _Checkout:
            class Session:
                @staticmethod
                def create(**params):
                    stub.checkouts.append(params)
                    return type("S", (), {"url": "https://checkout.test/s"})()

        class _Portal:
            class Session:
                @staticmethod
                def create(**params):
                    stub.portals.append(params)
                    return type("S", (), {"url": "https://portal.test/s"})()

        self.Price = Price
        self.checkout = _Checkout
        self.billing_portal = _Portal
        self.api_key = None


@pytest.fixture()
def fake_stripe(monkeypatch):
    fake = _FakeStripe()
    monkeypatch.setattr(family_membership, "stripe", fake)
    monkeypatch.setattr(family_membership, "_price_cache", {})
    settings = family_membership.get_settings()
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test_family")
    monkeypatch.setattr(settings, "STRIPE_FAMILY_PRICE_IDS", [MONTHLY])
    return fake


def test_a_parent_sees_the_optional_plan(client, parent, fake_stripe):
    _, headers = parent
    response = client.get("/v1/family/membership", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "supporting": False,
        "expiration": None,
        "can_manage": False,
        "supported_by": None,
        "plans": [
            {
                "price_id": MONTHLY,
                "interval": "month",
                "unit_amount": 1200,
                "currency": "aud",
            }
        ],
    }


def test_checkout_is_tied_to_the_parent(client, parent, fake_stripe):
    parent_id, headers = parent
    response = client.post(
        "/v1/family/membership/checkout", headers=headers, json={"price_id": MONTHLY}
    )
    assert response.status_code == 200, response.text
    assert response.json()["url"] == "https://checkout.test/s"
    (params,) = fake_stripe.checkouts
    assert params["client_reference_id"] == str(parent_id)
    assert params["line_items"] == [{"price": MONTHLY, "quantity": 1}]
    assert params["success_url"].endswith("/family/?supporting=thanks")


def test_checkout_refuses_an_unoffered_price(client, parent, fake_stripe):
    _, headers = parent
    response = client.post(
        "/v1/family/membership/checkout",
        headers=headers,
        json={"price_id": "price_someone_else"},
    )
    assert response.status_code == 404
    assert fake_stripe.checkouts == []


def test_a_supporting_family_manages_rather_than_rebuys(
    client, session, parent, fake_stripe, monkeypatch
):
    parent_id, headers = parent
    session.merge(Product(id=MONTHLY, name="Growing Reader"))
    session.add(
        Subscription(
            id="sub_family_old",
            parent_id=parent_id,
            stripe_customer_id="cus_family_test",
            is_active=False,
            expiration=datetime.utcnow() - timedelta(days=200),
            product_id=MONTHLY,
        )
    )
    session.add(
        Subscription(
            id="sub_family_test",
            parent_id=parent_id,
            stripe_customer_id="cus_family_test",
            is_active=True,
            expiration=datetime.utcnow() + timedelta(days=30),
            product_id=MONTHLY,
        )
    )
    session.commit()
    try:
        status = client.get("/v1/family/membership", headers=headers).json()
        assert status["supporting"] is True
        assert status["can_manage"] is True

        again = client.post(
            "/v1/family/membership/checkout",
            headers=headers,
            json={"price_id": MONTHLY},
        )
        assert again.status_code == 409

        portal = client.post("/v1/family/membership/portal", headers=headers)
        assert portal.status_code == 200, portal.text
        assert fake_stripe.portals[0]["customer"] == "cus_family_test"

        settings = family_membership.get_settings()
        monkeypatch.setattr(settings, "STRIPE_FAMILY_PRICE_IDS", [])
        hidden = client.post("/v1/family/membership/portal", headers=headers)
        assert hidden.status_code == 200, hidden.text
    finally:
        session.execute(
            delete(Subscription).where(
                Subscription.id.in_(["sub_family_test", "sub_family_old"])
            )
        )
        session.execute(delete(Product).where(Product.id == MONTHLY))
        session.commit()


def test_only_parents_can_start_checkout(
    client, test_schooladmin_account_headers, fake_stripe
):
    response = client.post(
        "/v1/family/membership/checkout",
        headers=test_schooladmin_account_headers,
        json={"price_id": MONTHLY},
    )
    assert response.status_code == 403
