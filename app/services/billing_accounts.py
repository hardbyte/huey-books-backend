"""Billing accounts: who pays, and who may act for the payer.

See docs/billing-accounts-and-sponsorship.md. A school account's authority is
the school's own ``billing`` permission; organisation and person accounts have
explicit billing administrators. Billing administration grants no catalogue,
staff or student access, and organisation management grants no billing access
beyond creating the organisation's account once.
"""

import asyncio
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

import stripe
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.config import get_settings
from app.models.billing_account import (
    BillingAccount,
    BillingAccountInvitation,
    BillingAccountMember,
    BillingAccountOwnerKind,
)
from app.models.organisation import Organisation
from app.models.school import School
from app.models.user import User, UserAccountType
from app.repositories.billing_account_repository import billing_account_repository
from app.services.email_notification import EmailType, send_email_reliable
from app.services.organisation_workspace import is_platform_staff, manages_organisation
from app.services.school_emails import render_billing_admin_invitation_html
from app.services.workspace_errors import (
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceInvalid,
    WorkspaceNotFound,
)

logger = get_logger()

ACCOUNT_NOT_FOUND = "Billing account not found"
INVITATION_INVALID = "This invitation has expired or was already used"
INVITATION_WRONG_ACCOUNT = (
    "This invitation is for a different email address. Sign in with the address "
    "it was sent to"
)
INVITATION_VALID_FOR = timedelta(days=14)


class BillingProviderError(Exception):
    """Stripe could not complete a billing-account request."""


def manages_school_billing(actor: User, school: School) -> bool:
    """The same authority as the school's ``billing`` permission."""
    if is_platform_staff(actor):
        return True
    return (
        actor.is_active
        and actor.type == UserAccountType.SCHOOL_ADMIN
        and getattr(actor, "school_id", None) == school.id
    )


async def _owning_school(session: AsyncSession, account: BillingAccount) -> School:
    school = (
        await session.execute(
            select(School).where(School.wriveted_identifier == account.school_id)
        )
    ).scalar_one()
    return school


async def administers(
    session: AsyncSession, actor: User, account: BillingAccount
) -> bool:
    if is_platform_staff(actor):
        return True
    if not actor.is_active:
        return False
    if account.owner_kind == BillingAccountOwnerKind.SCHOOL:
        return manages_school_billing(actor, await _owning_school(session, account))
    return (
        await billing_account_repository.get_member(session, account.id, actor.id)
        is not None
    )


async def resolve_account(
    session: AsyncSession, actor: User, account_id: UUID
) -> BillingAccount:
    """The account if ``actor`` may act for it; otherwise it does not exist."""
    account = await billing_account_repository.get(session, account_id)
    if account is None or not await administers(session, actor, account):
        raise WorkspaceNotFound(ACCOUNT_NOT_FOUND)
    return account


async def ensure_school_account(
    session: AsyncSession, school: School, *, created_by: UUID | None = None
) -> BillingAccount:
    """The school's own payer, created without a Stripe customer if absent."""
    account = await billing_account_repository.get_for_school(
        session, school.wriveted_identifier
    )
    if account is not None:
        return account
    return await billing_account_repository.insert_if_absent(
        session,
        {
            "owner_kind": BillingAccountOwnerKind.SCHOOL.value,
            "school_id": school.wriveted_identifier,
            "display_name": school.name[:200],
            "created_by": created_by,
        },
    )


