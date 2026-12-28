"""Sponsorships earmarked for a purpose instead of a school.

A sponsor who has no school in mind pays straight away for a school's
subscription with a short purpose ("a school that needs it"). Until staff place
it, the Stripe subscription belongs to no school and only the sponsorship row
records it. Placing it creates the school's ``subscriptions`` row, after which
renewals and cancellations take the ordinary sponsored-subscription path.
"""

import asyncio
from datetime import datetime, timezone
from uuid import UUID

import stripe
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.config import get_settings
from app.models.billing_account import (
    BillingAccount,
    BillingAccountMember,
    SchoolSponsorship,
    SchoolSponsorshipStatus,
)
from app.models.school import School
from app.models.school_billing import SchoolBillingAttemptStatus, SchoolBillingMethod
from app.models.subscription import Subscription, SubscriptionType
from app.models.user import User
from app.schemas.school_billing import SchoolBillingStartResult
from app.services.billing_accounts import BillingProviderError, ensure_stripe_customer
from app.services.email_notification import EmailType, send_email_reliable_sync
from app.services.organisation_workspace import is_platform_staff
from app.services.school_access import lock_school_access_async
from app.services.school_billing_status import (
    recompute_school_access,
    select_price_id_for_country,
)
from app.services.school_emails import (
    render_sponsor_purpose_funded_html,
    render_sponsor_purpose_placed_html,
    render_sponsored_school_paid_html,
)
from app.services.stripe_client import configure_stripe
from app.services.stripe_fields import stripe_field
from app.services.workspace_errors import (
    WorkspaceConflict,
    WorkspaceInvalid,
    WorkspaceNotFound,
)

logger = get_logger()

PURPOSE_KIND = "sponsor_purpose"
LIVE_STRIPE_STATUSES = {"active", "past_due", "trialing"}


def _admin_url(path: str) -> str:
    return f"{get_settings().SCHOOL_ADMIN_URL.rstrip('/')}{path}"


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def purpose_price_id(sponsorship: SchoolSponsorship) -> str:
    try:
        return select_price_id_for_country(sponsorship.country_code)
    except ValueError as error:
        raise WorkspaceConflict(str(error)) from error


async def start_purpose_checkout(
    session: AsyncSession,
    account: BillingAccount,
    sponsorship: SchoolSponsorship,
) -> SchoolBillingStartResult:
    """A card checkout for an unplaced sponsorship.

    The Stripe idempotency key is the sponsorship, so repeated clicks within a
    checkout session's lifetime return the same session rather than a second
    payment.
    """
    settings = get_settings()
    if not settings.STRIPE_SECRET_KEY:
        raise WorkspaceConflict("Payments are not configured")
    if sponsorship.stripe_subscription_id is not None:
        raise WorkspaceConflict("This sponsorship is already paid for")
    configure_stripe()
    price_id = purpose_price_id(sponsorship)
    customer_id = await ensure_stripe_customer(session, account)
    metadata = {
        "kind": PURPOSE_KIND,
        "billing_account_id": str(account.id),
        "school_sponsorship_id": str(sponsorship.id),
    }
    return_url = _admin_url(
        f"/billing-accounts/{account.id}?sponsorship={sponsorship.id}&checkout="
    )
    try:
        checkout = await asyncio.to_thread(
            stripe.checkout.Session.create,
            mode="subscription",
            customer=customer_id,
            line_items=[{"price": price_id, "quantity": 1}],
            metadata=metadata,
            subscription_data={
                "metadata": metadata,
                "description": f"Huey Books sponsorship: {sponsorship.purpose}",
            },
            success_url=f"{return_url}success",
            cancel_url=f"{return_url}cancelled",
            allow_promotion_codes=True,
            idempotency_key=f"purpose-checkout:{sponsorship.id}",
        )
    except stripe.StripeError as error:
        logger.error(
            "Could not create a purpose sponsorship checkout",
            school_sponsorship_id=str(sponsorship.id),
            error=str(error),
        )
        raise BillingProviderError(str(error)) from error
    await session.commit()
    return SchoolBillingStartResult(
        attempt_id=sponsorship.id,
        method=SchoolBillingMethod.CARD,
        status=SchoolBillingAttemptStatus.CHECKOUT_OPEN,
        checkout_url=checkout.url,
    )


def _event_metadata(event_type: str, event_data: dict) -> dict:
    metadata = dict(event_data.get("metadata") or {})
    if event_type.startswith("invoice."):
        details = (event_data.get("parent") or {}).get("subscription_details") or {}
        metadata = {**(details.get("metadata") or {}), **metadata}
        for line in (event_data.get("lines") or {}).get("data") or []:
            metadata = {**(line.get("metadata") or {}), **metadata}
    return metadata


