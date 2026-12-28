"""Sponsorships: a billing account paying for a school it does not own.

See docs/billing-accounts-and-sponsorship.md. A sponsor pays as soon as it
chooses a school; the school is told when the payment lands and can say no
thanks, which stops renewal. Payment reuses the school's billing attempts, so
the beneficiary's access, price and webhook handling are those of any school
subscription; only the payer differs.
"""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.config import get_settings
from app.models.billing_account import (
    OPEN_SPONSORSHIP_STATUSES,
    BillingAccount,
    BillingAccountOwnerKind,
    SchoolSponsorship,
    SchoolSponsorshipStatus,
)
from app.models.school import School
from app.models.school_billing import (
    OPEN_COLLECTIBLE_ATTEMPT_STATUSES,
    SchoolBillingAttempt,
    SchoolBillingAttemptStatus,
)
from app.models.subscription import Subscription
from app.models.user import User
from app.repositories.billing_account_repository import (
    billing_account_repository,
    school_sponsorship_repository,
)
from app.repositories.school_repository import school_repository
from app.schemas.billing_account import SponsorshipAttemptBrief, SponsorshipOut
from app.schemas.school_billing import SchoolBillingStartResult
import stripe

from app.services.billing_accounts import (
    BillingProviderError,
    manages_school_billing,
    resolve_account,
)
from app.services.email_notification import EmailType, send_email_reliable
from app.services import sponsor_purposes
from app.services.school_access import lock_school_access_async
from app.services.school_billing import (
    SchoolBillingConflictError,
    create_school_checkout_session,
    create_school_invoice_subscription,
)
from app.services.school_billing_status import select_school_price_id
from app.services.school_emails import (
    render_sponsorship_declined_after_payment_html,
    render_sponsorship_response_html,
    render_sponsorship_withdrawn_html,
)
from app.services.stripe_client import configure_stripe
from app.services.stripe_price_cache import get_price_info
from app.services.workspace_errors import (
    WorkspaceConflict,
    WorkspaceInvalid,
    WorkspaceNotFound,
)

logger = get_logger()

