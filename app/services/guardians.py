"""Grown-ups who look after a child, and invitations for another grown-up.

Every grown-up on a child has the same rights over it. A child can have up to
MAX_GUARDIANS_PER_CHILD grown-ups, and a grown-up can look after up to
family.MAX_CHILDREN children, whoever added them. Nothing assumes one or two
parents or a single household: two grown-ups can share one child while each
looks after other children the other can't see.

Removing someone protects against one adult locking another out: anyone can
leave, a grown-up can remove only someone they invited, and nobody can remove
the grown-up who created the child. Only a child's last grown-up can delete it.

A school's student can also have grown-ups, invited by the school's staff. The
school decides who looks after a student: staff invite and remove its
grown-ups, and a grown-up can leave but can't invite or remove others. An
invitation from staff stops granting a student once the sender no longer works
at the student's school or the student is no longer active.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.config import get_settings
from app.models.guardian_invitation import (
    GuardianInvitation,
    guardian_invitation_readers,
)
from app.models.educator import Educator
from app.models.public_reader import PublicReader
from app.models.reader import Reader
from app.models.reader_guardian import ReaderGuardian
from app.models.school import School
from app.models.student import Student
from app.models.supporter_invitation import SupporterInvitation
from app.models.supporter_reader_association import SupporterReaderAssociation
from app.models.user import User, UserAccountType
from app.services.email_notification import EmailType, send_email_reliable
from app.services.family import (
    INVITATION_VALID_FOR,
    MAX_CHILDREN,
    _token_hash,
    children_query,
    get_child,
    is_school_student,
)
from app.services.family_emails import (
    render_guardian_invitation,
    render_guardian_joined,
    render_school_guardian_invitation,
)
from app.services.onboarding_service import _promote_to_parent, can_become_parent
from app.services.workspace_errors import (
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceInvalid,
    WorkspaceNotFound,
)

logger = get_logger()

MAX_GUARDIANS_PER_CHILD = 4
GUARDIAN_INVITATION_INVALID = "This invitation has expired or was withdrawn"


@dataclass
class Guardian:
    user_id: UUID
    name: str
    email: str | None
    added_by: UUID | None
    is_creator: bool
    is_you: bool
    can_remove: bool


def _child_name(child: Reader) -> str:
    return child.first_name or child.name


def _app_url(path: str) -> str:
    return f"{get_settings().HUEY_BOOKS_APP_URL.rstrip('/')}{path}"


async def _count_guardians(session: AsyncSession, child_id: UUID) -> int:
    return await session.scalar(
        select(func.count()).where(ReaderGuardian.reader_id == child_id)
    )


async def _count_children(session: AsyncSession, user_id: UUID) -> int:
    return await session.scalar(
        select(func.count()).where(ReaderGuardian.user_id == user_id)
    )


def _open_invitations():
    now = datetime.now(timezone.utc)
    return (
        GuardianInvitation.accepted_at.is_(None),
        GuardianInvitation.revoked_at.is_(None),
        GuardianInvitation.expires_at > now,
    )


async def list_guardians(
    session: AsyncSession, actor: User, child_id: UUID
) -> tuple[list[Guardian], list[GuardianInvitation]]:
    child = await get_child(session, actor, child_id)
    rows = (
        await session.execute(
            select(ReaderGuardian, User)
            .join(User, User.id == ReaderGuardian.user_id)
            .where(ReaderGuardian.reader_id == child.id)
            .order_by(ReaderGuardian.created_at, User.name)
        )
    ).all()
    guardians = [
        Guardian(
            user_id=user.id,
            name=user.name,
            email=user.email,
            added_by=link.added_by,
            is_creator=user.id == child.parent_id,
            is_you=user.id == actor.id,
            can_remove=user.id == actor.id
            or (
                not is_school_student(child)
                and link.added_by == actor.id
                and user.id != child.parent_id
            ),
        )
        for link, user in rows
    ]
    pending = list(
        await session.scalars(
            select(GuardianInvitation)
            .join(
                guardian_invitation_readers,
                guardian_invitation_readers.c.invitation_id == GuardianInvitation.id,
            )
            .where(
                guardian_invitation_readers.c.reader_id == child.id,
                *_open_invitations(),
            )
            .order_by(GuardianInvitation.created_at)
        )
    )
    return guardians, pending


async def list_co_guardians(session: AsyncSession, actor: User) -> list[User]:
    """Grown-ups who share at least one child with the actor.

    The add-child form offers to share a new child with each of them.
    """
    mine = select(ReaderGuardian.reader_id).where(ReaderGuardian.user_id == actor.id)
    return list(
        await session.scalars(
            select(User)
            .join(ReaderGuardian, ReaderGuardian.user_id == User.id)
            .where(ReaderGuardian.reader_id.in_(mine), User.id != actor.id)
            .distinct()
            .order_by(User.name)
        )
    )


async def share_new_child(
    session: AsyncSession, actor: User, child: PublicReader, user_ids: list[UUID]
) -> None:
    """Add grown-ups who already share a child with the actor to a new child."""
    if not user_ids:
        return
    allowed = {u.id for u in await list_co_guardians(session, actor)}
    user_ids = list(dict.fromkeys(user_ids))
    if (
        await _count_guardians(session, child.id) + len(user_ids)
        > MAX_GUARDIANS_PER_CHILD
    ):
        raise WorkspaceConflict(
            f"A child can have up to {MAX_GUARDIANS_PER_CHILD} grown-ups"
        )
    if set(user_ids) - allowed:
        raise WorkspaceInvalid(
            "You can only share with grown-ups on your other children"
        )
    # Lock the recipients, as add_child and accept do, so their child cap holds
    # against their own concurrent adds and accepts.
    await session.execute(
        select(User.id).where(User.id.in_(user_ids)).order_by(User.id).with_for_update()
    )
    for user_id in user_ids:
        if await _count_children(session, user_id) >= MAX_CHILDREN:
            raise WorkspaceConflict(
                f"That grown-up already looks after {MAX_CHILDREN} children"
            )
        session.add(
            ReaderGuardian(reader_id=child.id, user_id=user_id, added_by=actor.id)
        )


async def _lock_children(session: AsyncSession, children: list[Reader]) -> None:
    await session.execute(
        select(Reader.id)
        .where(Reader.id.in_([c.id for c in children]))
        .order_by(Reader.id)
        .with_for_update()
    )


async def _check_room(
    session: AsyncSession, email: str, children: list[Reader]
) -> None:
    """Refuse an invitation for someone already on a child, or past a child's cap."""
    existing = await session.scalar(select(User).where(func.lower(User.email) == email))
    for child in children:
        if existing is not None and await session.get(
            ReaderGuardian, (child.id, existing.id)
        ):
            raise WorkspaceConflict(
                f"{existing.name} already looks after {_child_name(child)}"
            )
        pending = await session.scalar(
            select(func.count())
            .select_from(GuardianInvitation)
            .join(
                guardian_invitation_readers,
                guardian_invitation_readers.c.invitation_id == GuardianInvitation.id,
            )
            .where(
                guardian_invitation_readers.c.reader_id == child.id,
                *_open_invitations(),
            )
        )
        if (
            await _count_guardians(session, child.id) + pending
            >= MAX_GUARDIANS_PER_CHILD
        ):
            raise WorkspaceConflict(
                f"{_child_name(child)} can have up to {MAX_GUARDIANS_PER_CHILD} grown-ups"
            )