def _event_subscription_id(event_type: str, event_data: dict) -> str | None:
    if event_type.startswith("customer.subscription"):
        return event_data.get("id")
    value = event_data.get("subscription")
    if event_type.startswith("invoice.") and not value:
        details = (event_data.get("parent") or {}).get("subscription_details") or {}
        value = details.get("subscription")
    if isinstance(value, dict):
        return value.get("id")
    return value or None


def _invoice_period_end(event_data: dict) -> datetime | None:
    ends = [
        (line.get("period") or {}).get("end")
        for line in (event_data.get("lines") or {}).get("data") or []
    ]
    ends = [end for end in ends if isinstance(end, (int, float))]
    if not ends:
        return None
    return datetime.fromtimestamp(max(ends), tz=timezone.utc)


def _staff_and_sponsor_recipients(session, account: BillingAccount) -> list[str]:
    recipients = set(get_settings().STAFF_ALERT_EMAILS)
    if account.billing_email:
        recipients.add(account.billing_email)
    recipients.update(
        email
        for email in session.execute(
            select(User.email)
            .join(BillingAccountMember, BillingAccountMember.user_id == User.id)
            .where(BillingAccountMember.billing_account_id == account.id)
        ).scalars()
        if email
    )
    return sorted(recipients)


PAYABLE_AFTER_CLOSE = (
    SchoolSponsorshipStatus.OFFERED,
    SchoolSponsorshipStatus.EXPIRED,
    SchoolSponsorshipStatus.WITHDRAWN,
)
LIVE_SUBSCRIPTION_STATUSES = ("active", "trialing", "past_due")


def handle_purpose_sponsorship_event(
    session, event_type: str, event_data: dict
) -> bool:
    """Apply an event for an unplaced sponsorship; False if it is not one."""
    subscription_id = _event_subscription_id(event_type, event_data)
    metadata = _event_metadata(event_type, event_data)
    sponsorship_id = metadata.get("school_sponsorship_id")
    is_purpose = metadata.get("kind") == PURPOSE_KIND
    condition = None
    if is_purpose and sponsorship_id:
        try:
            condition = SchoolSponsorship.id == UUID(str(sponsorship_id))
        except ValueError:
            condition = None
    if condition is None and subscription_id:
        condition = SchoolSponsorship.stripe_subscription_id == subscription_id
    if condition is None:
        return False
    sponsorship = session.execute(
        select(SchoolSponsorship).where(condition).with_for_update()
    ).scalar_one_or_none()
    if sponsorship is None or sponsorship.school_id is not None:
        return False
    if sponsorship.purpose is None:
        return False

    if subscription_id and sponsorship.stripe_subscription_id is None:
        sponsorship.stripe_subscription_id = subscription_id
    elif subscription_id and sponsorship.stripe_subscription_id != subscription_id:
        logger.error(
            "A second subscription paid for one purpose sponsorship",
            school_sponsorship_id=str(sponsorship.id),
            subscription_id=subscription_id,
        )
        return True

    if event_type == "invoice.paid":
        period_end = _invoice_period_end(event_data)
        if period_end is not None and (
            sponsorship.paid_through is None or period_end > sponsorship.paid_through
        ):
            sponsorship.paid_through = period_end
        # Payment wins: a checkout left open while the sponsor withdrew, or past
        # the unpaid expiry, still has to reach staff to be placed.
        if sponsorship.status in PAYABLE_AFTER_CLOSE:
            sponsorship.status = SchoolSponsorshipStatus.ACCEPTED
            sponsorship.responded_at = datetime.now(timezone.utc)
            sponsorship.ended_at = None
            account = session.get(BillingAccount, sponsorship.billing_account_id)
            settings = get_settings()
            send_email_reliable_sync(
                db=session,
                email_data={
                    "from_email": settings.BROADCAST_FROM_EMAIL,
                    "from_name": "Huey Books",
                    "to_emails": _staff_and_sponsor_recipients(session, account),
                    "subject": f"Thank you: {account.display_name}'s Huey Books "
                    "sponsorship is paid",
                    "html_content": render_sponsor_purpose_funded_html(
                        account.display_name, sponsorship.purpose
                    ),
                },
                email_type=EmailType.TRANSACTIONAL,
            )
        logger.info(
            "Purpose sponsorship paid",
            school_sponsorship_id=str(sponsorship.id),
            subscription_id=subscription_id,
        )
    elif event_type == "customer.subscription.deleted":
        if sponsorship.status in (
            SchoolSponsorshipStatus.OFFERED,
            SchoolSponsorshipStatus.ACCEPTED,
        ):
            sponsorship.status = SchoolSponsorshipStatus.ENDED
            sponsorship.ended_at = datetime.now(timezone.utc)
    return True


