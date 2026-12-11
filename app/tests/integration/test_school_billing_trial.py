"""A school that subscribes while it has free access pays only once it ends.

Starting card checkout or invoice billing during a live invite, staff or
contribution grant creates the Stripe subscription with a trial ending when the
grant does. The trial keeps the grant (cancelling early must not cost the free
months), is not counted as paying, and a school on invoice terms keeps access
while its post-trial (or any renewal) invoice is within terms.
"""

import calendar
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
import stripe
from sqlalchemy import select

from app.models.product import Product
from app.models.school import School, SchoolState
from app.models.school_billing import (
    SchoolBillingAttempt,
    SchoolBillingAttemptStatus,
    SchoolBillingMethod,
)
from app.models.subscription import Subscription, SubscriptionType
from app.repositories.school_repository import school_repository
from app.services import billing_accounts as billing_accounts_module
from app.services import school_billing as school_billing_module
from app.services import school_billing_status as school_billing_status_module
from app.services.school_access import (
    INVITE_GRANT_PRODUCT_ID,
    INVITE_GRANT_SOURCE,
    INVOICE_PENDING_GRANT_SOURCE,
    INVOICE_PENDING_PRODUCT_ID,
    invite_grant_id,
    invoice_pending_grant_id,
)
from app.services.school_billing import (
    create_school_checkout_session,
    create_school_invoice_subscription,
)
from app.services.school_billing_status import resolve_school_billing_status
from app.services.stripe_events import process_stripe_event
from app.services.stripe_price_cache import StripePriceInfo

PRICE_ID = "price_trial_school"


class _SchoolBillingStripe:
    """Customer creation lives in billing_accounts; follow school_billing's patch."""

    def __getattr__(self, name):
        return getattr(school_billing_module.stripe, name)

    def __setattr__(self, name, value):
        setattr(school_billing_module.stripe, name, value)


@pytest.fixture(autouse=True)
def _customers_follow_school_billing_stripe(monkeypatch):
    monkeypatch.setattr(billing_accounts_module, "stripe", _SchoolBillingStripe())


@pytest.fixture(autouse=True)
def _stripe_customer_lookup(monkeypatch):
    """Webhooks without a billing attempt look the customer up on Stripe."""
    customer = Mock()
    customer.retrieve.side_effect = lambda customer_id: {
        "id": customer_id,
        "object": "customer",
        "metadata": {},
    }
    monkeypatch.setattr("app.services.stripe_events.StripeCustomer", customer)


@pytest.fixture(autouse=True)
def stripe_invoice_status(monkeypatch):
    """The live status Stripe reports for any invoice; tests can change it."""
    status = {"value": "open"}
    invoice = Mock()
    invoice.retrieve.side_effect = lambda invoice_id: {
        "id": invoice_id,
        "object": "invoice",
        "status": status["value"],
    }
    monkeypatch.setattr("app.services.stripe_events.StripeInvoice", invoice)
    return status


def _configure_stripe(monkeypatch):
    settings = school_billing_module.settings
    monkeypatch.setattr(settings, "STRIPE_SECRET_KEY", "sk_test")
    monkeypatch.setattr(settings, "STRIPE_SCHOOL_PRICE_IDS", [PRICE_ID])
    monkeypatch.setattr(settings, "STRIPE_SCHOOL_PRICE_IDS_BY_COUNTRY", {})
    monkeypatch.setattr(settings, "HUEY_BOOKS_APP_URL", "https://app.hueybooks.test")
    monkeypatch.setattr(settings, "INVOICE_DAYS_UNTIL_DUE", 30)
    monkeypatch.setattr(settings, "INVOICE_PENDING_GRACE_DAYS", 14)
    monkeypatch.setattr(school_billing_status_module, "get_settings", lambda: settings)
    price_info = StripePriceInfo(
        unit_amount=24000, currency="aud", interval="year", interval_count=1
    )

    async def _fake_get_price_info(price_id, **kwargs):
        return price_info

    monkeypatch.setattr(
        school_billing_status_module, "get_price_info", _fake_get_price_info
    )
    monkeypatch.setattr(
        school_billing_status_module,
        "get_price_info_sync",
        lambda price_id, **kwargs: price_info,
    )


