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
from app.services import family, family_membership, guardians

router = APIRouter(tags=["Family"], route_class=WorkspaceRoute)

Parent = Annotated[User, Depends(get_current_active_user)]
Name = Annotated[str, Field(min_length=1, max_length=60)]


class ChildIn(BaseModel):
    name: Name
    age: Optional[int] = Field(None, ge=2, le=18)
    reading_ability: Optional[ReadingAbilityKey] = None
    # Grown-ups from GET /family/co-guardians to share the new child with.
    share_with: list[UUID] = Field(default_factory=list, max_length=4)


class ChildUpdate(BaseModel):
    name: Optional[Name] = None
    age: Optional[int] = Field(None, ge=2, le=18)
    reading_ability: Optional[ReadingAbilityKey] = None


class ChildOut(BaseModel):
    id: UUID
    name: str
    age: Optional[int] = None
    reading_ability: Optional[str] = None
    # Set for a school's student: the school manages the profile and decides
    # who else looks after them.
    school_name: Optional[str] = None


def _child_out(child, school_name: Optional[str] = None) -> ChildOut:
    attributes = child.huey_attributes or {}
    return ChildOut(
        id=child.id,
        name=child.first_name or child.name,
        age=attributes.get("age"),
        reading_ability=family.reading_ability_of(child),
        school_name=school_name,
    )


async def _children_out(session, children) -> list[ChildOut]:
    schools = await family.school_names(session, children)
    return [_child_out(c, schools.get(c.id)) for c in children]


class SupporterInviteIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr
    nickname: Name


class SupporterOut(BaseModel):
    supporter_id: UUID
    name: str
    # The address the parent invited, so they can invite them as a grown-up.
    email: Optional[str] = None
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
    return await _children_out(session, await family.list_children(session, actor))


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
        share_with=body.share_with,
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
                email=user.email,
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


class GuardianOut(BaseModel):
    user_id: UUID
    name: str
    email: Optional[str] = None
    is_you: bool
    is_creator: bool
    can_remove: bool


class GuardianInvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    email: str
    invited_by: Optional[UUID] = None
    created_at: datetime
    expires_at: datetime


class GuardiansOut(BaseModel):
    guardians: list[GuardianOut]
    invitations: list[GuardianInvitationOut]


class CoGuardianOut(BaseModel):
    user_id: UUID
    name: str


class GuardianInviteIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr
    child_ids: list[UUID] = Field(min_length=1, max_length=4)


class GuardianInvitationPreviewOut(BaseModel):
    invitee_name: str
    inviter_first_name: Optional[str] = None
    school_name: Optional[str] = None
    email_hint: str
    accepted: bool


class GuardianAcceptOut(BaseModel):
    children: list[ChildOut]


def _email_hint(email: str) -> str:
    """b***@example.com: enough to pick the right sign-in, not to harvest."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


@router.get("/family/co-guardians", response_model=list[CoGuardianOut])
async def list_co_guardians(session: DBSessionDep, actor: Parent):
    """Grown-ups who share at least one child with you."""
    family._require_parent(actor)
    return [
        CoGuardianOut(user_id=u.id, name=u.name)
        for u in await guardians.list_co_guardians(session, actor)
    ]


@router.get("/family/children/{child_id}/guardians", response_model=GuardiansOut)
async def list_guardians(child_id: UUID, session: DBSessionDep, actor: Parent):
    people, pending = await guardians.list_guardians(session, actor, child_id)
    return GuardiansOut(
        guardians=[
            GuardianOut(
                user_id=g.user_id,
                name=g.name,
                email=g.email,
                is_you=g.is_you,
                is_creator=g.is_creator,
                can_remove=g.can_remove,
            )
            for g in people
        ],
        invitations=pending,
    )


@router.delete(
    "/family/children/{child_id}/guardians/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_guardian(
    child_id: UUID, user_id: UUID, session: DBSessionDep, actor: Parent
):
    """Leave a child (your own id), or remove a grown-up you invited."""
    await guardians.remove_guardian(session, actor, child_id, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/family/guardian-invitations",
    response_model=GuardianInvitationOut,
    status_code=status.HTTP_201_CREATED,
)
async def invite_guardian(body: GuardianInviteIn, session: DBSessionDep, actor: Parent):
    return await guardians.invite_guardian(
        session,
        actor,
        name=body.name,
        email=str(body.email),
        child_ids=body.child_ids,
    )


@router.delete(
    "/family/guardian-invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def revoke_guardian_invitation(
    invitation_id: UUID, session: DBSessionDep, actor: Parent
):
    await guardians.revoke_guardian_invitation(session, actor, invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/guardian-invitations/preview", response_model=GuardianInvitationPreviewOut
)
async def preview_guardian_invitation(body: InvitationTokenIn, session: DBSessionDep):
    """Before sign-in: who sent it and which address to sign in with."""
    (
        invitation,
        inviter_first_name,
        school_name,
    ) = await guardians.preview_guardian_invitation(session, body.token)
    return GuardianInvitationPreviewOut(
        invitee_name=invitation.name,
        inviter_first_name=inviter_first_name,
        school_name=school_name,
        email_hint=_email_hint(invitation.email),
        accepted=invitation.accepted_at is not None,
    )


@router.post("/guardian-invitations/accept", response_model=GuardianAcceptOut)
async def accept_guardian_invitation(
    body: InvitationTokenIn,
    session: DBSessionDep,
    actor: Annotated[User, Depends(get_current_active_user)],
):
    """Signed in with the invited address: look after the invited children."""
    children = await guardians.accept_guardian_invitation(session, actor, body.token)
    return GuardianAcceptOut(children=await _children_out(session, children))


class StudentGuardianOut(BaseModel):
    user_id: UUID
    name: str
    email: Optional[str] = None


class StudentGuardiansOut(BaseModel):
    guardians: list[StudentGuardianOut]
    invitations: list[GuardianInvitationOut]


class StudentGuardianInviteIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    email: EmailStr


Staff = Annotated[User, Depends(get_current_active_user)]


@router.get("/students/{student_id}/guardians", response_model=StudentGuardiansOut)
async def list_student_guardians(student_id: UUID, session: DBSessionDep, actor: Staff):
    """For the student's school: the grown-ups who follow them at home."""
    people, pending = await guardians.list_student_guardians(session, actor, student_id)
    return StudentGuardiansOut(
        guardians=[
            StudentGuardianOut(user_id=u.id, name=u.name, email=u.email) for u in people
        ],
        invitations=pending,
    )


@router.post(
    "/students/{student_id}/guardian-invitations",
    response_model=GuardianInvitationOut,
    status_code=status.HTTP_201_CREATED,
)
async def invite_student_guardian(
    student_id: UUID,
    body: StudentGuardianInviteIn,
    session: DBSessionDep,
    actor: Staff,
):
    """For the student's school: email a grown-up an invitation to follow them."""
    return await guardians.invite_student_guardian(
        session, actor, student_id, name=body.name, email=str(body.email)
    )


@router.delete(
    "/students/{student_id}/guardian-invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def revoke_student_guardian_invitation(
    student_id: UUID, invitation_id: UUID, session: DBSessionDep, actor: Staff
):
    await guardians.revoke_student_guardian_invitation(
        session, actor, student_id, invitation_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/students/{student_id}/guardians/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_student_guardian(
    student_id: UUID, user_id: UUID, session: DBSessionDep, actor: Staff
):
    await guardians.remove_student_guardian(session, actor, student_id, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
    supported_by: Optional[str] = None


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
        supported_by=membership.supported_by,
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
