"""Paying for a school through a billing account that sponsors it.

See docs/billing-accounts-and-sponsorship.md. Stripe is mocked; webhook
transitions run through ``process_stripe_event`` against the real database.
"""

import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
import stripe
from sqlalchemy import delete, select, text

from app import crud
from app.api.dependencies.security import create_user_access_token
from app.models.billing_account import (
    BillingAccount,
    BillingAccountInvitation,
    BillingAccountMember,
    SchoolSponsorship,
)
from app.models.event_outbox import EventOutbox
from app.models.product import Product
from app.models.school import School, SchoolState
from app.models.school_billing import (
    SchoolBillingAccount,
    SchoolBillingAttempt,
)
from app.models.stripe_contribution import StripeContributionReceipt
from app.models.subscription import Subscription, SubscriptionType
from app.models.user import User, UserAccountType
from app.schemas.users.user_create import UserCreateIn
from app.services import billing_accounts as billing_accounts_module
from app.services import school_billing as school_billing_module
from app.services import school_billing_status as school_billing_status_module
from app.services import school_sponsorships as school_sponsorships_module
from app.services.stripe_events import (
    _handle_contribution_checkout_completed,
    _resolve_school_from_metadata,
    process_stripe_event,
)
from app.services.stripe_price_cache import StripePriceInfo

PRICE_ID = "price_sponsored_school"


class _SchoolBillingStripe:
    """Customer creation lives in billing_accounts; follow school_billing's patch."""

    def __getattr__(self, name):
        return getattr(school_billing_module.stripe, name)


@pytest.fixture(autouse=True)
def _stripe_configured(monkeypatch):
    settings = school_billing_module.settings
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setattr(settings, "STRIPE_SCHOOL_PRICE_IDS", [PRICE_ID])
    monkeypatch.setattr(settings, "STRIPE_SCHOOL_PRICE_IDS_BY_COUNTRY", {})
    monkeypatch.setattr(settings, "SCHOOL_ADMIN_URL", "https://admin.hueybooks.test")
    monkeypatch.setattr(billing_accounts_module, "stripe", _SchoolBillingStripe())
    price = StripePriceInfo(
        unit_amount=24000, currency="aud", interval="year", interval_count=1
    )

    async def _price(price_id, **kwargs):
        return price

    monkeypatch.setattr(school_billing_status_module, "get_price_info", _price)
    monkeypatch.setattr(
        school_billing_status_module, "get_price_info_sync", lambda *a, **k: price
    )
    monkeypatch.setattr(school_sponsorships_module, "get_price_info", _price)


class World(SimpleNamespace):
    def headers(self, user: User) -> dict:
        return {"Authorization": f"bearer {create_user_access_token(user)}"}


@pytest.fixture()
def world(session):
    """Two schools with administrators, a parent, and a stranger."""
    session.merge(Product(id=PRICE_ID, name="School subscription"))
    schools = []
    for label in ("Sponsor", "Beneficiary"):
        school = School(
            name=f"{label} School {secrets.token_hex(4)}",
            country_code="ATA",
            state=SchoolState.INACTIVE,
            info={"onboarding": {"contact_email": f"{label.lower()}@school.test"}},
        )
        session.add(school)
        schools.append(school)
    session.flush()

    def user(name, **kwargs):
        return crud.user.create(
            db=session,
            obj_in=UserCreateIn(
                name=name, email=f"{secrets.token_hex(5)}@test.com", **kwargs
            ),
            commit=False,
        )

    w = World(
        payer_school=schools[0],
        school=schools[1],
        payer_school_admin=user(
            "Payer admin", type=UserAccountType.SCHOOL_ADMIN, school_id=schools[0].id
        ),
        school_admin=user(
            "Beneficiary admin",
            type=UserAccountType.SCHOOL_ADMIN,
            school_id=schools[1].id,
        ),
        parent=user("A parent"),
        stranger=user("A stranger"),
    )
    session.commit()
    yield w

    session.rollback()
    school_ids = [s.wriveted_identifier for s in schools]
    accounts = select(BillingAccount.id).where(
        (BillingAccount.school_id.in_(school_ids))
        | (BillingAccount.owner_user_id.in_([w.parent.id, w.stranger.id]))
    )
    session.execute(
        delete(SchoolBillingAttempt).where(
            SchoolBillingAttempt.school_id.in_(school_ids)
        )
    )
    session.execute(delete(Subscription).where(Subscription.school_id.in_(school_ids)))
    session.execute(
        delete(SchoolSponsorship).where(
            SchoolSponsorship.school_id.in_(school_ids)
            | SchoolSponsorship.billing_account_id.in_(accounts)
        )
    )
    session.execute(
        delete(BillingAccountInvitation).where(
            BillingAccountInvitation.billing_account_id.in_(accounts)
        )
    )
    session.execute(
        delete(BillingAccountMember).where(
            BillingAccountMember.billing_account_id.in_(accounts)
        )
    )
    session.execute(delete(BillingAccount).where(BillingAccount.id.in_(accounts)))
    session.execute(
        delete(SchoolBillingAccount).where(
            SchoolBillingAccount.school_id.in_(school_ids)
        )
    )
    for u in (w.payer_school_admin, w.school_admin, w.parent, w.stranger):
        session.delete(session.get(User, u.id))
    session.flush()
    for s in schools:
        session.delete(session.get(School, s.id))
    session.commit()


