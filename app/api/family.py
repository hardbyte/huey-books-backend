"""A parent's children and their supporters, and the supporter's accept link."""

from datetime import datetime
from typing import Annotated, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.api.common.workspace_errors import WorkspaceRoute
from app.api.dependencies.async_db_dep import DBSessionDep
from app.api.dependencies.security import get_current_active_user
from app.models.user import User
from app.schemas.recommendations import ReadingAbilityKey
from app.services import family, family_membership

router = APIRouter(tags=["Family"], route_class=WorkspaceRoute)

Parent = Annotated[User, Depends(get_current_active_user)]
Name = Annotated[str, Field(min_length=1, max_length=60)]


class ChildIn(BaseModel):
    name: Name
    age: Optional[int] = Field(None, ge=2, le=18)
    reading_ability: Optional[ReadingAbilityKey] = None


class ChildUpdate(BaseModel):
    name: Optional[Name] = None
    age: Optional[int] = Field(None, ge=2, le=18)
    reading_ability: Optional[ReadingAbilityKey] = None


class ChildOut(BaseModel):
    id: UUID
    name: str
    age: Optional[int] = None
    reading_ability: Optional[str] = None


def _child_out(child) -> ChildOut:
    attributes = child.huey_attributes or {}
    return ChildOut(
        id=child.id,
        name=child.first_name or child.name,
        age=attributes.get("age"),
        reading_ability=family.reading_ability_of(child),
    )


class SupporterInviteIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr
    nickname: Name


class SupporterOut(BaseModel):
    supporter_id: UUID
    name: str
    nickname: str
    is_active: bool
    allow_free_text: bool


class SupporterUpdate(BaseModel):
    nickname: Optional[Name] = None
    is_active: Optional[bool] = None
    allow_free_text: Optional[bool] = None


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    email: str
    nickname: str
    created_at: datetime
    expires_at: datetime


class SupportersOut(BaseModel):
    supporters: list[SupporterOut]
    invitations: list[InvitationOut]


class InvitationTokenIn(BaseModel):
    token: Annotated[str, Field(min_length=20, max_length=200)]


class InvitationPreviewOut(BaseModel):
    child_name: str
    nickname: str
    supporter_name: str
    inviter_name: Optional[str] = None
    accepted: bool


@router.get("/family/children", response_model=list[ChildOut])
async def list_children(session: DBSessionDep, actor: Parent):
    return [_child_out(c) for c in await family.list_children(session, actor)]


@router.post(
    "/family/children", response_model=ChildOut, status_code=status.HTTP_201_CREATED
)
async def add_child(body: ChildIn, session: DBSessionDep, actor: Parent):
    child = await family.add_child(
        session,
        actor,
        name=body.name,
        age=body.age,
        reading_ability=body.reading_ability,
    )
    return _child_out(child)


@router.patch("/family/children/{child_id}", response_model=ChildOut)
async def update_child(
    child_id: UUID, body: ChildUpdate, session: DBSessionDep, actor: Parent
):
    child = await family.update_child(
        session, actor, child_id, body.model_dump(exclude_unset=True)
    )
    return _child_out(child)


