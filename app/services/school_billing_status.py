from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.billing_account import (
    BillingAccount,
    SchoolSponsorship,
    SchoolSponsorshipStatus,
)
from app.models.school import School, SchoolState
from app.models.school_billing import (
    OPEN_COLLECTIBLE_ATTEMPT_STATUSES,
    SchoolBillingAttempt,
    SchoolBillingAttemptStatus,
)
from app.models.subscription import Subscription
from app.schemas.school_billing import (
    PaidSchoolSubscription,
    SchoolBillingAttemptBrief,
    SchoolBillingCapabilities,
    SchoolBillingEntitlement,
    SchoolBillingOffer,
    SchoolBillingPayer,
    SchoolBillingStatus,
)
from app.services.school_access import (
    COMP_GRANT_SOURCES,
    INVOICE_PENDING_GRANT_SOURCE,
    NON_BLOCKING_COMP_SOURCES,
    subscription_blocks_new_billing,
)
from app.services.stripe_price_cache import (
    StripePriceInfo,
    get_price_info,
    get_price_info_sync,
)

PAID_ENTITLEMENT_SOURCE = "paid_subscription"
LEGACY_ENTITLEMENT_SOURCE = "legacy_subscription"
INVOICE_PREPARATION_FAILURE_MESSAGE = (
    "Stripe could not finish preparing this invoice; our team has been notified"
)
# Stripe Checkout rejects a trial_end less than 48 hours away. The margin covers
# the gap between computing the date here and Stripe receiving the request.
MIN_TRIAL_LEAD = timedelta(hours=48, minutes=15)
# Stripe's longest allowed trial.
MAX_TRIAL_LENGTH = timedelta(days=730)


def free_access_trial_end(
    subscriptions: list[Subscription], now: datetime
) -> datetime | None:
    """When a subscription started now should first charge, if not immediately.

    A school still inside free access (an invite, staff or contribution grant)
    that subscribes keeps that time free: the Stripe subscription starts with a
    trial ending when the grant does, so the paid year follows the free months
    instead of overlapping them. A grant ending under 48 hours away means
    paying now; one beyond Stripe's longest trial is capped to it.
    """
    grant_end = max(
        (
            subscription.expiration
            for subscription in subscriptions
            if subscription.is_active
            and subscription.expiration is not None
            and subscription.expiration > now
            and (subscription.info or {}).get("source") in NON_BLOCKING_COMP_SOURCES
        ),
        default=None,
    )
    if grant_end is None or grant_end < now + MIN_TRIAL_LEAD:
        return None
    return min(grant_end, now + MAX_TRIAL_LENGTH)


async def resolve_free_access_trial_end(
    session: AsyncSession, school: School
) -> datetime | None:
    subscriptions = list(
        (
            await session.execute(
                select(Subscription).where(
                    Subscription.school_id == school.wriveted_identifier
                )
            )
        ).scalars()
    )
    return free_access_trial_end(subscriptions, datetime.utcnow())


def select_price_id_for_country(country_code: str | None) -> str:
    settings = get_settings()
    if not settings.STRIPE_SCHOOL_PRICE_IDS:
        raise ValueError("STRIPE_SCHOOL_PRICE_IDS is not configured")
    return (
        settings.STRIPE_SCHOOL_PRICE_IDS_BY_COUNTRY.get(country_code)
        or settings.STRIPE_SCHOOL_PRICE_IDS[0]
    )


def select_school_price_id(school: School) -> str:
    return select_price_id_for_country(school.country_code)


def _build_offer(price_id: str, price_info: StripePriceInfo) -> SchoolBillingOffer:
    settings = get_settings()
    return SchoolBillingOffer(
        price_id=price_id,
        unit_amount=price_info.unit_amount,
        currency=price_info.currency,
        interval=price_info.interval,
        interval_count=price_info.interval_count,
        invoice_days_until_due=settings.INVOICE_DAYS_UNTIL_DUE,
    )


@dataclass
class _PayerFacts:
    """Who pays, loaded beside the school's billing rows."""

    school_account: BillingAccount | None = None
    sponsors: dict[UUID, BillingAccount] = field(default_factory=dict)
    pending_offers: int = 0