async def _person_account(async_client, w, user, name="Parents of the school"):
    response = await async_client.post(
        "/v1/billing-accounts",
        headers=w.headers(user),
        json={"owner_kind": "person", "display_name": name},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _offer(async_client, w, account, school, user):
    return await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships",
        headers=w.headers(user),
        json={"school_id": str(school.wriveted_identifier), "message": "Go well"},
    )


async def _accepted_sponsorship(async_client, w, account, sponsor_user):
    offered = await _offer(async_client, w, account, w.school, sponsor_user)
    assert offered.status_code == 201, offered.text
    accepted = await async_client.post(
        f"/v1/school/{w.school.wriveted_identifier}/sponsorships/"
        f"{offered.json()['id']}/accept",
        headers=w.headers(w.school_admin),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    return accepted.json()


def _emails_with_subject(session, needle: str) -> list[dict]:
    session.rollback()
    rows = session.scalars(
        select(EventOutbox).where(EventOutbox.event_type == "email_notification")
    ).all()
    return [
        row.payload["email_data"]
        for row in rows
        if isinstance(row.payload, dict)
        and needle in (row.payload.get("email_data") or {}).get("subject", "")
    ]


def _complete_checkout(retrieve, *, school, attempt, customer, subscription_id):
    retrieve.return_value = {
        "id": subscription_id,
        "object": "subscription",
        "customer": customer,
        "status": "active",
        "collection_method": "charge_automatically",
        "current_period_end": int(
            (datetime.utcnow() + timedelta(days=365)).timestamp()
        ),
        "items": {"data": [{"price": {"id": PRICE_ID}}]},
        "metadata": {"school_billing_attempt_id": str(attempt.id)},
    }
    process_stripe_event(
        "checkout.session.completed",
        {
            "id": attempt.stripe_checkout_session_id,
            "object": "checkout.session",
            "subscription": subscription_id,
            "customer": customer,
            "payment_status": "paid",
            "client_reference_id": str(school.wriveted_identifier),
            "metadata": {"school_billing_attempt_id": str(attempt.id)},
        },
        event_id=f"evt_{uuid4().hex}",
        event_created=int(datetime.utcnow().timestamp()),
    )


@pytest.mark.asyncio
@patch("app.services.school_sponsorships.stripe.Subscription.modify")
@patch("app.services.stripe_events.StripeSubscription.retrieve")
@patch("app.services.school_billing.stripe")
async def test_parent_pays_for_school_straight_away(
    mock_stripe, retrieve, modify, async_client, session, world
):
    w = world
    account = await _person_account(async_client, w, w.parent)
    assert account["owner_kind"] == "person"
    started_sponsorship = await _offer(async_client, w, account, w.school, w.parent)
    assert started_sponsorship.status_code == 201, started_sponsorship.text
    sponsorship = started_sponsorship.json()
    assert sponsorship["status"] == "offered"
    # The school hears about it once the payment lands, not before.
    assert not _emails_with_subject(session, f"is paying for {w.school.name}")

    mock_stripe.Customer.create.return_value = Mock(id="cus_parent")
    mock_stripe.checkout.Session.create.return_value = Mock(
        id=f"cs_{uuid4().hex}", url="https://checkout.test/sponsor"
    )
    started = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}/checkout",
        headers={**w.headers(w.parent), "Idempotency-Key": "sponsor-key"},
    )
    assert started.status_code == 200, started.text
    assert started.json()["checkout_url"] == "https://checkout.test/sponsor"

    _, customer_kwargs = mock_stripe.Customer.create.call_args
    # A sponsor's customer pays for many schools and must not name one.
    assert "wriveted_school_id" not in customer_kwargs["metadata"]
    assert customer_kwargs["name"] == "Parents of the school"
    _, checkout = mock_stripe.checkout.Session.create.call_args
    assert checkout["customer"] == "cus_parent"
    assert checkout["client_reference_id"] == str(w.school.wriveted_identifier)
    assert checkout["metadata"]["billing_account_id"] == account["id"]
    assert checkout["metadata"]["school_sponsorship_id"] == sponsorship["id"]
    assert checkout["subscription_data"]["description"] == (
        f"Huey Books for {w.school.name}"
    )
    assert checkout["success_url"].startswith(
        f"https://admin.hueybooks.test/billing-accounts/{account['id']}"
    )

    # The school sees that its sponsor is paying, but not the sponsor's link,
    # and cannot reuse the sponsor's key or start a second payment meanwhile.
    status = await async_client.get(
        f"/v1/school/{w.school.wriveted_identifier}/billing-status",
        headers=w.headers(w.school_admin),
    )
    assert status.status_code == 200, status.text
    assert status.json()["current_attempt"]["checkout_url"] is None
    assert status.json()["current_attempt"]["paid_by_sponsor"] is True
    assert status.json()["capabilities"]["blocking_reason"] == (
        "sponsor_attempt_in_progress"
    )
    for key in ("sponsor-key", "school-key"):
        own = await async_client.post(
            f"/v1/school/{w.school.wriveted_identifier}/checkout",
            headers={**w.headers(w.school_admin), "Idempotency-Key": key},
        )
        assert own.status_code == 409, own.text
        assert "sponsor" not in own.text.lower() or "checkout.test" not in own.text

    attempt = session.scalar(
        select(SchoolBillingAttempt).where(
            SchoolBillingAttempt.school_id == w.school.wriveted_identifier
        )
    )
    _complete_checkout(
        retrieve,
        school=w.school,
        attempt=attempt,
        customer="cus_parent",
        subscription_id="sub_sponsored",
    )

    session.expire_all()
    subscription = session.get(Subscription, "sub_sponsored")
    assert str(subscription.billing_account_id) == account["id"]
    assert str(subscription.school_sponsorship_id) == sponsorship["id"]
    assert subscription.paid_at is not None
    assert session.get(School, w.school.id).state == SchoolState.ACTIVE
    assert _emails_with_subject(session, "is paying for")
    assert session.get(SchoolSponsorship, sponsorship["id"]).status == "accepted"

    # A second sponsor cannot pay for a school that is already paid for.
    other = await _person_account(async_client, w, w.stranger, "A neighbour")
    second = await _offer(async_client, w, other, w.school, w.stranger)
    assert second.status_code == 409, second.text
    assert "Sponsor a purpose" in second.text

    status = await async_client.get(
        f"/v1/school/{w.school.wriveted_identifier}/billing-status",
        headers=w.headers(w.school_admin),
    )
    body = status.json()
    assert body["entitlement"]["source"] == "paid_subscription"
    assert body["payer"] == {
        "kind": "sponsor",
        "display_name": "Parents of the school",
        "sponsorship_id": sponsorship["id"],
    }
    assert body["capabilities"]["manage"] is False
    portal = await async_client.post(
        f"/v1/school/{w.school.wriveted_identifier}/billing-portal",
        headers=w.headers(w.school_admin),
    )
    assert portal.status_code == 404

    listed = await async_client.get(
        f"/v1/billing-accounts/{account['id']}/sponsorships",
        headers=w.headers(w.parent),
    )
    assert listed.json()[0]["paying"] == "paying"

    # A paying sponsorship is stopped in Stripe, not withdrawn here.
    withdraw = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}/withdraw",
        headers=w.headers(w.parent),
    )
    assert withdraw.status_code == 409

    # Past its paid-through date with a renewal unpaid, the subscription is
    # still live in Stripe, so neither side can close the sponsorship.
    live = session.get(Subscription, "sub_sponsored")
    live.expiration = datetime.utcnow() - timedelta(days=1)
    session.commit()
    listed = await async_client.get(
        f"/v1/billing-accounts/{account['id']}/sponsorships",
        headers=w.headers(w.parent),
    )
    assert listed.json()[0]["paying"] == "lapsed"
    refused = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/"
        f"{sponsorship['id']}/withdraw",
        headers=w.headers(w.parent),
    )
    assert refused.status_code == 409, refused.text

    # The school can still say no thanks: renewal stops and the sponsor is told.
    declined = await async_client.post(
        f"/v1/school/{w.school.wriveted_identifier}/sponsorships/"
        f"{sponsorship['id']}/end",
        headers=w.headers(w.school_admin),
    )
    assert declined.status_code == 200, declined.text
    assert declined.json()["status"] == "ended"
    modify.assert_called_once_with("sub_sponsored", cancel_at_period_end=True)
    assert _emails_with_subject(session, "said no thanks")

    # A later event with no attempt keeps the recorded payer.
    retrieve.return_value = {**retrieve.return_value, "metadata": {}}
    process_stripe_event(
        "customer.subscription.updated",
        {"id": "sub_sponsored", "object": "subscription", "customer": "cus_parent"},
        event_id=f"evt_{uuid4().hex}",
        event_created=int(datetime.utcnow().timestamp()) + 5,
    )
    session.expire_all()
    assert (
        str(session.get(Subscription, "sub_sponsored").billing_account_id)
        == (account["id"])
    )


