"""Billing accounts and school sponsorships.

See docs/billing-accounts-and-sponsorship.md.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.api.common.workspace_errors import WorkspaceRoute
from app.api.dependencies.async_db_dep import DBSessionDep
from app.api.dependencies.security import get_current_active_user
from app.models.billing_account import SchoolSponsorshipStatus
from app.models.user import User
from app.schemas.billing_account import (
    BillingAccountCreateIn,
    BillingAccountInvitationAcceptIn,
    BillingAccountInvitationOut,
    BillingAccountMemberIn,
    BillingAccountMemberOut,
    BillingAccountOut,
    BillingAccountPatch,
    SponsorInvoiceIn,
    SponsorshipDecision,
    SponsorshipOfferIn,
    SponsorshipOut,
    SponsorshipPlaceIn,
)
from app.schemas.school_billing import SchoolBillingStartResult
from app.services import billing_accounts, school_sponsorships
from app.services.school_billing import SchoolBillingError
from app.services.email_notification import trigger_email_delivery_async

router = APIRouter(tags=["Billing accounts"], route_class=WorkspaceRoute)
Actor = Annotated[User, Depends(get_current_active_user)]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


class BillingPortalOut(BaseModel):
    portal_url: str


def _provider_unavailable(error: Exception) -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error))


@router.post(
    "/billing-accounts",
    response_model=BillingAccountOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_billing_account(
    body: BillingAccountCreateIn, session: DBSessionDep, actor: Actor
):
    """Create a person or organisation account, or return a school's own."""
    return await billing_accounts.create_account(
        session,
        actor,
        owner_kind=body.owner_kind,
        display_name=body.display_name,
        billing_email=body.billing_email,
        organisation_id=body.organisation_id,
        school_id=body.school_id,
    )


@router.get("/billing-accounts", response_model=list[BillingAccountOut])
async def list_billing_accounts(session: DBSessionDep, actor: Actor):
    return await billing_accounts.list_accounts(session, actor)


@router.get("/billing-accounts/{account_id}", response_model=BillingAccountOut)
async def get_billing_account(account_id: UUID, session: DBSessionDep, actor: Actor):
    return await billing_accounts.resolve_account(session, actor, account_id)


@router.patch("/billing-accounts/{account_id}", response_model=BillingAccountOut)
async def update_billing_account(
    account_id: UUID, body: BillingAccountPatch, session: DBSessionDep, actor: Actor
):
    try:
        return await billing_accounts.update_account(
            session,
            actor,
            account_id,
            display_name=body.display_name,
            billing_email=body.billing_email,
        )
    except billing_accounts.BillingProviderError as error:
        raise _provider_unavailable(error) from error


@router.get(
    "/billing-accounts/{account_id}/members",
    response_model=list[BillingAccountMemberOut],
)
async def list_billing_account_members(
    account_id: UUID, session: DBSessionDep, actor: Actor
):
    return [
        BillingAccountMemberOut(
            user_id=user.id,
            name=user.name,
            email=user.email,
            role=member.role,
            created_at=member.created_at,
        )
        for member, user in await billing_accounts.list_members(
            session, actor, account_id
        )
    ]