async def create_account(
    session: AsyncSession,
    actor: User,
    *,
    owner_kind: BillingAccountOwnerKind,
    display_name: str | None,
    billing_email: str | None,
    organisation_id: UUID | None = None,
    school_id: UUID | None = None,
) -> BillingAccount:
    """Create an owner's account, or return it if it already exists.

    Creating a person or organisation account makes the actor its first
    billing administrator.
    """
    if not actor.is_active or actor.type == UserAccountType.STUDENT:
        raise WorkspaceForbidden("This account cannot pay for schools")

    if owner_kind == BillingAccountOwnerKind.SCHOOL:
        if school_id is None:
            raise WorkspaceInvalid("school_id is required for a school account")
        school = (
            await session.execute(
                select(School).where(School.wriveted_identifier == school_id)
            )
        ).scalar_one_or_none()
        if school is None or not manages_school_billing(actor, school):
            raise WorkspaceNotFound("School not found")
        account = await ensure_school_account(session, school, created_by=actor.id)
        await session.commit()
        return account

    if owner_kind == BillingAccountOwnerKind.ORGANISATION:
        if organisation_id is None:
            raise WorkspaceInvalid(
                "organisation_id is required for an organisation account"
            )
        organisation = await session.get(Organisation, organisation_id)
        if organisation is None or not await manages_organisation(
            session, actor, organisation_id
        ):
            raise WorkspaceNotFound("Organisation not found")
        owner_id = organisation_id
        values = {
            "owner_kind": owner_kind.value,
            "organisation_id": organisation_id,
            "display_name": (display_name or organisation.name)[:200],
        }
    else:
        owner_id = actor.id
        name = (display_name or actor.name or "").strip()
        if not name:
            raise WorkspaceInvalid("display_name is required")
        values = {
            "owner_kind": owner_kind.value,
            "owner_user_id": actor.id,
            "display_name": name[:200],
        }

    existing = await billing_account_repository.get_for_owner(
        session, owner_kind=owner_kind, owner_id=owner_id
    )
    if existing is not None:
        if not await administers(session, actor, existing):
            raise WorkspaceConflict(
                "This organisation already has a billing account; ask one of its "
                "billing administrators to add you"
            )
        return existing

    account = await billing_account_repository.insert_if_absent(
        session,
        {
            **values,
            "billing_email": billing_email or actor.email,
            "created_by": actor.id,
        },
    )
    if account.created_by == actor.id:
        await billing_account_repository.add_member(
            session, account.id, actor.id, granted_by=actor.id
        )
    await session.commit()
    if not await administers(session, actor, account):
        raise WorkspaceConflict(
            "This organisation already has a billing account; ask one of its "
            "billing administrators to add you"
        )
    return account


async def list_accounts(session: AsyncSession, actor: User) -> list[BillingAccount]:
    accounts = await billing_account_repository.accounts_for_member(session, actor.id)
    school_id = getattr(actor, "school_id", None)
    if actor.type == UserAccountType.SCHOOL_ADMIN and school_id is not None:
        school = await session.get(School, school_id)
        if school is not None:
            account = await billing_account_repository.get_for_school(
                session, school.wriveted_identifier
            )
            if account is not None:
                accounts.insert(0, account)
    return accounts


async def update_account(
    session: AsyncSession,
    actor: User,
    account_id: UUID,
    *,
    display_name: str | None,
    billing_email: str | None,
) -> BillingAccount:
    account = await resolve_account(session, actor, account_id)
    if display_name is not None:
        if account.owner_kind == BillingAccountOwnerKind.SCHOOL:
            raise WorkspaceInvalid("A school account is named after its school")
        if not display_name.strip():
            raise WorkspaceInvalid("display_name cannot be empty")
        account.display_name = display_name.strip()[:200]
    if billing_email is not None:
        account.billing_email = billing_email
    if account.stripe_customer_id and (
        display_name is not None or billing_email is not None
    ):
        # Stripe sends invoices and reminders from the customer record, so a
        # change only applies once it reaches Stripe.
        stripe.api_key = get_settings().STRIPE_SECRET_KEY
        try:
            await asyncio.to_thread(
                stripe.Customer.modify,
                account.stripe_customer_id,
                **({"name": account.display_name} if display_name is not None else {}),
                **({"email": billing_email} if billing_email is not None else {}),
            )
        except Exception as error:
            failed_account_id = str(account.id)
            await session.rollback()
            logger.error(
                "Failed to update billing account customer",
                billing_account_id=failed_account_id,
                error=str(error),
            )
            raise BillingProviderError(
                "Could not update your billing details. Please try again."
            ) from error
    await session.commit()
    return account