@pytest.mark.asyncio
@patch("app.services.school_billing.stripe")
async def test_school_sponsors_another_school_by_invoice_once(
    mock_stripe, async_client, session, world
):
    w = world
    created = await async_client.post(
        "/v1/billing-accounts",
        headers=w.headers(w.payer_school_admin),
        json={
            "owner_kind": "school",
            "school_id": str(w.payer_school.wriveted_identifier),
        },
    )
    assert created.status_code == 201, created.text
    account = created.json()
    assert account["display_name"] == w.payer_school.name

    self_offer = await _offer(
        async_client, w, account, w.payer_school, w.payer_school_admin
    )
    assert self_offer.status_code == 422

    sponsorship = await _accepted_sponsorship(
        async_client, w, account, w.payer_school_admin
    )
    mock_stripe.Customer.create.return_value = Mock(id="cus_payer_school")
    mock_stripe.Subscription.create.return_value = stripe.Subscription.construct_from(
        {
            "id": "sub_invoice_sponsored",
            "object": "subscription",
            "latest_invoice": {"id": "in_sponsored", "hosted_invoice_url": "https://i"},
        },
        "sk_test",
    )
    invoice = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}"
        "/invoice-subscription",
        headers={**w.headers(w.payer_school_admin), "Idempotency-Key": "inv-1"},
        json={"billing_email": "bursar@example.com"},
    )
    assert invoice.status_code == 200, invoice.text
    _, customer_kwargs = mock_stripe.Customer.create.call_args
    # The paying school's own customer names the paying school.
    assert customer_kwargs["metadata"]["wriveted_school_id"] == str(
        w.payer_school.wriveted_identifier
    )
    _, modify_kwargs = mock_stripe.Customer.modify.call_args
    assert modify_kwargs["name"] == w.payer_school.name
    _, sub_kwargs = mock_stripe.Subscription.create.call_args
    assert sub_kwargs["description"] == f"Huey Books for {w.school.name}"
    assert sub_kwargs["metadata"]["wriveted_school_id"] == str(
        w.school.wriveted_identifier
    )

    # The beneficiary has net-terms access while the sponsor's invoice is open.
    session.expire_all()
    assert session.get(School, w.school.id).state == SchoolState.ACTIVE
    assert session.get(School, w.payer_school.id).state == SchoolState.INACTIVE

    process_stripe_event(
        "invoice.voided",
        {"id": "in_sponsored", "object": "invoice", "customer": "cus_payer_school"},
        event_id=f"evt_{uuid4().hex}",
        event_created=int(datetime.utcnow().timestamp()),
    )
    session.expire_all()
    assert session.get(School, w.school.id).state == SchoolState.INACTIVE

    again = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}"
        "/invoice-subscription",
        headers={**w.headers(w.payer_school_admin), "Idempotency-Key": "inv-2"},
        json={"billing_email": "bursar@example.com"},
    )
    assert again.status_code == 409, again.text
    assert "card" in again.json()["detail"]