def _invite_grant(school_id, expiration: datetime) -> Subscription:
    return Subscription(
        id=invite_grant_id(school_id),
        school_id=school_id,
        type=SubscriptionType.SCHOOL,
        stripe_customer_id="",
        is_active=True,
        expiration=expiration,
        product_id=INVITE_GRANT_PRODUCT_ID,
        info={"source": INVITE_GRANT_SOURCE},
    )


async def _invited_school(async_session, *, grant_ends_in: timedelta | None):
    school = School(
        name=f"Invited School {uuid4().hex[:8]}",
        wriveted_identifier=uuid4(),
        country_code="ATA",
        state=SchoolState.ACTIVE,
    )
    async_session.add(school)
    await async_session.merge(Product(id=INVITE_GRANT_PRODUCT_ID, name="Invite"))
    await async_session.flush()
    grant_end = None
    if grant_ends_in is not None:
        grant_end = (datetime.utcnow() + grant_ends_in).replace(microsecond=0)
        async_session.add(_invite_grant(school.wriveted_identifier, grant_end))
    await async_session.commit()
    return school, grant_end


def _mock_checkout(mock_stripe):
    mock_stripe.Customer.create.return_value = Mock(id=f"cus_{uuid4().hex}")
    checkout_session_id = f"cs_{uuid4().hex}"
    mock_stripe.checkout.Session.create.return_value = Mock(
        id=checkout_session_id,
        url=f"https://checkout.stripe.test/c/{checkout_session_id}",
    )


# --------------------------------------------------------------------------- #
# Starting billing
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@patch("app.services.school_billing.stripe")
async def test_checkout_during_free_access_trials_until_the_grant_ends(
    mock_stripe, async_session, monkeypatch
):
    _configure_stripe(monkeypatch)
    school, grant_end = await _invited_school(
        async_session, grant_ends_in=timedelta(days=90)
    )
    _mock_checkout(mock_stripe)

    await create_school_checkout_session(school, session=async_session)

    params = mock_stripe.checkout.Session.create.call_args.kwargs
    assert params["subscription_data"]["trial_end"] == calendar.timegm(
        grant_end.utctimetuple()
    )
    assert params["subscription_data"]["metadata"]["wriveted_school_id"] == str(
        school.wriveted_identifier
    )


@pytest.mark.asyncio
@patch("app.services.school_billing.stripe")
async def test_checkout_without_free_access_charges_now(
    mock_stripe, async_session, monkeypatch
):
    _configure_stripe(monkeypatch)
    school, _ = await _invited_school(async_session, grant_ends_in=None)
    _mock_checkout(mock_stripe)

    await create_school_checkout_session(school, session=async_session)

    params = mock_stripe.checkout.Session.create.call_args.kwargs
    assert "trial_end" not in params["subscription_data"]


@pytest.mark.asyncio
@patch("app.services.school_billing.stripe")
async def test_checkout_when_grant_ends_within_48_hours_charges_now(
    mock_stripe, async_session, monkeypatch
):
    _configure_stripe(monkeypatch)
    school, _ = await _invited_school(async_session, grant_ends_in=timedelta(hours=47))
    _mock_checkout(mock_stripe)

    await create_school_checkout_session(school, session=async_session)

    params = mock_stripe.checkout.Session.create.call_args.kwargs
    assert "trial_end" not in params["subscription_data"]


@pytest.mark.asyncio
async def test_billing_status_offer_discloses_trial_end(async_session, monkeypatch):
    _configure_stripe(monkeypatch)
    school, grant_end = await _invited_school(
        async_session, grant_ends_in=timedelta(days=90)
    )

    status = await resolve_school_billing_status(async_session, school)

    assert status.offer.trial_ends_at == grant_end
    assert status.capabilities.card is True