async def _create_invitation(
    session: AsyncSession,
    actor: User,
    *,
    name: str,
    email: str,
    children: list[Reader],
) -> tuple[GuardianInvitation, str]:
    token = secrets.token_urlsafe(32)
    invitation = GuardianInvitation(
        invited_by=actor.id,
        email=email,
        name=name,
        token_hash=_token_hash(token),
        expires_at=datetime.now(timezone.utc) + INVITATION_VALID_FOR,
    )
    session.add(invitation)
    await session.flush()
    await session.execute(
        insert(guardian_invitation_readers),
        [{"invitation_id": invitation.id, "reader_id": c.id} for c in children],
    )
    return invitation, token


async def _send_invitation(
    session: AsyncSession, email: str, rendered, *, reply_to: str | None = None
) -> None:
    email_data = {
        "from_email": get_settings().BROADCAST_FROM_EMAIL,
        "from_name": "Huey Books",
        "to_emails": [email],
        "subject": rendered.subject,
        "html_content": rendered.html,
        "text_content": rendered.text,
    }
    if reply_to:
        email_data["reply_to"] = reply_to
    await send_email_reliable(
        db=session, email_data=email_data, email_type=EmailType.TRANSACTIONAL
    )


async def invite_guardian(
    session: AsyncSession,
    actor: User,
    *,
    name: str,
    email: str,
    child_ids: list[UUID],
) -> GuardianInvitation:
    """Email an invitation to look after the given children.

    Inviting the same address again replaces this grown-up's earlier invitation.
    """
    if not child_ids:
        raise WorkspaceInvalid("Choose at least one child")
    email = email.strip().lower()
    if actor.email and actor.email.strip().lower() == email:
        raise WorkspaceInvalid("That's your own email address")

    children = [
        await get_child(session, actor, cid) for cid in dict.fromkeys(child_ids)
    ]
    for child in children:
        if is_school_student(child):
            raise WorkspaceForbidden(
                f"{_child_name(child)}'s school decides who looks after them. "
                "Ask their teacher to invite another grown-up."
            )
    # Serialise invitations for these children so the cap holds under concurrency.
    await _lock_children(session, children)
    await session.execute(
        update(GuardianInvitation)
        .where(
            GuardianInvitation.invited_by == actor.id,
            func.lower(GuardianInvitation.email) == email,
            GuardianInvitation.accepted_at.is_(None),
            GuardianInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(timezone.utc))
    )
    await _check_room(session, email, children)

    invitation, token = await _create_invitation(
        session, actor, name=name, email=email, children=children
    )
    await _send_invitation(
        session,
        email,
        render_guardian_invitation(
            invitee_name=name,
            inviter_name=actor.name,
            child_names=[_child_name(c) for c in children],
            accept_url=_app_url(f"/family/join/?token={token}"),
        ),
        # Grown-ups see each other's emails, so a reply can go straight back.
        reply_to=actor.email,
    )
    await session.commit()
    await session.refresh(invitation)
    return invitation