def test_sponsored_events_resolve_the_beneficiary_not_the_payer(session, world):
    """Customer metadata names the paying school; the local row wins."""
    w = world
    session.add(
        Subscription(
            id="sub_resolve",
            school_id=w.school.wriveted_identifier,
            type=SubscriptionType.SCHOOL,
            stripe_customer_id="cus_payer_school",
            product_id=PRICE_ID,
            is_active=True,
            paid_at=datetime.utcnow(),
            expiration=datetime.utcnow() + timedelta(days=30),
        )
    )
    session.commit()
    payer_customer = {
        "id": "cus_payer_school",
        "metadata": {"wriveted_school_id": str(w.payer_school.wriveted_identifier)},
    }
    resolved = _resolve_school_from_metadata(
        session,
        {"id": "in_x", "object": "invoice", "subscription": "sub_resolve"},
        "invoice",
        payer_customer,
    )
    assert resolved.id == w.school.id


@pytest.mark.asyncio
async def test_offer_rules_and_authority(async_client, session, world):
    w = world
    account = await _person_account(async_client, w, w.parent)

    # Strangers cannot see or use someone else's account.
    for method, path in (
        ("get", f"/v1/billing-accounts/{account['id']}"),
        ("get", f"/v1/billing-accounts/{account['id']}/sponsorships"),
    ):
        response = await getattr(async_client, method)(
            path, headers=w.headers(w.stranger)
        )
        assert response.status_code == 404, (path, response.text)
    stolen = await _offer(async_client, w, account, w.school, w.stranger)
    assert stolen.status_code == 404

    first = await _offer(async_client, w, account, w.school, w.parent)
    again = await _offer(async_client, w, account, w.school, w.parent)
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    sponsorship_id = first.json()["id"]

    # Only the beneficiary's administrators answer.
    wrong_school = await async_client.post(
        f"/v1/school/{w.school.wriveted_identifier}/sponsorships/{sponsorship_id}/accept",
        headers=w.headers(w.payer_school_admin),
    )
    assert wrong_school.status_code == 404
    listed = await async_client.get(
        f"/v1/school/{w.school.wriveted_identifier}/sponsorships",
        headers=w.headers(w.school_admin),
    )
    assert listed.json()[0]["sponsor_name"] == "Parents of the school"
    assert listed.json()[0]["latest_attempt"] is None

    declined = await async_client.post(
        f"/v1/school/{w.school.wriveted_identifier}/sponsorships/{sponsorship_id}/decline",
        headers=w.headers(w.school_admin),
    )
    assert declined.json()["status"] == "declined"
    assert _emails_with_subject(session, "declined your Huey Books sponsorship")

    # An expired offer cannot be accepted.
    renewed = await _offer(async_client, w, account, w.school, w.parent)
    session.execute(
        text("UPDATE school_sponsorships SET expires_at = :past WHERE id = :id"),
        {
            "past": datetime.now(timezone.utc) - timedelta(minutes=1),
            "id": renewed.json()["id"],
        },
    )
    session.commit()
    late = await async_client.post(
        f"/v1/school/{w.school.wriveted_identifier}/sponsorships/"
        f"{renewed.json()['id']}/accept",
        headers=w.headers(w.school_admin),
    )
    assert late.status_code == 409
    session.expire_all()
    assert session.get(SchoolSponsorship, renewed.json()["id"]).status == "expired"