@pytest.mark.asyncio
@patch("app.services.school_billing.stripe")
async def test_invoice_billing_during_free_access_trials_without_net_terms_grant(
    mock_stripe, async_session, monkeypatch
):
    _configure_stripe(monkeypatch)
    school, grant_end = await _invited_school(
        async_session, grant_ends_in=timedelta(days=90)
    )
    mock_stripe.Customer.create.return_value = Mock(id=f"cus_{uuid4().hex}")
    mock_stripe.Subscription.create.return_value = stripe.Subscription.construct_from(
        {
            "id": f"sub_{uuid4().hex}",
            "object": "subscription",
            "status": "trialing",
            "latest_invoice": {
                "id": f"in_{uuid4().hex}",
                "hosted_invoice_url": "https://pay.stripe.test/i/zero",
            },
        },
        "sk_test",
    )

    result = await create_school_invoice_subscription(
        async_session,
        school,
        billing_email="bursar@school.example",
        po_number="PO-777",
    )

    params = mock_stripe.Subscription.create.call_args.kwargs
    assert params["trial_end"] == calendar.timegm(grant_end.utctimetuple())
    assert params["collection_method"] == "send_invoice"
    assert params["invoice_settings"] == {
        "custom_fields": [{"name": "PO number", "value": "PO-777"}]
    }
    mock_stripe.Invoice.modify.assert_not_called()
    assert "invoice_settings" not in mock_stripe.Customer.modify.call_args.kwargs
    # The first invoice is for nothing, so there is nothing to pay yet.
    assert result.hosted_invoice_url is None

    pending = await async_session.get(
        Subscription, invoice_pending_grant_id(school.wriveted_identifier)
    )
    assert pending is None
    await async_session.refresh(school)
    assert school.state == SchoolState.ACTIVE


# --------------------------------------------------------------------------- #
# Webhooks
# --------------------------------------------------------------------------- #


def _trialing_subscription(subscription_id, customer_id, trial_end: datetime):
    return {
        "id": subscription_id,
        "object": "subscription",
        "customer": customer_id,
        "status": "trialing",
        "collection_method": "charge_automatically",
        "current_period_end": int(trial_end.timestamp()),
        "trial_end": int(trial_end.timestamp()),
        "items": {"data": [{"price": {"id": PRICE_ID}}]},
    }


def _seed_card_attempt(session, school, *, grant_end):
    session.merge(Product(id=INVITE_GRANT_PRODUCT_ID, name="Invite"))
    session.merge(Product(id=PRICE_ID, name="School"))
    session.add(_invite_grant(school.wriveted_identifier, grant_end))
    attempt = SchoolBillingAttempt(
        id=uuid4(),
        school_id=school.wriveted_identifier,
        method=SchoolBillingMethod.CARD,
        status=SchoolBillingAttemptStatus.CHECKOUT_OPEN,
        client_idempotency_key=f"trial-{uuid4().hex}",
        configured_price_id=PRICE_ID,
        stripe_checkout_session_id=f"cs_{uuid4().hex}",
        expires_at=datetime.utcnow() + timedelta(hours=23),
    )
    session.add(attempt)
    school.state = SchoolState.ACTIVE
    session.commit()
    return attempt


@patch("app.services.stripe_events.StripeSubscription.retrieve")
def test_trial_checkout_keeps_free_access_and_is_not_counted_as_paying(
    mock_retrieve, session, test_school
):
    grant_end = (datetime.utcnow() + timedelta(days=90)).replace(microsecond=0)
    attempt = _seed_card_attempt(session, test_school, grant_end=grant_end)
    subscription_id = f"sub_{uuid4().hex}"
    customer_id = f"cus_{uuid4().hex}"
    mock_retrieve.return_value = _trialing_subscription(
        subscription_id, customer_id, grant_end
    )

    process_stripe_event(
        "checkout.session.completed",
        {
            "id": attempt.stripe_checkout_session_id,
            "object": "checkout.session",
            "mode": "subscription",
            "payment_status": "no_payment_required",
            "client_reference_id": str(test_school.wriveted_identifier),
            "customer": customer_id,
            "subscription": subscription_id,
            "metadata": {"school_billing_attempt_id": str(attempt.id)},
        },
        event_id=f"evt_{uuid4().hex}",
        event_created=int(datetime.utcnow().timestamp()),
    )

    session.expire_all()
    assert session.get(SchoolBillingAttempt, attempt.id).status == (
        SchoolBillingAttemptStatus.PAID
    )
    subscription = session.get(Subscription, subscription_id)
    assert subscription.stripe_status == "trialing"
    assert subscription.is_active is True
    assert subscription.expiration == grant_end
    # Cancelling the trial must not end the free months early.
    assert session.get(
        Subscription, invite_grant_id(test_school.wriveted_identifier)
    ).is_active
    assert session.get(School, test_school.id).state == SchoolState.ACTIVE

    def schools_with(has_active_subscription):
        query = school_repository.get_all_query_with_optional_filters(
            session,
            has_active_subscription=has_active_subscription,
            official_identifier=test_school.official_identifier,
        )
        return session.execute(query).scalars().all()

    assert schools_with(True) == []
    assert [school.id for school in schools_with(False)] == [test_school.id]