OFFER_VALID_FOR = timedelta(days=30)
MAX_UNPAID_SPONSORSHIPS_PER_ACCOUNT = 20
MAX_PENDING_OFFERS_PER_SCHOOL = 10
UNPAID_INVOICE_STATUSES = (
    SchoolBillingAttemptStatus.VOIDED,
    SchoolBillingAttemptStatus.UNCOLLECTIBLE,
)
SPONSORSHIP_NOT_FOUND = "Sponsorship not found"
ALREADY_COVERED = (
    "This school is already paid for. Sponsor a purpose instead and Huey Books "
    "will place it with a school that needs it."
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _effective_status(sponsorship: SchoolSponsorship, now: datetime) -> str:
    if (
        sponsorship.status == SchoolSponsorshipStatus.OFFERED
        and sponsorship.expires_at <= now
    ):
        return SchoolSponsorshipStatus.EXPIRED.value
    return SchoolSponsorshipStatus(sponsorship.status).value


def _paying_state(
    subscriptions: list[Subscription], now: datetime
) -> tuple[str, datetime | None]:
    naive_now = _naive_utc(now)
    paying = [
        subscription
        for subscription in subscriptions
        if subscription.is_active
        and subscription.paid_at is not None
        and subscription.expiration > naive_now
    ]
    if paying:
        return "paying", max(subscription.expiration for subscription in paying)
    if subscriptions:
        return "lapsed", None
    return "not_started", None


async def _has_live_subscription(
    session: AsyncSession, sponsorship: SchoolSponsorship
) -> bool:
    """A subscription stays live through an unpaid renewal, after its paid-through
    date has passed, so paid-through alone cannot say it is safe to close."""
    return any(
        subscription.is_active
        for subscription in await school_sponsorship_repository.subscriptions_for(
            session, [sponsorship.id]
        )
    )


async def _has_open_attempt(
    session: AsyncSession, sponsorship: SchoolSponsorship
) -> bool:
    return any(
        attempt.status in OPEN_COLLECTIBLE_ATTEMPT_STATUSES
        and (
            attempt.status == SchoolBillingAttemptStatus.CREATING
            or attempt.expires_at is None
            or attempt.expires_at > datetime.utcnow()
        )
        for attempt in await school_sponsorship_repository.attempts_for(
            session, sponsorship.id
        )
    )


async def _school_is_covered_by_others(
    session: AsyncSession, school: School, sponsorship_id: UUID | None
) -> bool:
    """Another sponsor's accepted sponsorship, or a paid subscription the school
    did not get through this sponsorship, already covers it."""
    accepted = await school_sponsorship_repository.get_accepted_for_school(
        session, school.wriveted_identifier
    )
    if accepted is not None and accepted.id != sponsorship_id:
        return True
    paid = (
        await session.execute(
            select(Subscription.id).where(
                Subscription.school_id == school.wriveted_identifier,
                Subscription.is_active.is_(True),
                Subscription.paid_at.is_not(None),
                Subscription.expiration > datetime.utcnow(),
                (
                    Subscription.school_sponsorship_id.is_(None)
                    if sponsorship_id is None
                    else Subscription.school_sponsorship_id.is_distinct_from(
                        sponsorship_id
                    )
                ),
            )
        )
    ).first()
    return paid is not None


async def _views(
    session: AsyncSession,
    rows: list[tuple[SchoolSponsorship, School | None, BillingAccount]],
    *,
    for_sponsor: bool,
) -> list[SponsorshipOut]:
    now = _now()
    subscriptions = await school_sponsorship_repository.subscriptions_for(
        session, [sponsorship.id for sponsorship, _, _ in rows]
    )
    all_attempts = (
        await school_sponsorship_repository.attempts_for_many(
            session, [sponsorship.id for sponsorship, _, _ in rows]
        )
        if for_sponsor
        else []
    )
    views = []
    for sponsorship, school, account in rows:
        paying, paid_through = _paying_state(
            [s for s in subscriptions if s.school_sponsorship_id == sponsorship.id],
            now,
        )
        if school is None and sponsorship.paid_through is not None:
            # An unplaced sponsorship has no subscriptions row yet.
            paid_through = sponsorship.paid_through
            paying = "paying" if paid_through > now else "lapsed"
        attempts = [
            attempt
            for attempt in all_attempts
            if attempt.school_sponsorship_id == sponsorship.id
        ]
        latest = attempts[0] if attempts else None
        views.append(
            SponsorshipOut(
                id=sponsorship.id,
                status=_effective_status(sponsorship, now),
                paying=paying,
                paid_through=paid_through,
                school_id=school.wriveted_identifier if school else None,
                school_name=school.name if school else None,
                purpose=sponsorship.purpose,
                billing_account_id=account.id,
                sponsor_name=account.display_name,
                message=sponsorship.message,
                offered_at=sponsorship.offered_at,
                expires_at=sponsorship.expires_at,
                responded_at=sponsorship.responded_at,
                ended_at=sponsorship.ended_at,
                # A purpose has no school to invoice against until staff place it.
                invoice_available=sponsorship.school_id is not None
                and not any(
                    attempt.status in UNPAID_INVOICE_STATUSES for attempt in attempts
                ),
                latest_attempt=(
                    SponsorshipAttemptBrief(
                        id=latest.id,
                        method=latest.method,
                        status=latest.status,
                        checkout_url=latest.checkout_url,
                        hosted_invoice_url=latest.hosted_invoice_url,
                        expires_at=latest.expires_at,
                    )
                    if latest is not None
                    else None
                ),
            )
        )
    return views


async def _school_by_uuid(session: AsyncSession, school_uuid: UUID) -> School | None:
    return (
        await session.execute(
            select(School).where(School.wriveted_identifier == school_uuid)
        )
    ).scalar_one_or_none()


async def _school_for_billing(
    session: AsyncSession, actor: User, school_uuid: UUID
) -> School:
    school = await _school_by_uuid(session, school_uuid)
    if school is None or not manages_school_billing(actor, school):
        raise WorkspaceNotFound("School not found")
    return school


async def _sponsorship_of_account(
    session: AsyncSession, account: BillingAccount, sponsorship_id: UUID
) -> SchoolSponsorship:
    sponsorship = await school_sponsorship_repository.get(session, sponsorship_id)
    if sponsorship is None or sponsorship.billing_account_id != account.id:
        raise WorkspaceNotFound(SPONSORSHIP_NOT_FOUND)
    return sponsorship


async def _ensure_same_currency(
    session: AsyncSession, account: BillingAccount, school: School
) -> None:
    """A Stripe customer cannot hold live subscriptions in two currencies."""
    if not account.stripe_customer_id:
        return
    try:
        offer_price = select_school_price_id(school)
    except ValueError as error:
        raise WorkspaceConflict(str(error)) from error
    live_prices = await school_sponsorship_repository.active_customer_price_ids(
        session, account.stripe_customer_id, datetime.utcnow()
    )
    if not live_prices:
        return
    offer_currency = (await get_price_info(offer_price)).currency.lower()
    for price_id in live_prices - {offer_price}:
        if (await get_price_info(price_id)).currency.lower() != offer_currency:
            raise WorkspaceInvalid(
                "This school is priced in a different currency from the schools "
                "this account already pays for. Use a separate billing account."
            )


def _admin_url(path: str) -> str:
    return f"{get_settings().SCHOOL_ADMIN_URL.rstrip('/')}{path}"


async def _email(session: AsyncSession, to: list[str], subject: str, html: str):
    if not to:
        return
    settings = get_settings()
    await send_email_reliable(
        db=session,
        email_data={
            "from_email": settings.BROADCAST_FROM_EMAIL,
            "from_name": "Huey Books",
            "to_emails": to,
            "subject": subject,
            "html_content": html,
        },
        email_type=EmailType.TRANSACTIONAL,
    )


async def _school_recipients(session: AsyncSession, school: School) -> list[str]:
    recipients = set(await school_repository.aadmin_emails(session, school.id))
    contact = ((school.info or {}).get("onboarding") or {}).get("contact_email")
    if contact:
        recipients.add(contact)
    return sorted(recipients)


async def _sponsor_recipients(
    session: AsyncSession, account: BillingAccount
) -> list[str]:
    recipients: set[str] = set()
    if account.billing_email:
        recipients.add(account.billing_email)
    if account.owner_kind == BillingAccountOwnerKind.SCHOOL:
        school = await _school_by_uuid(session, account.school_id)
        if school is not None:
            recipients.update(await _school_recipients(session, school))
    else:
        recipients.update(
            user.email
            for _, user in await billing_account_repository.list_members(
                session, account.id
            )
            if user.email
        )
    return sorted(recipients)


async def offer(
    session: AsyncSession,
    actor: User,
    account_id: UUID,
    *,
    school_uuid: UUID | None,
    message: str | None,
    purpose: str | None = None,
    country_code: str | None = None,
) -> SponsorshipOut:
    account = await resolve_account(session, actor, account_id)
    if school_uuid is None:
        return await _start_purpose(
            session, actor, account, purpose, country_code, message
        )
    school = await _school_by_uuid(session, school_uuid)
    if school is None:
        raise WorkspaceNotFound("School not found")
    if account.school_id == school.wriveted_identifier:
        raise WorkspaceInvalid(
            "A school pays for itself from its own billing page, not as a sponsor"
        )
    if getattr(school, "kind", "school") == "library":
        raise WorkspaceInvalid(
            "A library is covered by its organisation's subscription"
        )
    await _ensure_same_currency(session, account, school)

    now = _now()
    await lock_school_access_async(session, school.wriveted_identifier)
    await school_sponsorship_repository.expire_stale_offers(
        session, now, school_uuid=school.wriveted_identifier
    )
    await school_sponsorship_repository.expire_stale_offers(
        session, now, account_id=account.id
    )
    existing = await school_sponsorship_repository.get_open(
        session, account.id, school.wriveted_identifier
    )
    if existing is None:
        if await _school_is_covered_by_others(session, school, None):
            raise WorkspaceConflict(ALREADY_COVERED)
        if (
            await school_sponsorship_repository.count_unpaid_for_account(
                session, account.id
            )
            >= MAX_UNPAID_SPONSORSHIPS_PER_ACCOUNT
        ):
            raise WorkspaceConflict(
                "This account has too many unpaid sponsorships; pay for or "
                "withdraw some first"
            )
        if (
            await school_sponsorship_repository.count_offered_for_school(
                session, school.wriveted_identifier
            )
            >= MAX_PENDING_OFFERS_PER_SCHOOL
        ):
            raise WorkspaceConflict(
                "This school has too many pending offers; try again later"
            )
        existing = SchoolSponsorship(
            billing_account_id=account.id,
            school_id=school.wriveted_identifier,
            status=SchoolSponsorshipStatus.OFFERED,
            message=(message or "").strip() or None,
            offered_by=actor.id,
            offered_at=now,
            expires_at=now + OFFER_VALID_FOR,
        )
        # The school hears about it when the payment lands, not before.
        await school_sponsorship_repository.add(session, existing)
        logger.info(
            "School sponsorship started",
            school_sponsorship_id=str(existing.id),
            billing_account_id=str(account.id),
            wriveted_school_id=str(school.wriveted_identifier),
        )
    await session.commit()
    return (await _views(session, [(existing, school, account)], for_sponsor=True))[0]


async def _start_purpose(
    session: AsyncSession,
    actor: User,
    account: BillingAccount,
    purpose: str | None,
    country_code: str | None,
    message: str | None,
) -> SponsorshipOut:
    purpose = (purpose or "").strip()
    if not purpose:
        raise WorkspaceInvalid(
            "Choose a school or describe what the sponsorship is for"
        )
    await billing_account_repository.get(session, account.id, for_update=True)
    if (
        await school_sponsorship_repository.count_unpaid_for_account(
            session, account.id
        )
        >= MAX_UNPAID_SPONSORSHIPS_PER_ACCOUNT
    ):
        raise WorkspaceConflict(
            "This account has too many unpaid sponsorships; pay for or "
            "withdraw some first"
        )
    now = _now()
    sponsorship = SchoolSponsorship(
        billing_account_id=account.id,
        school_id=None,
        purpose=purpose,
        country_code=(country_code or "").upper() or None,
        status=SchoolSponsorshipStatus.OFFERED,
        message=(message or "").strip() or None,
        offered_by=actor.id,
        offered_at=now,
        expires_at=now + OFFER_VALID_FOR,
    )
    await school_sponsorship_repository.add(session, sponsorship)
    await session.commit()
    logger.info(
        "Purpose sponsorship started",
        school_sponsorship_id=str(sponsorship.id),
        billing_account_id=str(account.id),
    )
    return (await _views(session, [(sponsorship, None, account)], for_sponsor=True))[0]


async def list_for_account(
    session: AsyncSession,
    actor: User,
    account_id: UUID,
    *,
    status: SchoolSponsorshipStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[SponsorshipOut]:
    account = await resolve_account(session, actor, account_id)
    rows = await school_sponsorship_repository.list_for_account(
        session, account.id, status=status, limit=limit, offset=offset
    )
    return await _views(
        session,
        [(sponsorship, school, account) for sponsorship, school in rows],
        for_sponsor=True,
    )


async def list_for_school(
    session: AsyncSession, actor: User, school_uuid: UUID
) -> list[SponsorshipOut]:
    school = await _school_for_billing(session, actor, school_uuid)
    rows = await school_sponsorship_repository.list_for_school(
        session, school.wriveted_identifier
    )
    return await _views(
        session,
        [(sponsorship, school, account) for sponsorship, account in rows],
        for_sponsor=False,
    )


async def _lock(
    session: AsyncSession, sponsorship: SchoolSponsorship
) -> SchoolSponsorship:
    """Serialise with billing attempts, which lock the school first."""
    if sponsorship.school_id is not None:
        await lock_school_access_async(session, sponsorship.school_id)
    locked = await school_sponsorship_repository.get(
        session, sponsorship.id, for_update=True
    )
    if locked is None:
        raise WorkspaceNotFound(SPONSORSHIP_NOT_FOUND)
    return locked


async def _require_not_paying(
    session: AsyncSession, sponsorship: SchoolSponsorship, *, action: str
) -> None:
    if await _has_live_subscription(session, sponsorship):
        raise WorkspaceConflict(
            f"This sponsorship has a live subscription for the school; {action}"
        )
    if await _has_open_attempt(session, sponsorship):
        raise WorkspaceConflict("A payment for this sponsorship is in progress")


async def withdraw(
    session: AsyncSession, actor: User, account_id: UUID, sponsorship_id: UUID
) -> SponsorshipOut:
    account = await resolve_account(session, actor, account_id)
    sponsorship = await _lock(
        session, await _sponsorship_of_account(session, account, sponsorship_id)
    )
    if sponsorship.status not in OPEN_SPONSORSHIP_STATUSES:
        raise WorkspaceConflict("This sponsorship is no longer open")
    if sponsorship.school_id is None and sponsorship.stripe_subscription_id:
        raise WorkspaceConflict(
            "This sponsorship is paid; stop renewal from your billing portal"
        )
    await _require_not_paying(
        session, sponsorship, action="stop renewal from your billing portal"
    )
    was_accepted = sponsorship.status == SchoolSponsorshipStatus.ACCEPTED
    sponsorship.status = SchoolSponsorshipStatus.WITHDRAWN
    sponsorship.ended_at = _now()
    school = (
        await _school_by_uuid(session, sponsorship.school_id)
        if sponsorship.school_id is not None
        else None
    )
    if was_accepted and school is not None:
        await _email(
            session,
            await _school_recipients(session, school),
            f"{account.display_name} withdrew their Huey Books sponsorship",
            render_sponsorship_withdrawn_html(school.name, account.display_name),
        )
    await session.commit()
    return (await _views(session, [(sponsorship, school, account)], for_sponsor=True))[
        0
    ]


async def respond(
    session: AsyncSession,
    actor: User,
    school_uuid: UUID,
    sponsorship_id: UUID,
    *,
    accept: bool,
) -> SponsorshipOut:
    school = await _school_for_billing(session, actor, school_uuid)
    sponsorship = await school_sponsorship_repository.get(session, sponsorship_id)
    if sponsorship is None or sponsorship.school_id != school.wriveted_identifier:
        raise WorkspaceNotFound(SPONSORSHIP_NOT_FOUND)
    sponsorship = await _lock(session, sponsorship)
    now = _now()
    if _effective_status(sponsorship, now) != SchoolSponsorshipStatus.OFFERED:
        await school_sponsorship_repository.expire_stale_offers(
            session, now, school_uuid=school.wriveted_identifier
        )
        await session.commit()
        raise WorkspaceConflict("This offer is no longer open")
    if await _has_open_attempt(session, sponsorship):
        raise WorkspaceConflict(
            "Your sponsor's payment is in progress; try again once it completes"
        )
    if accept and (
        await school_sponsorship_repository.get_accepted_for_school(
            session, school.wriveted_identifier
        )
        is not None
    ):
        raise WorkspaceConflict(
            "This school already has a sponsor; end that sponsorship first"
        )
    sponsorship.status = (
        SchoolSponsorshipStatus.ACCEPTED if accept else SchoolSponsorshipStatus.DECLINED
    )
    sponsorship.responded_by = actor.id
    sponsorship.responded_at = now
    if not accept:
        sponsorship.ended_at = now
    try:
        await session.flush()
    except IntegrityError as error:
        await session.rollback()
        raise WorkspaceConflict("This school already has a sponsor") from error
    account = await billing_account_repository.get(
        session, sponsorship.billing_account_id
    )
    await _email(
        session,
        await _sponsor_recipients(session, account),
        f"{school.name} {'accepted' if accept else 'declined'} your Huey Books sponsorship",
        render_sponsorship_response_html(
            school.name,
            accept,
            _admin_url(f"/billing-accounts/{account.id}?sponsorship={sponsorship.id}"),
        ),
    )
    await session.commit()
    logger.info(
        "School sponsorship answered",
        school_sponsorship_id=str(sponsorship.id),
        accepted=accept,
    )
    return (await _views(session, [(sponsorship, school, account)], for_sponsor=False))[
        0
    ]


async def _stop_renewals(subscriptions: list[Subscription]) -> None:
    configure_stripe()
    for subscription in subscriptions:
        if not subscription.is_active:
            continue
        try:
            stripe.Subscription.modify(subscription.id, cancel_at_period_end=True)
        except stripe.StripeError as error:
            logger.error(
                "Could not stop a sponsored subscription renewing",
                subscription_id=subscription.id,
                error=str(error),
            )
            raise BillingProviderError(str(error)) from error


async def end(
    session: AsyncSession, actor: User, school_uuid: UUID, sponsorship_id: UUID
) -> SponsorshipOut:
    """A school says no thanks to an accepted sponsorship.

    A paid period is not taken back: renewal stops, the school keeps access to
    the end of what was paid, and the sponsor and staff are told so the money
    can be moved to another school or refunded.
    """
    school = await _school_for_billing(session, actor, school_uuid)
    sponsorship = await school_sponsorship_repository.get(session, sponsorship_id)
    if sponsorship is None or sponsorship.school_id != school.wriveted_identifier:
        raise WorkspaceNotFound(SPONSORSHIP_NOT_FOUND)
    sponsorship = await _lock(session, sponsorship)
    if sponsorship.status != SchoolSponsorshipStatus.ACCEPTED:
        raise WorkspaceConflict("Only an accepted sponsorship can be ended")
    if await _has_open_attempt(session, sponsorship):
        raise WorkspaceConflict("A payment for this sponsorship is in progress")
    subscriptions = await school_sponsorship_repository.subscriptions_for(
        session, [sponsorship.id]
    )
    was_paying = any(subscription.is_active for subscription in subscriptions)
    await _stop_renewals(subscriptions)
    sponsorship.status = SchoolSponsorshipStatus.ENDED
    sponsorship.responded_by = actor.id
    sponsorship.ended_at = _now()
    account = await billing_account_repository.get(
        session, sponsorship.billing_account_id
    )
    if was_paying:
        _, paid_through = _paying_state(subscriptions, _now())
        html = render_sponsorship_declined_after_payment_html(
            school.name,
            account.display_name,
            paid_through.date().isoformat() if paid_through else None,
        )
        subject = f"{school.name} said no thanks to its Huey Books sponsorship"
        await _email(
            session, await _sponsor_recipients(session, account), subject, html
        )
        await _email(session, list(get_settings().STAFF_ALERT_EMAILS), subject, html)
    await session.commit()
    logger.info(
        "School ended a sponsorship",
        school_sponsorship_id=str(sponsorship.id),
        was_paying=was_paying,
    )
    return (await _views(session, [(sponsorship, school, account)], for_sponsor=False))[
        0
    ]


async def _payable(
    session: AsyncSession, actor: User, account_id: UUID, sponsorship_id: UUID
) -> tuple[SchoolSponsorship, School]:
    account = await resolve_account(session, actor, account_id)
    sponsorship = await _sponsorship_of_account(session, account, sponsorship_id)
    if _effective_status(sponsorship, _now()) not in OPEN_SPONSORSHIP_STATUSES:
        raise WorkspaceConflict("This sponsorship is no longer open")
    if sponsorship.school_id is None:
        raise WorkspaceConflict(
            "A sponsorship for a purpose is paid by card; pick a school to pay "
            "by invoice"
        )
    school = await _school_by_uuid(session, sponsorship.school_id)
    if school is None:
        raise WorkspaceNotFound("School not found")
    if await _school_is_covered_by_others(session, school, sponsorship.id):
        raise WorkspaceConflict(ALREADY_COVERED)
    await _ensure_same_currency(session, account, school)
    return sponsorship, school


async def start_checkout(
    session: AsyncSession,
    actor: User,
    account_id: UUID,
    sponsorship_id: UUID,
    *,
    client_idempotency_key: str | None,
) -> SchoolBillingStartResult:
    account = await resolve_account(session, actor, account_id)
    unplaced = await _sponsorship_of_account(session, account, sponsorship_id)
    if unplaced.school_id is None:
        if _effective_status(unplaced, _now()) != SchoolSponsorshipStatus.OFFERED:
            raise WorkspaceConflict("This sponsorship is no longer open")
        return await sponsor_purposes.start_purpose_checkout(session, account, unplaced)
    sponsorship, school = await _payable(session, actor, account_id, sponsorship_id)
    try:
        return await create_school_checkout_session(
            school,
            session=session,
            client_idempotency_key=client_idempotency_key,
            sponsorship=sponsorship,
        )
    except SchoolBillingConflictError as error:
        raise WorkspaceConflict(str(error)) from error


async def start_invoice(
    session: AsyncSession,
    actor: User,
    account_id: UUID,
    sponsorship_id: UUID,
    *,
    billing_email: str,
    billing_name: str | None,
    po_number: str | None,
    client_idempotency_key: str | None,
) -> SchoolBillingStartResult:
    sponsorship, school = await _payable(session, actor, account_id, sponsorship_id)
    # An unpaid invoice gives the school access while it is open, so a sponsor
    # gets that benefit once per sponsorship.
    if any(
        attempt.status in UNPAID_INVOICE_STATUSES
        for attempt in await school_sponsorship_repository.attempts_for(
            session, sponsorship.id
        )
    ):
        raise WorkspaceConflict(
            "A previous invoice for this sponsorship was not paid; pay by card instead"
        )
    try:
        return await create_school_invoice_subscription(
            session,
            school,
            billing_email=billing_email,
            billing_name=billing_name,
            po_number=po_number,
            client_idempotency_key=client_idempotency_key,
            sponsorship=sponsorship,
        )
    except SchoolBillingConflictError as error:
        raise WorkspaceConflict(str(error)) from error


async def list_unplaced(session: AsyncSession, actor: User) -> list[SponsorshipOut]:
    rows = []
    for sponsorship in await sponsor_purposes.list_unplaced(session, actor):
        account = await billing_account_repository.get(
            session, sponsorship.billing_account_id
        )
        rows.append((sponsorship, None, account))
    return await _views(session, rows, for_sponsor=False)


async def place(
    session: AsyncSession, actor: User, sponsorship_id: UUID, school_uuid: UUID
) -> SponsorshipOut:
    sponsorship = await sponsor_purposes.place(
        session, actor, sponsorship_id, school_uuid
    )
    school = await _school_by_uuid(session, school_uuid)
    account = await billing_account_repository.get(
        session, sponsorship.billing_account_id
    )
    return (await _views(session, [(sponsorship, school, account)], for_sponsor=False))[
        0
    ]


__all__ = [
    "SchoolBillingAttempt",
    "end",
    "list_for_account",
    "list_for_school",
    "offer",
    "respond",
    "start_checkout",
    "start_invoice",
    "withdraw",
]