@pytest.mark.asyncio
async def test_billing_admins_are_explicit(async_client, session, world):
    w = world
    account = await _person_account(async_client, w, w.parent)
    # Inviting an unknown email looks the same as inviting a known one.
    unknown = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/members",
        headers=w.headers(w.parent),
        json={"email": "nobody-here@example.com"},
    )
    assert unknown.status_code == 202, unknown.text
    first = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/members",
        headers=w.headers(w.parent),
        json={"email": w.stranger.email.upper()},
    )
    added = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/members",
        headers=w.headers(w.parent),
        json={"email": w.stranger.email},
    )
    assert first.status_code == added.status_code == 202, added.text
    assert set(unknown.json()) == set(added.json())
    pending = await async_client.get(
        f"/v1/billing-accounts/{account['id']}/invitations",
        headers=w.headers(w.parent),
    )
    assert sorted(row["email"] for row in pending.json()) == sorted(
        ["nobody-here@example.com", w.stranger.email.lower()]
    )
    links = [
        email["html_content"].split("accept-invitation/?token=")[1].split('"')[0]
        for email in _emails_with_subject(session, "Help manage Parents of the school")
        if w.stranger.email.lower() in email["to_emails"]
    ]
    assert len(links) == 2
    stale, token = links
    # Resending replaces the earlier link; the stranger is not an admin yet.
    refused = await async_client.post(
        "/v1/billing-account-invitations/accept",
        headers=w.headers(w.stranger),
        json={"token": stale},
    )
    assert refused.status_code == 404
    not_yet = await async_client.get(
        f"/v1/billing-accounts/{account['id']}", headers=w.headers(w.stranger)
    )
    assert not_yet.status_code == 404
    # A forwarded link is no use to someone signed in with another address.
    forwarded = await async_client.post(
        "/v1/billing-account-invitations/accept",
        headers=w.headers(w.payer_school_admin),
        json={"token": token},
    )
    assert forwarded.status_code == 404
    assert "different email" in forwarded.json()["detail"]
    accepted = await async_client.post(
        "/v1/billing-account-invitations/accept",
        headers=w.headers(w.stranger),
        json={"token": token},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["id"] == account["id"]
    reused = await async_client.post(
        "/v1/billing-account-invitations/accept",
        headers=w.headers(w.payer_school_admin),
        json={"token": token},
    )
    assert reused.status_code == 404
    unknown_id = unknown.json()["id"]
    revoked = await async_client.delete(
        f"/v1/billing-accounts/{account['id']}/invitations/{unknown_id}",
        headers=w.headers(w.parent),
    )
    assert revoked.status_code == 204
    shared = await async_client.get(
        f"/v1/billing-accounts/{account['id']}", headers=w.headers(w.stranger)
    )
    assert shared.status_code == 200
    # The owner of a personal account cannot be removed by someone they added.
    owner = await async_client.delete(
        f"/v1/billing-accounts/{account['id']}/members/{w.parent.id}",
        headers=w.headers(w.stranger),
    )
    assert owner.status_code == 409
    removed = await async_client.delete(
        f"/v1/billing-accounts/{account['id']}/members/{w.stranger.id}",
        headers=w.headers(w.parent),
    )
    assert removed.status_code == 204
    last = await async_client.delete(
        f"/v1/billing-accounts/{account['id']}/members/{w.parent.id}",
        headers=w.headers(w.parent),
    )
    assert last.status_code == 409
    gone = await async_client.get(
        f"/v1/billing-accounts/{account['id']}", headers=w.headers(w.stranger)
    )
    assert gone.status_code == 404
    # A removed admin can't use their old link to read the account again.
    again = await async_client.post(
        "/v1/billing-account-invitations/accept",
        headers=w.headers(w.stranger),
        json={"token": token},
    )
    assert again.status_code == 404


@pytest.mark.asyncio
@patch("app.services.billing_accounts.stripe")
async def test_billing_details_reach_the_stripe_customer(
    mock_stripe, async_client, session, world
):
    w = world
    created = await _person_account(async_client, w, w.parent)
    account = session.get(BillingAccount, UUID(created["id"]))
    account.stripe_customer_id = "cus_parent_details"
    session.commit()

    updated = await async_client.patch(
        f"/v1/billing-accounts/{created['id']}",
        headers=w.headers(w.parent),
        json={"billing_email": "accounts@example.com"},
    )
    assert updated.status_code == 200, updated.text
    mock_stripe.Customer.modify.assert_called_once_with(
        "cus_parent_details", email="accounts@example.com"
    )

    mock_stripe.Customer.modify.side_effect = RuntimeError("stripe down")
    failed = await async_client.patch(
        f"/v1/billing-accounts/{created['id']}",
        headers=w.headers(w.parent),
        json={"billing_email": "other@example.com"},
    )
    assert failed.status_code == 503
    session.expire_all()
    assert session.get(BillingAccount, account.id).billing_email == (
        "accounts@example.com"
    )


@pytest.mark.asyncio
async def test_school_ends_an_unpaid_sponsorship(async_client, session, world):
    w = world
    account = await _person_account(async_client, w, w.parent)
    sponsorship = await _accepted_sponsorship(async_client, w, account, w.parent)
    ended = await async_client.post(
        f"/v1/school/{w.school.wriveted_identifier}/sponsorships/"
        f"{sponsorship['id']}/end",
        headers=w.headers(w.school_admin),
    )
    assert ended.status_code == 200, ended.text
    assert ended.json()["status"] == "ended"
    unpaid = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}/checkout",
        headers=w.headers(w.parent),
    )
    assert unpaid.status_code == 409