@patch("app.services.stripe_events.StripeSubscription.retrieve")
def test_first_real_payment_after_trial_retires_free_access(
    mock_retrieve, session, test_school
):
    grant_end = (datetime.utcnow() + timedelta(days=90)).replace(microsecond=0)
    attempt = _seed_card_attempt(session, test_school, grant_end=grant_end)
    subscription_id = f"sub_{uuid4().hex}"
    customer_id = f"cus_{uuid4().hex}"
    period_end = grant_end + timedelta(days=365)
    mock_retrieve.return_value = {
        **_trialing_subscription(subscription_id, customer_id, grant_end),
        "status": "active",
        "current_period_end": int(period_end.timestamp()),
    }

    process_stripe_event(
        "invoice.paid",
        {
            "id": f"in_{uuid4().hex}",
            "object": "invoice",
            "customer": customer_id,
            "subscription": subscription_id,
            "amount_paid": 24000,
            "metadata": {"school_billing_attempt_id": str(attempt.id)},
        },
        event_id=f"evt_{uuid4().hex}",
        event_created=int(datetime.utcnow().timestamp()),
    )

    session.expire_all()
    assert not session.get(
        Subscription, invite_grant_id(test_school.wriveted_identifier)
    ).is_active
    assert session.get(Subscription, subscription_id).expiration == period_end


def _seed_paid_invoice_subscription(session, school, *, expiration: datetime):
    session.merge(Product(id=PRICE_ID, name="School"))
    session.merge(Product(id=INVOICE_PENDING_PRODUCT_ID, name="Invoice pending"))
    subscription_id = f"sub_{uuid4().hex}"
    session.add(
        Subscription(
            id=subscription_id,
            school_id=school.wriveted_identifier,
            type=SubscriptionType.SCHOOL,
            stripe_customer_id=f"cus_{uuid4().hex}",
            is_active=True,
            paid_at=datetime.utcnow() - timedelta(days=90),
            expiration=expiration,
            product_id=PRICE_ID,
            stripe_status="trialing",
            collection_method="send_invoice",
        )
    )
    school.state = SchoolState.ACTIVE
    session.commit()
    return subscription_id


def _open_cycle_invoice(session, subscription_id, *, due: datetime, amount_due=24000):
    return {
        "id": f"in_{uuid4().hex}",
        "object": "invoice",
        "customer": session.get(Subscription, subscription_id).stripe_customer_id,
        "status": "open",
        "collection_method": "send_invoice",
        "billing_reason": "subscription_cycle",
        "amount_due": amount_due,
        "due_date": int(due.timestamp()),
        "parent": {"subscription_details": {"subscription": subscription_id}},
    }