async def _school_of_staff(session: AsyncSession, actor: User) -> int | None:
    return await session.scalar(
        select(Educator.school_id).where(Educator.id == actor.id)
    )


async def _staff_may_manage(session: AsyncSession, actor: User, school_id: int) -> bool:
    if not actor.is_active:
        return False
    if actor.type == UserAccountType.WRIVETED:
        return True
    return await _school_of_staff(session, actor) == school_id


async def _staff_student(
    session: AsyncSession, actor: User, student_id: UUID
) -> Student:
    """A student the actor teaches or administers, or a 404."""
    student = await session.get(Student, student_id)
    if student is None or not await _staff_may_manage(
        session, actor, student.school_id
    ):
        raise WorkspaceNotFound("Student not found")
    return student


async def list_student_guardians(
    session: AsyncSession, actor: User, student_id: UUID
) -> tuple[list[User], list[GuardianInvitation]]:
    """The grown-ups who look after a student, and open invitations, for staff."""
    student = await _staff_student(session, actor, student_id)
    people = list(
        await session.scalars(
            select(User)
            .join(ReaderGuardian, ReaderGuardian.user_id == User.id)
            .where(ReaderGuardian.reader_id == student.id)
            .order_by(ReaderGuardian.created_at, User.name)
        )
    )
    pending = list(
        await session.scalars(
            select(GuardianInvitation)
            .join(
                guardian_invitation_readers,
                guardian_invitation_readers.c.invitation_id == GuardianInvitation.id,
            )
            .where(
                guardian_invitation_readers.c.reader_id == student.id,
                *_open_invitations(),
            )
            .order_by(GuardianInvitation.created_at)
        )
    )
    return people, pending