@patch("app.services.stripe_events.StripeCustomer")
def test_contribution_to_sponsored_school_leaves_sponsor_billing_alone(
    mock_customer, session, world
):
    w = world
    account = BillingAccount(
        owner_kind="person",
        owner_user_id=w.parent.id,
        display_name="A parent",
        stripe_customer_id="cus_parent_contrib",
    )
    session.add(account)
    session.flush()
    session.add(
        Subscription(
            id="sub_sponsored_contrib",
            school_id=w.school.wriveted_identifier,
            type=SubscriptionType.SCHOOL,
            stripe_customer_id="cus_parent_contrib",
            billing_account_id=account.id,
            product_id=PRICE_ID,
            is_active=True,
            paid_at=datetime.utcnow(),
            expiration=datetime.utcnow() + timedelta(days=300),
        )
    )
    session.commit()

    checkout_id = f"cs_contrib_{uuid4().hex}"
    _handle_contribution_checkout_completed(
        session,
        session.get(School, w.school.id),
        {
            "id": checkout_id,
            "object": "checkout.session",
            "metadata": {"kind": "school_contribution"},
            "client_reference_id": str(w.school.wriveted_identifier),
            "payment_status": "paid",
            "amount_total": 2500,
            "currency": "aud",
            "customer_details": {"email": "donor@example.test"},
        },
    )
    session.commit()

    mock_customer.create_balance_transaction.assert_not_called()
    receipt = session.get(StripeContributionReceipt, checkout_id)
    assert receipt.crediting == "sponsored_support"
    session.execute(
        delete(StripeContributionReceipt).where(
            StripeContributionReceipt.checkout_session_id == checkout_id
        )
    )
    session.commit()