def _latest_attempt_stmt(school: School):
    return (
        select(SchoolBillingAttempt)
        .where(SchoolBillingAttempt.school_id == school.wriveted_identifier)
        .order_by(SchoolBillingAttempt.created_at.desc())
        .limit(1)
    )


def _subscriptions_stmt(school: School):
    return select(Subscription).where(
        Subscription.school_id == school.wriveted_identifier
    )


def _school_account_stmt(school: School):
    return select(BillingAccount).where(
        BillingAccount.school_id == school.wriveted_identifier
    )


def _sponsor_accounts_stmt(account_ids: set[UUID]):
    return select(BillingAccount).where(BillingAccount.id.in_(account_ids))


def _pending_offers_stmt(school: School, now: datetime):
    return select(func.count()).where(
        SchoolSponsorship.school_id == school.wriveted_identifier,
        SchoolSponsorship.status == SchoolSponsorshipStatus.OFFERED,
        SchoolSponsorship.expires_at > now.replace(tzinfo=timezone.utc),
    )


def _other_payer_ids(
    school_account: BillingAccount | None,
    latest_attempt: SchoolBillingAttempt | None,
    subscriptions: list[Subscription],
) -> set[UUID]:
    own = school_account.id if school_account is not None else None
    candidates = {subscription.billing_account_id for subscription in subscriptions}
    if latest_attempt is not None:
        candidates.add(latest_attempt.billing_account_id)
    return {account_id for account_id in candidates if account_id not in (None, own)}


async def resolve_school_billing_status(
    session: AsyncSession, school: School
) -> SchoolBillingStatus:
    latest_attempt = (
        (await session.execute(_latest_attempt_stmt(school))).scalars().first()
    )
    subscriptions = list((await session.execute(_subscriptions_stmt(school))).scalars())
    facts = _PayerFacts(
        school_account=(
            await session.execute(_school_account_stmt(school))
        ).scalar_one_or_none()
    )
    sponsor_ids = _other_payer_ids(facts.school_account, latest_attempt, subscriptions)
    if sponsor_ids:
        facts.sponsors = {
            account.id: account
            for account in (
                await session.execute(_sponsor_accounts_stmt(sponsor_ids))
            ).scalars()
        }
    facts.pending_offers = (
        await session.execute(_pending_offers_stmt(school, datetime.utcnow()))
    ).scalar_one()
    offer = None
    if get_settings().STRIPE_SCHOOL_PRICE_IDS:
        price_id = select_school_price_id(school)
        offer = _build_offer(price_id, await get_price_info(price_id))
    return _build_school_billing_status(
        school, latest_attempt, subscriptions, facts, offer
    )


def resolve_school_billing_status_sync(
    session: Session, school: School
) -> SchoolBillingStatus:
    latest_attempt = session.execute(_latest_attempt_stmt(school)).scalars().first()
    subscriptions = list(session.execute(_subscriptions_stmt(school)).scalars())
    facts = _PayerFacts(
        school_account=session.execute(
            _school_account_stmt(school)
        ).scalar_one_or_none()
    )
    sponsor_ids = _other_payer_ids(facts.school_account, latest_attempt, subscriptions)
    if sponsor_ids:
        facts.sponsors = {
            account.id: account
            for account in session.execute(
                _sponsor_accounts_stmt(sponsor_ids)
            ).scalars()
        }
    facts.pending_offers = session.execute(
        _pending_offers_stmt(school, datetime.utcnow())
    ).scalar_one()
    offer = None
    if get_settings().STRIPE_SCHOOL_PRICE_IDS:
        price_id = select_school_price_id(school)
        offer = _build_offer(price_id, get_price_info_sync(price_id))
    return _build_school_billing_status(
        school, latest_attempt, subscriptions, facts, offer
    )