async def invite_student_guardian(
    session: AsyncSession,
    actor: User,
    student_id: UUID,
    *,
    name: str,
    email: str,
) -> GuardianInvitation:
    """Staff invite a grown-up to follow a student's reading at home.

    Inviting the same address for the same student again replaces the earlier
    invitation, whoever at the school sent it.
    """
    student = await _staff_student(session, actor, student_id)
    email = email.strip().lower()
    if actor.email and actor.email.strip().lower() == email:
        raise WorkspaceInvalid("That's your own email address")
    await _lock_children(session, [student])
    same_student = select(guardian_invitation_readers.c.invitation_id).where(
        guardian_invitation_readers.c.reader_id == student.id
    )
    await session.execute(
        update(GuardianInvitation)
        .where(
            GuardianInvitation.id.in_(same_student),
            func.lower(GuardianInvitation.email) == email,
            GuardianInvitation.accepted_at.is_(None),
            GuardianInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(timezone.utc))
    )
    await _check_room(session, email, [student])

    school_name = await session.scalar(
        select(School.name).where(School.id == student.school_id)
    )
    invitation, token = await _create_invitation(
        session, actor, name=name, email=email, children=[student]
    )
    await _send_invitation(
        session,
        email,
        render_school_guardian_invitation(
            invitee_name=name,
            school_name=school_name,
            child_name=_child_name(student),
            accept_url=_app_url(f"/family/join/?token={token}"),
        ),
    )
    await session.commit()
    await session.refresh(invitation)
    logger.info(
        "School invited a grown-up",
        school_id=student.school_id,
        invitation_id=str(invitation.id),
    )
    return invitation


async def revoke_student_guardian_invitation(
    session: AsyncSession, actor: User, student_id: UUID, invitation_id: UUID
) -> None:
    student = await _staff_student(session, actor, student_id)
    invitation = await session.scalar(
        select(GuardianInvitation)
        .join(
            guardian_invitation_readers,
            guardian_invitation_readers.c.invitation_id == GuardianInvitation.id,
        )
        .where(
            GuardianInvitation.id == invitation_id,
            guardian_invitation_readers.c.reader_id == student.id,
            GuardianInvitation.accepted_at.is_(None),
        )
        .with_for_update(of=GuardianInvitation)
    )
    if invitation is None:
        raise WorkspaceNotFound("Invitation not found")
    invitation.revoked_at = invitation.revoked_at or datetime.now(timezone.utc)
    await session.commit()


async def remove_student_guardian(
    session: AsyncSession, actor: User, student_id: UUID, user_id: UUID
) -> None:
    student = await _staff_student(session, actor, student_id)
    removed = await session.execute(
        delete(ReaderGuardian).where(
            ReaderGuardian.reader_id == student.id, ReaderGuardian.user_id == user_id
        )
    )
    if not removed.rowcount:
        raise WorkspaceNotFound("Grown-up not found")
    await session.commit()
    logger.info("School removed a grown-up", school_id=student.school_id)


async def revoke_guardian_invitation(
    session: AsyncSession, actor: User, invitation_id: UUID
) -> None:
    invitation = await session.get(
        GuardianInvitation, invitation_id, with_for_update=True
    )
    if (
        invitation is None
        or invitation.invited_by != actor.id
        or invitation.accepted_at is not None
    ):
        raise WorkspaceNotFound("Invitation not found")
    invitation.revoked_at = invitation.revoked_at or datetime.now(timezone.utc)
    await session.commit()