@router.delete("/family/children/{child_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_child(child_id: UUID, session: DBSessionDep, actor: Parent):
    """Permanently delete the child's profile, reading log and messages."""
    await family.delete_child(session, actor, child_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/family/children/{child_id}/supporters", response_model=SupportersOut)
async def list_supporters(child_id: UUID, session: DBSessionDep, actor: Parent):
    links, pending = await family.list_supporters(session, actor, child_id)
    return SupportersOut(
        supporters=[
            SupporterOut(
                supporter_id=link.supporter_id,
                name=user.name,
                nickname=link.supporter_nickname,
                is_active=link.is_active,
                allow_free_text=link.allow_free_text,
            )
            for link, user in links
        ],
        invitations=pending,
    )


@router.post(
    "/family/children/{child_id}/supporter-invitations",
    response_model=InvitationOut,
    status_code=status.HTTP_201_CREATED,
)
async def invite_supporter(
    child_id: UUID, body: SupporterInviteIn, session: DBSessionDep, actor: Parent
):
    return await family.invite_supporter(
        session,
        actor,
        child_id,
        name=body.name,
        email=str(body.email),
        nickname=body.nickname,
    )


@router.delete(
    "/family/children/{child_id}/supporter-invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def revoke_supporter_invitation(
    child_id: UUID, invitation_id: UUID, session: DBSessionDep, actor: Parent
):
    await family.revoke_invitation(session, actor, child_id, invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch(
    "/family/children/{child_id}/supporters/{supporter_id}",
    response_model=SupporterOut,
)
async def update_supporter(
    child_id: UUID,
    supporter_id: UUID,
    body: SupporterUpdate,
    session: DBSessionDep,
    actor: Parent,
):
    changes = body.model_dump(exclude_unset=True)
    if "nickname" in changes:
        changes["supporter_nickname"] = changes.pop("nickname")
    link = await family.update_supporter(
        session, actor, child_id, supporter_id, changes
    )
    supporter = await session.get(User, link.supporter_id)
    return SupporterOut(
        supporter_id=link.supporter_id,
        name=supporter.name,
        nickname=link.supporter_nickname,
        is_active=link.is_active,
        allow_free_text=link.allow_free_text,
    )


@router.delete(
    "/family/children/{child_id}/supporters/{supporter_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_supporter(
    child_id: UUID, supporter_id: UUID, session: DBSessionDep, actor: Parent
):
    await family.remove_supporter(session, actor, child_id, supporter_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# The supporter's side needs no sign-in: the emailed token is the credential.
# It travels in the request body so it stays out of access logs.


@router.post("/supporter-invitations/preview", response_model=InvitationPreviewOut)
async def preview_supporter_invitation(body: InvitationTokenIn, session: DBSessionDep):
    invitation, child, inviter = await family.preview_invitation(session, body.token)
    return InvitationPreviewOut(
        child_name=child.first_name or child.name,
        nickname=invitation.nickname,
        supporter_name=invitation.name,
        inviter_name=inviter.name if inviter else None,
        accepted=invitation.accepted_at is not None,
    )


@router.post("/supporter-invitations/accept", response_model=InvitationPreviewOut)
async def accept_supporter_invitation(body: InvitationTokenIn, session: DBSessionDep):
    invitation, child = await family.accept_invitation(session, body.token)
    return InvitationPreviewOut(
        child_name=child.first_name or child.name,
        nickname=invitation.nickname,
        supporter_name=invitation.name,
        accepted=True,
    )


class PlanOut(BaseModel):
    price_id: str
    interval: Optional[str] = None
    unit_amount: Optional[int] = None
    currency: str


class MembershipOut(BaseModel):
    supporting: bool
    expiration: Optional[datetime] = None
    can_manage: bool
    plans: list[PlanOut]


class CheckoutIn(BaseModel):
    price_id: Annotated[str, Field(min_length=1, max_length=100)]


class RedirectOut(BaseModel):
    url: str


@router.get("/family/membership", response_model=MembershipOut)
async def get_membership(session: DBSessionDep, actor: Parent):
    membership = await family_membership.get_membership(session, actor)
    return MembershipOut(
        supporting=membership.supporting,
        expiration=membership.expiration,
        can_manage=membership.can_manage,
        plans=[PlanOut(**vars(plan)) for plan in membership.plans],
    )


@router.post("/family/membership/checkout", response_model=RedirectOut)
async def start_membership_checkout(
    body: CheckoutIn, session: DBSessionDep, actor: Parent
):
    try:
        url = await family_membership.start_checkout(session, actor, body.price_id)
    except family_membership.FamilyBillingUnavailable as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e))
    return RedirectOut(url=url)


@router.post("/family/membership/portal", response_model=RedirectOut)
async def open_membership_portal(session: DBSessionDep, actor: Parent):
    try:
        url = await family_membership.billing_portal_url(session, actor)
    except family_membership.FamilyBillingUnavailable as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e))
    return RedirectOut(url=url)