async def list_members(
    session: AsyncSession, actor: User, account_id: UUID
) -> list[tuple[BillingAccountMember, User]]:
    account = await resolve_account(session, actor, account_id)
    return await billing_account_repository.list_members(session, account.id)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def invite_member(
    session: AsyncSession, actor: User, account_id: UUID, email: str
) -> BillingAccountInvitation:
    """Email a single-use link that makes whoever signs in with it an admin.

    The response is the same whether or not the email has an account, so the
    form cannot be used to find out who uses Huey Books.
    """
    account = await resolve_account(session, actor, account_id)
    if account.owner_kind == BillingAccountOwnerKind.SCHOOL:
        raise WorkspaceInvalid(
            "A school account is managed by the school's administrators"
        )
    email = email.strip().lower()
    now = datetime.now(timezone.utc)
    await billing_account_repository.get(session, account.id, for_update=True)
    existing = await billing_account_repository.open_invitation_for_email(
        session, account.id, email
    )
    if existing is not None:
        # Resending replaces the old link, so only the newest email works.
        existing.revoked_at = now
        await session.flush()
    token = secrets.token_urlsafe(32)
    invitation = BillingAccountInvitation(
        billing_account_id=account.id,
        email=email,
        token_hash=_token_hash(token),
        invited_by=actor.id,
        expires_at=now + INVITATION_VALID_FOR,
    )
    session.add(invitation)
    await session.flush()
    settings = get_settings()
    accept_url = (
        f"{settings.SCHOOL_ADMIN_URL.rstrip('/')}/billing-accounts/accept-invitation/"
        f"?token={token}"
    )
    await send_email_reliable(
        db=session,
        email_data={
            "from_email": settings.BROADCAST_FROM_EMAIL,
            "from_name": "Huey Books",
            "to_emails": [email],
            "subject": f"Help manage {account.display_name} on Huey Books",
            "html_content": render_billing_admin_invitation_html(
                account.display_name, actor.name, accept_url
            ),
        },
        email_type=EmailType.TRANSACTIONAL,
    )
    await session.commit()
    return invitation


async def list_invitations(
    session: AsyncSession, actor: User, account_id: UUID
) -> list[BillingAccountInvitation]:
    account = await resolve_account(session, actor, account_id)
    return await billing_account_repository.pending_invitations(
        session, account.id, datetime.now(timezone.utc)
    )


async def revoke_invitation(
    session: AsyncSession, actor: User, account_id: UUID, invitation_id: UUID
) -> None:
    account = await resolve_account(session, actor, account_id)
    invitation = await session.get(
        BillingAccountInvitation, invitation_id, with_for_update=True
    )
    if (
        invitation is None
        or invitation.billing_account_id != account.id
        or invitation.accepted_at is not None
    ):
        raise WorkspaceNotFound("Invitation not found")
    invitation.revoked_at = invitation.revoked_at or datetime.now(timezone.utc)
    await session.commit()


async def accept_invitation(
    session: AsyncSession, actor: User, token: str
) -> BillingAccount:
    """The invited person, signed in with the invited address, becomes an admin.

    Matching the address means a forwarded or leaked link is no use to anyone
    else.
    """
    if not actor.is_active or actor.type == UserAccountType.STUDENT:
        raise WorkspaceNotFound(INVITATION_INVALID)
    invitation = await billing_account_repository.invitation_by_token_hash(
        session, _token_hash(token)
    )
    now = datetime.now(timezone.utc)
    if (
        invitation is None
        or invitation.revoked_at is not None
        or invitation.expires_at <= now
        or (invitation.accepted_at is not None and invitation.accepted_by != actor.id)
    ):
        raise WorkspaceNotFound(INVITATION_INVALID)
    if (actor.email or "").strip().lower() != invitation.email:
        raise WorkspaceNotFound(INVITATION_WRONG_ACCOUNT)
    if invitation.accepted_at is not None and (
        await billing_account_repository.get_member(
            session, invitation.billing_account_id, actor.id
        )
        is None
    ):
        raise WorkspaceNotFound(INVITATION_INVALID)
    if invitation.accepted_at is None:
        await billing_account_repository.add_member(
            session,
            invitation.billing_account_id,
            actor.id,
            granted_by=invitation.invited_by,
        )
        invitation.accepted_at = now
        invitation.accepted_by = actor.id
    account = await billing_account_repository.get(
        session, invitation.billing_account_id
    )
    await session.commit()
    logger.info(
        "Billing administrator invitation accepted",
        billing_account_id=str(account.id),
        invitation_id=str(invitation.id),
    )
    return account