def test_post_trial_invoice_keeps_school_active_through_its_terms(
    session, test_school, monkeypatch
):
    monkeypatch.setattr(
        school_billing_module.settings, "INVOICE_PENDING_GRACE_DAYS", 14
    )
    now = datetime.utcnow().replace(microsecond=0)
    subscription_id = _seed_paid_invoice_subscription(
        session, test_school, expiration=now - timedelta(minutes=30)
    )
    due = now + timedelta(days=30)
    invoice = _open_cycle_invoice(session, subscription_id, due=due)

    process_stripe_event(
        "invoice.finalized",
        invoice,
        event_id=f"evt_{uuid4().hex}",
        event_created=int(now.timestamp()),
    )

    session.expire_all()
    grant = session.get(
        Subscription, invoice_pending_grant_id(test_school.wriveted_identifier)
    )
    assert grant.is_active
    assert grant.info["source"] == INVOICE_PENDING_GRANT_SOURCE
    assert grant.info["stripe_invoice_id"] == invoice["id"]
    assert grant.expiration == due + timedelta(days=14)
    assert session.get(School, test_school.id).state == SchoolState.ACTIVE


def test_voiding_the_renewal_invoice_retires_its_net_terms_grant(session, test_school):
    now = datetime.utcnow().replace(microsecond=0)
    subscription_id = _seed_paid_invoice_subscription(
        session, test_school, expiration=now - timedelta(minutes=30)
    )
    attempt = SchoolBillingAttempt(
        id=uuid4(),
        school_id=test_school.wriveted_identifier,
        method=SchoolBillingMethod.INVOICE,
        status=SchoolBillingAttemptStatus.PAID,
        client_idempotency_key=f"invoice-{uuid4().hex}",
        configured_price_id=PRICE_ID,
        stripe_subscription_id=subscription_id,
        stripe_invoice_id=f"in_{uuid4().hex}",
        expires_at=now - timedelta(days=60),
    )
    session.add(attempt)
    session.commit()
    invoice = _open_cycle_invoice(
        session, subscription_id, due=now + timedelta(days=30)
    )
    invoice["parent"]["subscription_details"]["metadata"] = {
        "school_billing_attempt_id": str(attempt.id)
    }
    process_stripe_event(
        "invoice.finalized",
        invoice,
        event_id=f"evt_{uuid4().hex}",
        event_created=int(now.timestamp()),
    )

    process_stripe_event(
        "invoice.voided",
        {**invoice, "status": "void"},
        event_id=f"evt_{uuid4().hex}",
        event_created=int((now + timedelta(minutes=1)).timestamp()),
    )

    session.expire_all()
    grant = session.get(
        Subscription, invoice_pending_grant_id(test_school.wriveted_identifier)
    )
    assert grant.is_active is False
    assert session.get(School, test_school.id).state == SchoolState.INACTIVE


@pytest.mark.parametrize(
    "case",
    [
        "already_paid",
        "zero_amount",
        "charge_automatically",
        "never_paid",
        "not_a_renewal",
    ],
)
def test_finalized_invoice_without_a_renewal_gap_grants_nothing(
    case, session, test_school
):
    now = datetime.utcnow().replace(microsecond=0)
    expiration = (
        now + timedelta(days=365)
        if case == "already_paid"
        else now - timedelta(hours=1)
    )
    subscription_id = _seed_paid_invoice_subscription(
        session, test_school, expiration=expiration
    )
    if case == "never_paid":
        session.get(Subscription, subscription_id).paid_at = None
        session.commit()
    invoice = _open_cycle_invoice(
        session,
        subscription_id,
        due=now + timedelta(days=30),
        amount_due=0 if case == "zero_amount" else 24000,
    )
    if case == "charge_automatically":
        invoice["collection_method"] = "charge_automatically"
    if case == "not_a_renewal":
        invoice["billing_reason"] = "subscription_update"

    process_stripe_event(
        "invoice.finalized",
        invoice,
        event_id=f"evt_{uuid4().hex}",
        event_created=int(now.timestamp()),
    )

    session.expire_all()
    assert (
        session.execute(
            select(Subscription).where(
                Subscription.id
                == invoice_pending_grant_id(test_school.wriveted_identifier)
            )
        ).scalar_one_or_none()
        is None
    )