async def _open_invitation(
    session: AsyncSession, token: str, *, for_update: bool = False
) -> GuardianInvitation:
    query = select(GuardianInvitation).where(
        GuardianInvitation.token_hash == _token_hash(token)
    )
    if for_update:
        query = query.with_for_update()
    invitation = await session.scalar(query)
    if (
        invitation is None
        or invitation.revoked_at is not None
        or invitation.expires_at <= datetime.now(timezone.utc)
    ):
        raise WorkspaceNotFound(GUARDIAN_INVITATION_INVALID)
    return invitation


async def preview_guardian_invitation(
    session: AsyncSession, token: str
) -> tuple[GuardianInvitation, str | None, str | None]:
    """What the join page shows before sign-in: no children's names.

    Returns the invitation, the sender's first name, and the school's name when
    a school sent it.
    """
    invitation = await _open_invitation(session, token)
    inviter = (
        await session.get(User, invitation.invited_by)
        if invitation.invited_by
        else None
    )
    first_name = inviter.name.split()[0] if inviter and inviter.name else None
    school_name = await session.scalar(
        select(School.name)
        .join(Student, Student.school_id == School.id)
        .join(
            guardian_invitation_readers,
            guardian_invitation_readers.c.reader_id == Student.id,
        )
        .where(guardian_invitation_readers.c.invitation_id == invitation.id)
        .limit(1)
    )
    return invitation, first_name, school_name


async def _invited_children(
    session: AsyncSession, invitation: GuardianInvitation
) -> list[Reader]:
    child = children_query()
    return list(
        await session.scalars(
            select(child)
            .join(
                guardian_invitation_readers,
                guardian_invitation_readers.c.reader_id == child.id,
            )
            .where(guardian_invitation_readers.c.invitation_id == invitation.id)
            .order_by(child.created_at)
        )
    )


async def _still_granted(
    session: AsyncSession, invitation: GuardianInvitation, child: Reader
) -> bool:
    """Whether the sender can still hand out this child.

    A family invitation needs its sender to still look after the child. A
    school's needs its sender to still work at the student's school, and the
    student to still be active there.
    """
    if invitation.invited_by is None:
        return False
    if isinstance(child, Student):
        inviter = await session.get(User, invitation.invited_by)
        return (
            child.is_active
            and inviter is not None
            and await _staff_may_manage(session, inviter, child.school_id)
        )
    return (
        await session.get(ReaderGuardian, (child.id, invitation.invited_by)) is not None
    )