@patch("app.services.stripe_events.StripeCustomer")
def test_contribution_to_a_sponsoring_school_is_not_credited_to_shared_customer(
    mock_customer, session, world
):
    w = world
    account = BillingAccount(
        owner_kind="school",
        school_id=w.payer_school.wriveted_identifier,
        display_name=w.payer_school.name,
        stripe_customer_id="cus_shared_school",
    )
    session.add(account)
    session.flush()
    for subscription_id, school in (
        ("sub_shared_own", w.payer_school),
        ("sub_shared_sponsored", w.school),
    ):
        session.add(
            Subscription(
                id=subscription_id,
                school_id=school.wriveted_identifier,
                type=SubscriptionType.SCHOOL,
                stripe_customer_id="cus_shared_school",
                billing_account_id=account.id,
                product_id=PRICE_ID,
                is_active=True,
                paid_at=datetime.utcnow(),
                expiration=datetime.utcnow() + timedelta(days=300),
            )
        )
    session.commit()

    checkout_id = f"cs_contrib_{uuid4().hex}"
    _handle_contribution_checkout_completed(
        session,
        session.get(School, w.payer_school.id),
        {
            "id": checkout_id,
            "object": "checkout.session",
            "metadata": {"kind": "school_contribution"},
            "client_reference_id": str(w.payer_school.wriveted_identifier),
            "payment_status": "paid",
            "amount_total": 2500,
            "currency": "aud",
            "customer_details": {"email": "donor@example.com"},
        },
    )
    session.commit()

    # The shared balance would pay the sponsored school's next invoice too.
    mock_customer.create_balance_transaction.assert_not_called()
    receipt = session.get(StripeContributionReceipt, checkout_id)
    assert receipt.crediting == "shared_customer_support"
    session.execute(
        delete(StripeContributionReceipt).where(
            StripeContributionReceipt.checkout_session_id == checkout_id
        )
    )
    session.commit()


def test_renewal_reminder_goes_to_the_sponsor(session, world):
    w = world
    w.school.state = SchoolState.ACTIVE
    account = BillingAccount(
        owner_kind="person",
        owner_user_id=w.parent.id,
        display_name="A parent",
        billing_email="parent@payer.test",
        stripe_customer_id="cus_parent_renewal",
    )
    session.add(account)
    session.flush()
    session.add(
        Subscription(
            id="sub_sponsored_renewal",
            school_id=w.school.wriveted_identifier,
            type=SubscriptionType.SCHOOL,
            stripe_customer_id="cus_parent_renewal",
            billing_account_id=account.id,
            product_id=PRICE_ID,
            is_active=True,
            paid_at=datetime.utcnow(),
            expiration=datetime.utcnow() + timedelta(days=10),
        )
    )
    session.commit()

    with patch("app.services.stripe_events.StripeCustomer.retrieve") as retrieve:
        retrieve.return_value = {"id": "cus_parent_renewal", "metadata": {}}
        process_stripe_event(
            "invoice.upcoming",
            {
                "object": "invoice",
                "customer": "cus_parent_renewal",
                "subscription": "sub_sponsored_renewal",
                "amount_due": 24000,
                "currency": "aud",
            },
            event_id=f"evt_{uuid4().hex}",
        )
    emails = _emails_with_subject(session, f"sponsorship of {w.school.name}")
    assert [email["to_emails"] for email in emails] == [["parent@payer.test"]]