def test_delayed_finalized_event_does_not_revive_a_voided_renewal_invoice(
    session, test_school, stripe_invoice_status
):
    now = datetime.utcnow().replace(microsecond=0)
    subscription_id = _seed_paid_invoice_subscription(
        session, test_school, expiration=now - timedelta(minutes=30)
    )
    test_school.state = SchoolState.INACTIVE
    session.commit()
    invoice = _open_cycle_invoice(
        session, subscription_id, due=now + timedelta(days=30)
    )
    stripe_invoice_status["value"] = "void"

    process_stripe_event(
        "invoice.finalized",
        invoice,
        event_id=f"evt_{uuid4().hex}",
        event_created=int(now.timestamp()),
    )

    session.expire_all()
    assert (
        session.get(
            Subscription, invoice_pending_grant_id(test_school.wriveted_identifier)
        )
        is None
    )
    assert session.get(School, test_school.id).state == SchoolState.INACTIVE


@pytest.mark.asyncio
@patch("app.services.school_billing.stripe")
async def test_replayed_checkout_repeats_the_trial_fixed_at_reservation(
    mock_stripe, async_session, monkeypatch
):
    """A retry must send Stripe the same parameters, even if the grant changed."""
    _configure_stripe(monkeypatch)
    school, grant_end = await _invited_school(
        async_session, grant_ends_in=timedelta(days=90)
    )
    _mock_checkout(mock_stripe)
    school_pk, school_wid = school.id, school.wriveted_identifier
    real_commit = async_session.commit
    commits = 0

    async def fail_final_commit_once():
        nonlocal commits
        commits += 1
        if commits == 3:
            await async_session.rollback()
            raise RuntimeError("simulated commit failure")
        await real_commit()

    monkeypatch.setattr(async_session, "commit", fail_final_commit_once)
    with pytest.raises(RuntimeError):
        await create_school_checkout_session(
            school, session=async_session, client_idempotency_key="trial-replay"
        )
    monkeypatch.setattr(async_session, "commit", real_commit)

    grant = await async_session.get(Subscription, invite_grant_id(school_wid))
    grant.is_active = False
    await async_session.commit()
    school = await async_session.get(School, school_pk)
    await create_school_checkout_session(
        school, session=async_session, client_idempotency_key="trial-replay"
    )

    first, replay = mock_stripe.checkout.Session.create.call_args_list
    assert first.kwargs == replay.kwargs
    assert replay.kwargs["subscription_data"]["trial_end"] == calendar.timegm(
        grant_end.utctimetuple()
    )


@pytest.mark.asyncio
@patch("app.services.school_billing.stripe")
async def test_trial_invoice_paid_during_create_keeps_the_attempt_paid(
    mock_stripe, async_session, monkeypatch
):
    """Stripe settles a trial's zero first invoice inside Subscription.create, so
    its webhook can mark the attempt paid before the request records it."""
    _configure_stripe(monkeypatch)
    school, _ = await _invited_school(async_session, grant_ends_in=timedelta(days=90))
    mock_stripe.Customer.create.return_value = Mock(id=f"cus_{uuid4().hex}")
    subscription_id = f"sub_{uuid4().hex}"

    def create_and_deliver_webhook(**kwargs):
        attempt_id = kwargs["metadata"]["school_billing_attempt_id"]
        from app.db.session import get_session_maker

        with get_session_maker().begin() as other:
            other.execute(
                SchoolBillingAttempt.__table__.update()
                .where(SchoolBillingAttempt.id == attempt_id)
                .values(status=SchoolBillingAttemptStatus.PAID.name)
            )
        return stripe.Subscription.construct_from(
            {
                "id": subscription_id,
                "object": "subscription",
                "status": "trialing",
                "latest_invoice": {"id": f"in_{uuid4().hex}"},
            },
            "sk_test",
        )

    mock_stripe.Subscription.create.side_effect = create_and_deliver_webhook

    result = await create_school_invoice_subscription(
        async_session, school, billing_email="bursar@school.example"
    )

    assert result.status == SchoolBillingAttemptStatus.PAID
    attempt = await async_session.get(SchoolBillingAttempt, result.attempt_id)
    await async_session.refresh(attempt)
    assert attempt.status == SchoolBillingAttemptStatus.PAID
    assert attempt.stripe_subscription_id == subscription_id