async def accept_guardian_invitation(
    session: AsyncSession, actor: User, token: str
) -> list[Reader]:
    """Make the signed-in person a grown-up on the invited children.

    The person must be signed in with the invited address, because the link
    grants control of a child and may have been forwarded. A public, student
    or supporter account becomes a parent account; staff and school accounts
    are refused. Accepting twice is harmless.
    """
    invitation = await _open_invitation(session, token, for_update=True)
    if not actor.email or actor.email.strip().lower() != invitation.email:
        raise WorkspaceForbidden(
            "This invitation was sent to a different email address. Sign in "
            "with the address it was sent to."
        )
    children = await _invited_children(session, invitation)
    if invitation.accepted_at is not None:
        if invitation.accepted_by != actor.id:
            raise WorkspaceNotFound(GUARDIAN_INVITATION_INVALID)
        # A replay shows only the children the person still looks after.
        return [
            c
            for c in children
            if await session.get(ReaderGuardian, (c.id, actor.id)) is not None
        ]
    if not can_become_parent(actor):
        raise WorkspaceForbidden(
            "This account is a school or staff account, so it can't look after "
            "children at home. Sign in with a personal email address instead."
        )

    actor_id, joined_name = actor.id, actor.name or invitation.name
    if actor.type != UserAccountType.PARENT:
        await _promote_to_parent(session, actor, joined_name)
    await session.execute(select(User.id).where(User.id == actor_id).with_for_update())

    # Lock the children, then keep only those the sender can still hand out:
    # an invitation stops granting a child once its sender leaves or is removed.
    await _lock_children(session, children)
    children = [c for c in children if await _still_granted(session, invitation, c)]
    if not children:
        raise WorkspaceNotFound(GUARDIAN_INVITATION_INVALID)
    new = [
        c
        for c in children
        if await session.get(ReaderGuardian, (c.id, actor_id)) is None
    ]
    if await _count_children(session, actor_id) + len(new) > MAX_CHILDREN:
        raise WorkspaceConflict(
            f"You can look after up to {MAX_CHILDREN} children on Huey Books, "
            "and accepting would take you past that."
        )
    for child in new:
        if await _count_guardians(session, child.id) >= MAX_GUARDIANS_PER_CHILD:
            raise WorkspaceConflict(
                f"{_child_name(child)} already has {MAX_GUARDIANS_PER_CHILD} grown-ups"
            )
        session.add(
            ReaderGuardian(
                reader_id=child.id, user_id=actor_id, added_by=invitation.invited_by
            )
        )

    # A grown-up sees everything about the child, so they stop being one of its
    # supporters, e.g. a parent first invited to cheer as "Mum".
    child_ids = [c.id for c in children]
    await session.execute(
        delete(SupporterReaderAssociation).where(
            SupporterReaderAssociation.supporter_id == actor_id,
            SupporterReaderAssociation.reader_id.in_(child_ids),
        )
    )
    await session.execute(
        update(SupporterInvitation)
        .where(
            SupporterInvitation.reader_id.in_(child_ids),
            func.lower(SupporterInvitation.email) == invitation.email,
            SupporterInvitation.accepted_at.is_(None),
            SupporterInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(timezone.utc))
    )

    invitation.accepted_at = datetime.now(timezone.utc)
    invitation.accepted_by = actor_id
    await session.flush()

    inviter = (
        await session.get(User, invitation.invited_by)
        if invitation.invited_by
        else None
    )
    # Staff see who joined on the student's page, so only families are emailed.
    home_children = [c for c in children if not is_school_student(c)]
    if inviter is not None and inviter.is_active and inviter.email and home_children:
        rendered = render_guardian_joined(
            inviter_name=inviter.name,
            joined_name=joined_name,
            child_names=[_child_name(c) for c in home_children],
            family_url=_app_url("/family/"),
        )
        await send_email_reliable(
            db=session,
            email_data={
                "from_email": get_settings().BROADCAST_FROM_EMAIL,
                "from_name": "Huey Books",
                "to_emails": [inviter.email],
                "subject": rendered.subject,
                "html_content": rendered.html,
                "text_content": rendered.text,
            },
            email_type=EmailType.NOTIFICATION,
            user_id=str(inviter.id),
        )
    await session.commit()
    logger.info("Guardian invitation accepted", invitation_id=str(invitation.id))
    return children


async def remove_guardian(
    session: AsyncSession, actor: User, child_id: UUID, user_id: UUID
) -> None:
    """Leave a child, or remove a grown-up the actor invited.

    A student's last grown-up can leave, because the school still holds the
    student's profile.
    """
    child = await get_child(session, actor, child_id)
    await _lock_children(session, [child])
    link = await session.get(ReaderGuardian, (child.id, user_id))
    if link is None:
        raise WorkspaceNotFound("Grown-up not found")
    if user_id != actor.id:
        if is_school_student(child):
            raise WorkspaceForbidden(
                f"{_child_name(child)}'s school decides who looks after them"
            )
        if link.added_by != actor.id or user_id == child.parent_id:
            raise WorkspaceForbidden("You can only remove grown-ups you invited")
    if not is_school_student(child) and await _count_guardians(session, child.id) <= 1:
        raise WorkspaceConflict(
            f"You're the only grown-up looking after {_child_name(child)}. "
            "Delete their profile instead if you want to remove it."
        )
    await session.execute(
        delete(ReaderGuardian).where(
            ReaderGuardian.reader_id == child.id, ReaderGuardian.user_id == user_id
        )
    )
    await session.commit()
    logger.info(
        "Grown-up left a child" if user_id == actor.id else "Grown-up removed",
        reader_id=str(child.id),
    )