def _build_school_billing_status(
    school: School,
    latest_attempt: SchoolBillingAttempt | None,
    subscriptions: list[Subscription],
    facts: _PayerFacts,
    offer: SchoolBillingOffer | None,
) -> SchoolBillingStatus:
    now = datetime.utcnow()
    own_account_id = (
        facts.school_account.id if facts.school_account is not None else None
    )
    latest_attempt_by_other_payer = latest_attempt is not None and (
        latest_attempt.billing_account_id not in (None, own_account_id)
    )
    entitlement, paid_subscription = _resolve_entitlement(subscriptions, now)
    has_legacy_blocking_obligation = any(
        subscription_blocks_new_billing(subscription, now=now)
        for subscription in subscriptions
    )

    latest_attempt_is_stale = (
        latest_attempt is not None
        and latest_attempt.status in OPEN_COLLECTIBLE_ATTEMPT_STATUSES
        and latest_attempt.expires_at is not None
        and latest_attempt.expires_at <= now
    )
    current_attempt = (
        SchoolBillingAttemptBrief(
            id=latest_attempt.id,
            method=latest_attempt.method,
            status=(
                SchoolBillingAttemptStatus.EXPIRED
                if latest_attempt_is_stale
                and latest_attempt.status != SchoolBillingAttemptStatus.CREATING
                else latest_attempt.status
            ),
            # Another payer's links and contact details are theirs, not the
            # school's: the URLs open the payer's own Stripe customer.
            **(
                {}
                if latest_attempt_by_other_payer
                else {
                    "checkout_url": latest_attempt.checkout_url,
                    "hosted_invoice_url": latest_attempt.hosted_invoice_url,
                    "billing_email": latest_attempt.billing_email,
                    "billing_name": latest_attempt.billing_name,
                    "purchase_order_number": latest_attempt.purchase_order_number,
                }
            ),
            paid_by_sponsor=latest_attempt_by_other_payer,
            expires_at=latest_attempt.expires_at,
            failure_reason=(
                INVOICE_PREPARATION_FAILURE_MESSAGE
                if latest_attempt.failure_reason
                else None
            ),
        )
        if latest_attempt is not None
        else None
    )
    paid_subscription_dto = (
        PaidSchoolSubscription(
            id=paid_subscription.id,
            stripe_status=paid_subscription.stripe_status,
            expires_at=paid_subscription.expiration,
        )
        if paid_subscription is not None
        else None
    )
    has_open_attempt = (
        latest_attempt is not None
        and latest_attempt.status in OPEN_COLLECTIBLE_ATTEMPT_STATUSES
        and (
            latest_attempt.status == SchoolBillingAttemptStatus.CREATING
            or not latest_attempt_is_stale
        )
    )
    can_start = (
        offer is not None
        and paid_subscription is None
        and not has_open_attempt
        and not has_legacy_blocking_obligation
    )
    if paid_subscription is not None:
        blocking_reason = "paid_subscription"
    elif (
        latest_attempt is not None
        and latest_attempt.status == SchoolBillingAttemptStatus.CREATING
        and latest_attempt_is_stale
    ):
        blocking_reason = "attempt_requires_review"
    elif has_open_attempt and latest_attempt_by_other_payer:
        blocking_reason = "sponsor_attempt_in_progress"
    elif has_open_attempt:
        blocking_reason = "attempt_in_progress"
    elif has_legacy_blocking_obligation:
        blocking_reason = "legacy_obligation"
    elif offer is None:
        blocking_reason = "billing_not_configured"
    else:
        blocking_reason = None
    if offer is not None and can_start:
        offer = offer.model_copy(
            update={"trial_ends_at": free_access_trial_end(subscriptions, now)}
        )
    school_customer_id = (
        facts.school_account.stripe_customer_id
        if facts.school_account is not None
        else None
    )
    payer = None
    if paid_subscription is not None:
        sponsor = facts.sponsors.get(paid_subscription.billing_account_id)
        payer = (
            SchoolBillingPayer(
                kind="sponsor",
                display_name=sponsor.display_name,
                sponsorship_id=paid_subscription.school_sponsorship_id,
            )
            if sponsor is not None
            else SchoolBillingPayer(kind="school")
        )
    settings = get_settings()
    return SchoolBillingStatus(
        entitlement=entitlement,
        current_attempt=current_attempt,
        paid_subscription=paid_subscription_dto,
        capabilities=SchoolBillingCapabilities(
            card=can_start,
            invoice=can_start,
            manage=paid_subscription is not None
            and school_customer_id is not None
            and paid_subscription.stripe_customer_id == school_customer_id,
            blocking_reason=blocking_reason,
        ),
        invoice_first=school.country_code in settings.INVOICE_FIRST_COUNTRY_CODES,
        offer=offer,
        payer=payer,
        pending_sponsorship_offers=facts.pending_offers,
    )