@pytest.mark.asyncio
@patch("app.services.sponsor_purposes.stripe")
@patch("app.services.school_billing.stripe")
async def test_sponsor_pays_for_a_purpose_and_staff_place_it(
    mock_stripe,
    purpose_stripe,
    async_client,
    session,
    world,
    test_wrivetedadmin_account,
):
    w = world
    purpose_stripe.StripeError = stripe.StripeError
    account = await _person_account(async_client, w, w.parent)
    started = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships",
        headers=w.headers(w.parent),
        json={"purpose": "A school that needs it", "country_code": "ata"},
    )
    assert started.status_code == 201, started.text
    sponsorship = started.json()
    assert sponsorship["school_id"] is None
    assert sponsorship["purpose"] == "A school that needs it"
    assert sponsorship["invoice_available"] is False

    # Neither side of the request can leave out both a school and a purpose.
    empty = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships",
        headers=w.headers(w.parent),
        json={"message": "hi"},
    )
    assert empty.status_code == 422

    mock_stripe.Customer.create.return_value = Mock(id="cus_purpose")
    purpose_stripe.checkout.Session.create.return_value = Mock(
        id="cs_purpose", url="https://checkout.test/purpose"
    )
    checkout = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}/checkout",
        headers=w.headers(w.parent),
    )
    assert checkout.status_code == 200, checkout.text
    assert checkout.json()["checkout_url"] == "https://checkout.test/purpose"
    _, params = purpose_stripe.checkout.Session.create.call_args
    assert params["customer"] == "cus_purpose"
    assert params["metadata"]["kind"] == "sponsor_purpose"
    assert params["idempotency_key"] == f"purpose-checkout:{sponsorship['id']}"
    invoice = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}"
        "/invoice-subscription",
        headers=w.headers(w.parent),
        json={"billing_email": "accounts@example.com"},
    )
    assert invoice.status_code == 409
    # The sponsor withdraws with the checkout still open, then pays it anyway:
    # the payment must still reach staff rather than strand the money.
    withdrawn = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}/withdraw",
        headers=w.headers(w.parent),
    )
    assert withdrawn.status_code == 200, withdrawn.text

    period_end = int((datetime.utcnow() + timedelta(days=365)).timestamp())
    metadata = {
        "kind": "sponsor_purpose",
        "school_sponsorship_id": sponsorship["id"],
        "billing_account_id": account["id"],
    }
    process_stripe_event(
        "invoice.paid",
        {
            "id": "in_purpose",
            "object": "invoice",
            "customer": "cus_purpose",
            "parent": {
                "subscription_details": {
                    "subscription": "sub_purpose",
                    "metadata": metadata,
                }
            },
            "lines": {"data": [{"period": {"end": period_end}}]},
        },
        event_id=f"evt_{uuid4().hex}",
        event_created=int(datetime.utcnow().timestamp()),
    )
    session.expire_all()
    stored = session.get(SchoolSponsorship, sponsorship["id"])
    assert stored.status == "accepted"
    assert stored.stripe_subscription_id == "sub_purpose"
    assert stored.school_id is None
    # Nothing reaches a school until staff place it.
    assert session.get(Subscription, "sub_purpose") is None

    listed = await async_client.get(
        f"/v1/billing-accounts/{account['id']}/sponsorships",
        headers=w.headers(w.parent),
        params={"status": "accepted"},
    )
    assert [row["id"] for row in listed.json()] == [sponsorship["id"]]
    assert listed.json()[0]["paying"] == "paying"
    withdraw = await async_client.post(
        f"/v1/billing-accounts/{account['id']}/sponsorships/{sponsorship['id']}/withdraw",
        headers=w.headers(w.parent),
    )
    assert withdraw.status_code == 409

    staff = w.headers(test_wrivetedadmin_account)
    for user in (w.parent, w.school_admin):
        refused = await async_client.get(
            "/v1/sponsorships/unplaced", headers=w.headers(user)
        )
        assert refused.status_code == 404
    unplaced = await async_client.get("/v1/sponsorships/unplaced", headers=staff)
    assert sponsorship["id"] in [row["id"] for row in unplaced.json()]

    purpose_stripe.Subscription.modify.return_value = (
        stripe.Subscription.construct_from(
            {
                "id": "sub_purpose",
                "status": "active",
                "collection_method": "charge_automatically",
                "items": {"data": [{"price": {"id": PRICE_ID}}]},
            },
            "sk_test",
        )
    )
    placed = await async_client.post(
        f"/v1/sponsorships/{sponsorship['id']}/place",
        headers=staff,
        json={"school_id": str(w.school.wriveted_identifier)},
    )
    assert placed.status_code == 200, placed.text
    assert placed.json()["school_id"] == str(w.school.wriveted_identifier)
    _, modified = purpose_stripe.Subscription.modify.call_args
    assert modified["metadata"] == {
        "wriveted_school_id": str(w.school.wriveted_identifier)
    }

    session.expire_all()
    subscription = session.get(Subscription, "sub_purpose")
    assert subscription.school_id == w.school.wriveted_identifier
    assert str(subscription.billing_account_id) == account["id"]
    assert subscription.paid_at is not None and subscription.is_active
    assert session.get(School, w.school.id).state == SchoolState.ACTIVE
    assert _emails_with_subject(session, f"is paying for {w.school.name}")
    assert _emails_with_subject(session, f"now supports {w.school.name}")

    # Placed once; the school's later events take the ordinary path.
    again = await async_client.post(
        f"/v1/sponsorships/{sponsorship['id']}/place",
        headers=staff,
        json={"school_id": str(w.payer_school.wriveted_identifier)},
    )
    assert again.status_code == 409

    # Staff can list sponsored schools and see who pays; others cannot filter.
    found = await async_client.get(
        "/v1/schools",
        headers=staff,
        params={"q": w.school.name, "sponsored": "true"},
    )
    assert found.status_code == 200, found.text
    rows = {row["wriveted_identifier"]: row for row in found.json()}
    assert rows[str(w.school.wriveted_identifier)]["sponsor_name"] == (
        "Parents of the school"
    )
    unsponsored = await async_client.get(
        "/v1/schools",
        headers=staff,
        params={"q": w.payer_school.name, "sponsored": "true"},
    )
    assert str(w.payer_school.wriveted_identifier) not in {
        row["wriveted_identifier"] for row in unsponsored.json()
    }
    public = await async_client.get(
        "/v1/schools", headers=w.headers(w.parent), params={"q": w.school.name}
    )
    assert all(row.get("sponsor_name") is None for row in public.json())