@router.post(
    "/billing-accounts/{account_id}/members",
    response_model=BillingAccountInvitationOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def invite_billing_account_member(
    account_id: UUID, body: BillingAccountMemberIn, session: DBSessionDep, actor: Actor
):
    """Email an invitation; the invitee becomes an admin when they accept it."""
    invitation = await billing_accounts.invite_member(
        session, actor, account_id, str(body.email)
    )
    await trigger_email_delivery_async()
    return invitation


@router.get(
    "/billing-accounts/{account_id}/invitations",
    response_model=list[BillingAccountInvitationOut],
)
async def list_billing_account_invitations(
    account_id: UUID, session: DBSessionDep, actor: Actor
):
    return await billing_accounts.list_invitations(session, actor, account_id)


@router.delete(
    "/billing-accounts/{account_id}/invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def revoke_billing_account_invitation(
    account_id: UUID, invitation_id: UUID, session: DBSessionDep, actor: Actor
):
    await billing_accounts.revoke_invitation(session, actor, account_id, invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/billing-account-invitations/accept", response_model=BillingAccountOut)
async def accept_billing_account_invitation(
    body: BillingAccountInvitationAcceptIn, session: DBSessionDep, actor: Actor
):
    return await billing_accounts.accept_invitation(session, actor, body.token)


@router.delete(
    "/billing-accounts/{account_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_billing_account_member(
    account_id: UUID, user_id: UUID, session: DBSessionDep, actor: Actor
):
    await billing_accounts.remove_member(session, actor, account_id, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/billing-accounts/{account_id}/billing-portal", response_model=BillingPortalOut
)
async def create_billing_account_portal(
    account_id: UUID, session: DBSessionDep, actor: Actor
):
    try:
        url = await billing_accounts.create_billing_portal(session, actor, account_id)
    except billing_accounts.BillingProviderError as error:
        raise _provider_unavailable(error) from error
    return BillingPortalOut(portal_url=url)


@router.get(
    "/billing-accounts/{account_id}/sponsorships",
    response_model=list[SponsorshipOut],
)
async def list_account_sponsorships(
    account_id: UUID,
    session: DBSessionDep,
    actor: Actor,
    sponsorship_status: Annotated[
        SchoolSponsorshipStatus | None, Query(alias="status")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return await school_sponsorships.list_for_account(
        session,
        actor,
        account_id,
        status=sponsorship_status,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/billing-accounts/{account_id}/sponsorships",
    response_model=SponsorshipOut,
    status_code=status.HTTP_201_CREATED,
)
async def offer_sponsorship(
    account_id: UUID, body: SponsorshipOfferIn, session: DBSessionDep, actor: Actor
):
    """Start paying for a school, or for a purpose staff will place with one."""
    offered = await school_sponsorships.offer(
        session,
        actor,
        account_id,
        school_uuid=body.school_id,
        message=body.message,
        purpose=body.purpose,
        country_code=body.country_code,
    )
    await trigger_email_delivery_async()
    return offered


@router.post(
    "/billing-accounts/{account_id}/sponsorships/{sponsorship_id}/withdraw",
    response_model=SponsorshipOut,
)
async def withdraw_sponsorship(
    account_id: UUID, sponsorship_id: UUID, session: DBSessionDep, actor: Actor
):
    withdrawn = await school_sponsorships.withdraw(
        session, actor, account_id, sponsorship_id
    )
    await trigger_email_delivery_async()
    return withdrawn


@router.post(
    "/billing-accounts/{account_id}/sponsorships/{sponsorship_id}/checkout",
    response_model=SchoolBillingStartResult,
)
async def start_sponsorship_checkout(
    account_id: UUID,
    sponsorship_id: UUID,
    session: DBSessionDep,
    actor: Actor,
    idempotency_key: IdempotencyKey = None,
):
    try:
        return await school_sponsorships.start_checkout(
            session,
            actor,
            account_id,
            sponsorship_id,
            client_idempotency_key=idempotency_key,
        )
    except (SchoolBillingError, billing_accounts.BillingProviderError) as error:
        raise _provider_unavailable(error) from error


@router.post(
    "/billing-accounts/{account_id}/sponsorships/{sponsorship_id}/invoice-subscription",
    response_model=SchoolBillingStartResult,
)
async def start_sponsorship_invoice(
    account_id: UUID,
    sponsorship_id: UUID,
    body: SponsorInvoiceIn,
    session: DBSessionDep,
    actor: Actor,
    idempotency_key: IdempotencyKey = None,
):
    try:
        return await school_sponsorships.start_invoice(
            session,
            actor,
            account_id,
            sponsorship_id,
            billing_email=str(body.billing_email),
            billing_name=body.billing_name,
            po_number=body.po_number,
            client_idempotency_key=idempotency_key,
        )
    except SchoolBillingError as error:
        raise _provider_unavailable(error) from error


@router.get("/school/{school_uuid}/sponsorships", response_model=list[SponsorshipOut])
async def list_school_sponsorships(
    school_uuid: UUID, session: DBSessionDep, actor: Actor
):
    return await school_sponsorships.list_for_school(session, actor, school_uuid)


@router.post(
    "/school/{school_uuid}/sponsorships/{sponsorship_id}/{decision}",
    response_model=SponsorshipOut,
)
async def answer_school_sponsorship(
    school_uuid: UUID,
    sponsorship_id: UUID,
    decision: SponsorshipDecision,
    session: DBSessionDep,
    actor: Actor,
):
    """Accept or decline an unpaid sponsorship, or say no thanks to a paid one."""
    if decision == "end":
        try:
            ended = await school_sponsorships.end(
                session, actor, school_uuid, sponsorship_id
            )
        except billing_accounts.BillingProviderError as error:
            raise _provider_unavailable(error) from error
        await trigger_email_delivery_async()
        return ended
    answered = await school_sponsorships.respond(
        session, actor, school_uuid, sponsorship_id, accept=decision == "accept"
    )
    await trigger_email_delivery_async()
    return answered


@router.get("/sponsorships/unplaced", response_model=list[SponsorshipOut])
async def list_unplaced_sponsorships(session: DBSessionDep, actor: Actor):
    """Paid sponsorships earmarked for a purpose, waiting for staff to place."""
    return await school_sponsorships.list_unplaced(session, actor)


@router.post("/sponsorships/{sponsorship_id}/place", response_model=SponsorshipOut)
async def place_sponsorship(
    sponsorship_id: UUID,
    body: SponsorshipPlaceIn,
    session: DBSessionDep,
    actor: Actor,
):
    try:
        placed = await school_sponsorships.place(
            session, actor, sponsorship_id, body.school_id
        )
    except billing_accounts.BillingProviderError as error:
        raise _provider_unavailable(error) from error
    await trigger_email_delivery_async()
    return placed