async def list_unplaced(session: AsyncSession, actor: User) -> list[SchoolSponsorship]:
    if not is_platform_staff(actor):
        raise WorkspaceNotFound("Not found")
    return list(
        (
            await session.execute(
                select(SchoolSponsorship)
                .where(
                    SchoolSponsorship.school_id.is_(None),
                    SchoolSponsorship.status == SchoolSponsorshipStatus.ACCEPTED,
                )
                .order_by(SchoolSponsorship.responded_at)
            )
        ).scalars()
    )


async def place(
    session: AsyncSession, actor: User, sponsorship_id: UUID, school_uuid: UUID
) -> SchoolSponsorship:
    """Staff place a paid, unplaced sponsorship with a school."""
    from app.services.school_sponsorships import (
        ALREADY_COVERED,
        _email,
        _school_is_covered_by_others,
        _school_recipients,
        _sponsor_recipients,
    )

    if not is_platform_staff(actor):
        raise WorkspaceNotFound("Not found")
    school = (
        await session.execute(
            select(School).where(School.wriveted_identifier == school_uuid)
        )
    ).scalar_one_or_none()
    if school is None:
        raise WorkspaceNotFound("School not found")
    if getattr(school, "kind", "school") == "library":
        raise WorkspaceInvalid(
            "A library is covered by its organisation's subscription"
        )
    await lock_school_access_async(session, school.wriveted_identifier)
    sponsorship = (
        await session.execute(
            select(SchoolSponsorship)
            .where(SchoolSponsorship.id == sponsorship_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if sponsorship is None:
        raise WorkspaceNotFound("Sponsorship not found")
    if (
        sponsorship.school_id is not None
        or sponsorship.status != SchoolSponsorshipStatus.ACCEPTED
        or sponsorship.stripe_subscription_id is None
        or sponsorship.paid_through is None
    ):
        raise WorkspaceConflict("Only a paid, unplaced sponsorship can be placed")
    if await _school_is_covered_by_others(session, school, sponsorship.id):
        raise WorkspaceConflict(ALREADY_COVERED.split(".")[0])
    account = await session.get(BillingAccount, sponsorship.billing_account_id)

    configure_stripe()
    subscription_id = sponsorship.stripe_subscription_id
    try:
        remote = await asyncio.to_thread(
            stripe.Subscription.modify,
            subscription_id,
            metadata={"wriveted_school_id": str(school.wriveted_identifier)},
            description=f"Huey Books for {school.name}",
        )
    except stripe.StripeError as error:
        logger.error(
            "Could not place a purpose sponsorship in Stripe",
            school_sponsorship_id=str(sponsorship.id),
            error=str(error),
        )
        raise BillingProviderError(str(error)) from error
    items = (stripe_field(remote, "items") or {}).get("data") or []
    price_id = (
        (items[0].get("price") or {}).get("id") if items else None
    ) or purpose_price_id(sponsorship)
    stripe_status = stripe_field(remote, "status")
    if stripe_status not in LIVE_SUBSCRIPTION_STATUSES:
        raise WorkspaceConflict(
            "This sponsorship's Stripe subscription is no longer live"
        )

    sponsorship.school_id = school.wriveted_identifier
    session.add(
        Subscription(
            id=subscription_id,
            type=SubscriptionType.SCHOOL,
            product_id=price_id,
            stripe_customer_id=account.stripe_customer_id or "",
            school_id=school.wriveted_identifier,
            billing_account_id=account.id,
            school_sponsorship_id=sponsorship.id,
            is_active=stripe_status in LIVE_STRIPE_STATUSES,
            expiration=_naive_utc(sponsorship.paid_through),
            paid_at=_naive_utc(sponsorship.responded_at or datetime.now(timezone.utc)),
            stripe_status=stripe_status,
            collection_method=stripe_field(remote, "collection_method"),
        )
    )
    await session.flush()
    await recompute_school_access(session, school)
    paid_until = sponsorship.paid_through.date().isoformat()
    await _email(
        session,
        await _school_recipients(session, school),
        f"{account.display_name} is paying for {school.name} on Huey Books",
        render_sponsored_school_paid_html(
            school.name, account.display_name, paid_until
        ),
    )
    await _email(
        session,
        await _sponsor_recipients(session, account),
        f"Your Huey Books sponsorship now supports {school.name}",
        render_sponsor_purpose_placed_html(
            school.name, sponsorship.purpose, paid_until
        ),
    )
    await session.commit()
    logger.info(
        "Purpose sponsorship placed",
        school_sponsorship_id=str(sponsorship.id),
        wriveted_school_id=str(school.wriveted_identifier),
    )
    return sponsorship


__all__ = [
    "handle_purpose_sponsorship_event",
    "list_unplaced",
    "place",
    "start_purpose_checkout",
]