def select_paid_subscription(
    subscriptions: list[Subscription], now: datetime
) -> Subscription | None:
    paid_subscriptions = [
        subscription
        for subscription in subscriptions
        if subscription.is_active
        and subscription.stripe_customer_id
        and subscription.paid_at is not None
        and subscription.expiration > now
    ]
    return max(
        paid_subscriptions,
        key=lambda subscription: subscription.expiration,
        default=None,
    )


def _resolve_entitlement(
    subscriptions: list[Subscription], now: datetime
) -> tuple[SchoolBillingEntitlement, Subscription | None]:
    paid_subscription = select_paid_subscription(subscriptions, now)
    live_grants = [
        subscription
        for subscription in subscriptions
        if subscription.is_active
        and subscription.expiration > now
        and (subscription.info or {}).get("source") in COMP_GRANT_SOURCES
    ]
    invoice_pending = max(
        (
            grant
            for grant in live_grants
            if (grant.info or {}).get("source") == INVOICE_PENDING_GRANT_SOURCE
        ),
        key=lambda grant: grant.expiration,
        default=None,
    )
    ordinary_grant = max(
        (
            grant
            for grant in live_grants
            if (grant.info or {}).get("source") != INVOICE_PENDING_GRANT_SOURCE
        ),
        key=lambda grant: grant.expiration,
        default=None,
    )
    legacy_subscription = max(
        (
            subscription
            for subscription in subscriptions
            if subscription.is_active
            and subscription.stripe_customer_id
            and subscription.paid_at is None
            and subscription.latest_checkout_session_id is not None
            and subscription.expiration > now
        ),
        key=lambda subscription: subscription.expiration,
        default=None,
    )
    if paid_subscription is not None:
        entitlement = SchoolBillingEntitlement(
            active=True,
            source=PAID_ENTITLEMENT_SOURCE,
            expires_at=paid_subscription.expiration,
        )
    elif invoice_pending is not None:
        entitlement = SchoolBillingEntitlement(
            active=True,
            source=INVOICE_PENDING_GRANT_SOURCE,
            expires_at=invoice_pending.expiration,
        )
    elif ordinary_grant is not None:
        entitlement = SchoolBillingEntitlement(
            active=True,
            source=(ordinary_grant.info or {}).get("source"),
            expires_at=ordinary_grant.expiration,
        )
    elif legacy_subscription is not None:
        entitlement = SchoolBillingEntitlement(
            active=True,
            source=LEGACY_ENTITLEMENT_SOURCE,
            expires_at=legacy_subscription.expiration,
        )
    else:
        entitlement = SchoolBillingEntitlement(active=False)
    return entitlement, paid_subscription


async def recompute_school_access(session: AsyncSession, school: School) -> bool:
    subscriptions = list(
        (
            await session.execute(
                select(Subscription).where(
                    Subscription.school_id == school.wriveted_identifier
                )
            )
        ).scalars()
    )
    entitlement, _ = _resolve_entitlement(subscriptions, datetime.utcnow())
    desired_state = SchoolState.ACTIVE if entitlement.active else SchoolState.INACTIVE
    changed = school.state != desired_state
    if changed:
        school.state = desired_state
        session.add(school)
        await session.flush()
    return changed


def current_entitlement_sync(
    session: Session, school: School
) -> SchoolBillingEntitlement:
    """What, if anything, currently entitles ``school`` to access."""
    subscriptions = list(
        session.execute(
            select(Subscription).where(
                Subscription.school_id == school.wriveted_identifier
            )
        ).scalars()
    )
    entitlement, _ = _resolve_entitlement(subscriptions, datetime.utcnow())
    return entitlement


def recompute_school_access_sync(session: Session, school: School) -> bool:
    subscriptions = list(
        session.execute(
            select(Subscription).where(
                Subscription.school_id == school.wriveted_identifier
            )
        ).scalars()
    )
    entitlement, _ = _resolve_entitlement(subscriptions, datetime.utcnow())
    desired_state = SchoolState.ACTIVE if entitlement.active else SchoolState.INACTIVE
    changed = school.state != desired_state
    if changed:
        school.state = desired_state
        session.add(school)
        session.flush()
    return changed