async def remove_member(
    session: AsyncSession, actor: User, account_id: UUID, user_id: UUID
) -> None:
    account = await resolve_account(session, actor, account_id)
    # Serialise removals so two admins cannot each remove the other.
    account = await billing_account_repository.get(session, account.id, for_update=True)
    if not await administers(session, actor, account):
        raise WorkspaceNotFound(ACCOUNT_NOT_FOUND)
    member = await billing_account_repository.get_member(session, account.id, user_id)
    if member is None:
        raise WorkspaceNotFound("Billing administrator not found")
    if account.owner_user_id == user_id:
        raise WorkspaceConflict("A personal billing account keeps its owner")
    if await billing_account_repository.count_members(session, account.id) <= 1:
        raise WorkspaceConflict("A billing account needs at least one administrator")
    await billing_account_repository.remove_member(session, member)
    await session.commit()


def _customer_params(account: BillingAccount, school: School | None) -> dict:
    metadata = {"billing_account_id": str(account.id)}
    if school is not None:
        # Only a school's own customer names a school: a sponsor's customer
        # pays for many, and legacy event paths read this to find "the" school.
        metadata["wriveted_school_id"] = str(school.wriveted_identifier)
    onboarding = (school.info or {}).get("onboarding") or {} if school else {}
    return {
        "name": account.display_name,
        "email": account.billing_email or onboarding.get("contact_email"),
        "metadata": metadata,
    }


async def ensure_stripe_customer(session: AsyncSession, account: BillingAccount) -> str:
    """The account's Stripe customer, created once.

    The Stripe idempotency key is derived from the account, so concurrent first
    payments receive the same customer instead of orphaning one.
    """
    if account.stripe_customer_id:
        return account.stripe_customer_id
    if account.school_id is not None:
        # The previous release, still serving during a rolling deploy, records a
        # school's customer only in the legacy table.
        legacy = await billing_account_repository.legacy_school_customer(
            session, account.school_id
        )
        if legacy:
            locked = await billing_account_repository.get(
                session, account.id, for_update=True
            )
            if locked.stripe_customer_id is None:
                locked.stripe_customer_id = legacy
            customer_id = locked.stripe_customer_id
            await session.commit()
            return customer_id
    school = (
        await _owning_school(session, account)
        if account.owner_kind == BillingAccountOwnerKind.SCHOOL
        else None
    )
    settings = get_settings()
    stripe.api_key = settings.STRIPE_SECRET_KEY
    customer = await asyncio.to_thread(
        stripe.Customer.create,
        **_customer_params(account, school),
        idempotency_key=f"billing-account:{account.id}:customer-create",
    )
    locked = await billing_account_repository.get(session, account.id, for_update=True)
    if locked.stripe_customer_id is None:
        await billing_account_repository.set_customer(session, locked, customer.id)
    customer_id = locked.stripe_customer_id
    await session.commit()
    return customer_id


async def create_billing_portal(
    session: AsyncSession, actor: User, account_id: UUID
) -> str:
    account = await resolve_account(session, actor, account_id)
    if not account.stripe_customer_id:
        raise WorkspaceConflict("This account has not paid for anything yet")
    settings = get_settings()
    stripe.api_key = settings.STRIPE_SECRET_KEY
    return_url = (
        f"{settings.SCHOOL_ADMIN_URL.rstrip('/')}/billing-accounts/{account.id}"
    )
    try:
        portal = await asyncio.to_thread(
            stripe.billing_portal.Session.create,
            customer=account.stripe_customer_id,
            return_url=return_url,
        )
    except Exception as error:
        logger.error(
            "Failed to create billing account portal session",
            billing_account_id=str(account.id),
            error=str(error),
        )
        raise BillingProviderError(
            "Could not open the billing portal. Please try again."
        ) from error
    return portal.url
