"""A parent's management of their children's profiles and supporters.

A child is usually a first-name-only reader profile held by the parent's
account. A child can also be a school's student whose school invited the
grown-up: the school owns that profile, so the family can log reading and
invite supporters but can't rename or delete it. Supporters are adults the
parent names; they join by an emailed link and can be paused or removed by
the parent at any time.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import String, cast, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import with_polymorphic
from structlog import get_logger

from app.config import get_settings
from app.models.collection_item_activity import CollectionItemActivity
from app.models.event import Event
from app.models.public_reader import PublicReader
from app.models.reader import Reader
from app.models.guardian_invitation import (
    GuardianInvitation,
    guardian_invitation_readers,
)
from app.models.reader_guardian import ReaderGuardian
from app.models.school import School
from app.models.student import Student
from app.models.supporter import Supporter
from app.models.supporter_invitation import SupporterInvitation
from app.models.supporter_reader_association import SupporterReaderAssociation
from app.models.user import User, UserAccountType
from app.services.email_notification import EmailType, send_email_reliable
from app.services.family_emails import (
    render_supporter_invitation,
    render_supporter_joined,
)
from app.services.workspace_errors import (
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
)

logger = get_logger()

MAX_CHILDREN = 4
MAX_SUPPORTERS_PER_CHILD = 6
INVITATION_VALID_FOR = timedelta(days=14)
INVITATION_INVALID = "This invitation has expired or was already used"


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _require_parent(actor: User) -> None:
    if actor.type != UserAccountType.PARENT:
        raise WorkspaceForbidden("Only a parent account can manage children")


def children_query():
    """Home profiles and school students, loaded whole so async code can read either."""
    return with_polymorphic(Reader, [PublicReader, Student])


def is_school_student(child: Reader) -> bool:
    return isinstance(child, Student)


def _require_family_profile(child: Reader) -> None:
    if is_school_student(child):
        raise WorkspaceForbidden(
            f"{child.first_name or child.name}'s school manages their profile"
        )


async def school_names(
    session: AsyncSession, children: list[Reader]
) -> dict[UUID, str]:
    """The school of each student among the children, by child id."""
    ids = [c.id for c in children if is_school_student(c)]
    if not ids:
        return {}
    rows = await session.execute(
        select(Student.id, School.name)
        .join(School, School.id == Student.school_id)
        .where(Student.id.in_(ids))
    )
    return {child_id: name for child_id, name in rows.all()}


async def list_children(session: AsyncSession, actor: User) -> list[Reader]:
    _require_parent(actor)
    child = children_query()
    return list(
        await session.scalars(
            select(child)
            .join(ReaderGuardian, ReaderGuardian.reader_id == child.id)
            .where(ReaderGuardian.user_id == actor.id)
            .order_by(child.created_at)
        )
    )


async def get_child(session: AsyncSession, actor: User, child_id: UUID) -> Reader:
    """A child the actor looks after, or a 404 that doesn't say whether the id exists."""
    _require_parent(actor)
    child_type = children_query()
    child = await session.scalar(
        select(child_type)
        .join(ReaderGuardian, ReaderGuardian.reader_id == child_type.id)
        .where(child_type.id == child_id, ReaderGuardian.user_id == actor.id)
    )
    if child is None:
        raise WorkspaceNotFound("Child not found")
    return child


def stored_reading_ability(level: str | None) -> list[str] | None:
    """Readers store levels as a list (see HueyAttributes); a family picks one."""
    return [getattr(level, "value", level)] if level else None


def reading_ability_of(child: Reader) -> str | None:
    stored = (child.huey_attributes or {}).get("reading_ability")
    if isinstance(stored, list):
        return stored[0] if stored else None
    return stored


async def add_child(
    session: AsyncSession,
    actor: User,
    *,
    name: str,
    age: int | None,
    reading_ability: str | None,
    share_with: list[UUID] | None = None,
) -> PublicReader:
    """Add a child, optionally shared with grown-ups on the actor's other children."""
    from app.services.guardians import share_new_child

    _require_parent(actor)
    # Holding the parent's row serialises concurrent adds against the cap.
    await session.execute(select(User.id).where(User.id == actor.id).with_for_update())
    count = await session.scalar(
        select(func.count()).where(ReaderGuardian.user_id == actor.id)
    )
    if count >= MAX_CHILDREN:
        raise WorkspaceConflict(f"A family can have up to {MAX_CHILDREN} children")
    # The readers trigger records the creating parent in reader_guardians.
    child = PublicReader(
        name=name,
        first_name=name,
        parent_id=actor.id,
        huey_attributes={
            "age": age,
            "reading_ability": stored_reading_ability(reading_ability),
        },
    )
    session.add(child)
    await session.flush()
    await share_new_child(session, actor, child, share_with or [])
    await session.commit()
    await session.refresh(child)
    return child


async def update_child(
    session: AsyncSession, actor: User, child_id: UUID, changes: dict
) -> Reader:
    child = await get_child(session, actor, child_id)
    _require_family_profile(child)
    if "name" in changes:
        child.name = child.first_name = changes["name"]
    attributes = dict(child.huey_attributes or {})
    if "age" in changes:
        attributes["age"] = changes["age"]
    if "reading_ability" in changes:
        attributes["reading_ability"] = stored_reading_ability(
            changes["reading_ability"]
        )
    child.huey_attributes = attributes
    await session.commit()
    await session.refresh(child)
    return child


async def delete_child(session: AsyncSession, actor: User, child_id: UUID) -> None:
    """Hard-delete a child and everything recorded about them.

    That covers their reading log and timeline events, the cheers supporters
    sent for those logs (by foreign key), encouragement events left by the
    retired feedback endpoint, their reading activity and their supporter
    links. Their collection and booklists go with the user row.
    """
    child = await get_child(session, actor, child_id)
    _require_family_profile(child)
    others = await session.scalar(
        select(func.count()).where(
            ReaderGuardian.reader_id == child.id, ReaderGuardian.user_id != actor.id
        )
    )
    if others:
        raise WorkspaceConflict(
            f"Other grown-ups also look after {child.first_name or child.name}. "
            "Leave instead, or ask them to leave first."
        )
    child_event_ids = select(Event.id).where(Event.user_id == child.id)
    await session.execute(
        delete(Event).where(
            Event.info["targeted_event_id"].astext.in_(
                select(cast(Event.id, String)).where(Event.user_id == child.id)
            )
        )
    )
    await session.execute(delete(Event).where(Event.id.in_(child_event_ids)))
    await session.execute(
        delete(CollectionItemActivity).where(
            CollectionItemActivity.reader_id == child.id
        )
    )
    await session.execute(
        delete(SupporterReaderAssociation).where(
            SupporterReaderAssociation.reader_id == child.id
        )
    )
    await session.delete(child)
    await session.commit()
    logger.info("Parent deleted a child profile", parent_id=str(actor.id))


async def list_supporters(
    session: AsyncSession, actor: User, child_id: UUID
) -> tuple[list[tuple[SupporterReaderAssociation, User]], list[SupporterInvitation]]:
    child = await get_child(session, actor, child_id)
    links = (
        await session.execute(
            select(SupporterReaderAssociation, User)
            .join(User, User.id == SupporterReaderAssociation.supporter_id)
            .where(SupporterReaderAssociation.reader_id == child.id)
            .order_by(User.name)
        )
    ).all()
    pending = list(
        await session.scalars(
            select(SupporterInvitation)
            .where(
                SupporterInvitation.reader_id == child.id,
                SupporterInvitation.accepted_at.is_(None),
                SupporterInvitation.revoked_at.is_(None),
                SupporterInvitation.expires_at > datetime.now(timezone.utc),
            )
            .order_by(SupporterInvitation.created_at)
        )
    )
    return [tuple(row) for row in links], pending


async def _looks_after(
    session: AsyncSession, child_id: UUID, email: str, now: datetime
) -> bool:
    """Whether this address is a grown-up of the child, or invited to be one."""
    grown_up = await session.scalar(
        select(func.count())
        .select_from(ReaderGuardian)
        .join(User, User.id == ReaderGuardian.user_id)
        .where(ReaderGuardian.reader_id == child_id, func.lower(User.email) == email)
    )
    invited = await session.scalar(
        select(func.count())
        .select_from(GuardianInvitation)
        .join(
            guardian_invitation_readers,
            guardian_invitation_readers.c.invitation_id == GuardianInvitation.id,
        )
        .where(
            guardian_invitation_readers.c.reader_id == child_id,
            func.lower(GuardianInvitation.email) == email,
            GuardianInvitation.accepted_at.is_(None),
            GuardianInvitation.revoked_at.is_(None),
            GuardianInvitation.expires_at > now,
        )
    )
    return bool(grown_up or invited)


async def invite_supporter(
    session: AsyncSession,
    actor: User,
    child_id: UUID,
    *,
    name: str,
    email: str,
    nickname: str,
) -> SupporterInvitation:
    """Email a link that lets the named person cheer on this child.

    Resending to the same address replaces the earlier link.
    """
    child = await get_child(session, actor, child_id)
    # Serialise invitations for this child so the cap holds under concurrency.
    await session.execute(
        select(Reader.id).where(Reader.id == child.id).with_for_update()
    )
    email = email.strip().lower()
    now = datetime.now(timezone.utc)
    child_name = child.first_name or child.name
    if await _looks_after(session, child.id, email, now):
        raise WorkspaceConflict(
            f"{email} already looks after {child_name} as a grown-up, "
            "so they don't need to be a supporter"
        )

    await session.execute(
        update(SupporterInvitation)
        .where(
            SupporterInvitation.reader_id == child.id,
            SupporterInvitation.email == email,
            SupporterInvitation.accepted_at.is_(None),
            SupporterInvitation.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    linked = await session.scalar(
        select(func.count()).where(SupporterReaderAssociation.reader_id == child.id)
    )
    pending = await session.scalar(
        select(func.count()).where(
            SupporterInvitation.reader_id == child.id,
            SupporterInvitation.accepted_at.is_(None),
            SupporterInvitation.revoked_at.is_(None),
            SupporterInvitation.expires_at > now,
        )
    )
    if linked + pending >= MAX_SUPPORTERS_PER_CHILD:
        raise WorkspaceConflict(
            f"A child can have up to {MAX_SUPPORTERS_PER_CHILD} supporters"
        )

    token = secrets.token_urlsafe(32)
    invitation = SupporterInvitation(
        reader_id=child.id,
        invited_by=actor.id,
        email=email,
        name=name,
        nickname=nickname,
        token_hash=_token_hash(token),
        expires_at=now + INVITATION_VALID_FOR,
    )
    session.add(invitation)
    await session.flush()

    settings = get_settings()
    accept_url = (
        f"{settings.HUEY_BOOKS_APP_URL.rstrip('/')}/cheer/accept/?token={token}"
    )
    rendered = render_supporter_invitation(
        supporter_name=name,
        child_name=child.first_name or child.name,
        inviter_name=actor.name,
        accept_url=accept_url,
    )
    await send_email_reliable(
        db=session,
        email_data={
            "from_email": settings.BROADCAST_FROM_EMAIL,
            "from_name": "Huey Books",
            "to_emails": [email],
            "subject": rendered.subject,
            "html_content": rendered.html,
            "text_content": rendered.text,
        },
        email_type=EmailType.TRANSACTIONAL,
    )
    await session.commit()
    await session.refresh(invitation)
    return invitation


async def revoke_invitation(
    session: AsyncSession, actor: User, child_id: UUID, invitation_id: UUID
) -> None:
    child = await get_child(session, actor, child_id)
    invitation = await session.get(
        SupporterInvitation, invitation_id, with_for_update=True
    )
    if (
        invitation is None
        or invitation.reader_id != child.id
        or invitation.accepted_at is not None
    ):
        raise WorkspaceNotFound("Invitation not found")
    invitation.revoked_at = invitation.revoked_at or datetime.now(timezone.utc)
    await session.commit()


async def _link(
    session: AsyncSession, actor: User, child_id: UUID, supporter_id: UUID
) -> SupporterReaderAssociation:
    child = await get_child(session, actor, child_id)
    link = await session.get(
        SupporterReaderAssociation,
        {"supporter_id": supporter_id, "reader_id": child.id},
    )
    if link is None:
        raise WorkspaceNotFound("Supporter not found")
    return link


async def update_supporter(
    session: AsyncSession,
    actor: User,
    child_id: UUID,
    supporter_id: UUID,
    changes: dict,
) -> SupporterReaderAssociation:
    link = await _link(session, actor, child_id, supporter_id)
    for key in ("is_active", "allow_free_text", "supporter_nickname"):
        if key in changes:
            setattr(link, key, changes[key])
    await session.commit()
    await session.refresh(link)
    return link


async def remove_supporter(
    session: AsyncSession, actor: User, child_id: UUID, supporter_id: UUID
) -> None:
    link = await _link(session, actor, child_id, supporter_id)
    await session.delete(link)
    await session.commit()


async def _open_invitation(
    session: AsyncSession, token: str, *, for_update: bool = False
) -> SupporterInvitation:
    query = select(SupporterInvitation).where(
        SupporterInvitation.token_hash == _token_hash(token)
    )
    if for_update:
        query = query.with_for_update()
    invitation = await session.scalar(query)
    if (
        invitation is None
        or invitation.revoked_at is not None
        or invitation.expires_at <= datetime.now(timezone.utc)
    ):
        raise WorkspaceNotFound(INVITATION_INVALID)
    return invitation


async def preview_invitation(
    session: AsyncSession, token: str
) -> tuple[SupporterInvitation, Reader, User | None]:
    """What the accept page shows before the supporter says yes."""
    invitation = await _open_invitation(session, token)
    child = await session.get(Reader, invitation.reader_id)
    inviter = (
        await session.get(User, invitation.invited_by)
        if invitation.invited_by
        else None
    )
    return invitation, child, inviter


async def accept_invitation(
    session: AsyncSession, token: str
) -> tuple[SupporterInvitation, Reader]:
    """Link the invited address to the child, creating a supporter if needed.

    The emailed link proves the address, so no sign-in is needed. An address
    that already has an account is linked to that account without signing
    anyone in, and the response is the same either way. Accepting twice is
    harmless.
    """
    invitation = await _open_invitation(session, token, for_update=True)
    child = await session.get(Reader, invitation.reader_id)
    if invitation.accepted_at is not None:
        return invitation, child

    user = await session.scalar(
        select(User).where(func.lower(User.email) == invitation.email)
    )
    if user is None:
        user = Supporter(name=invitation.name, email=invitation.email)
        session.add(user)
        await session.flush()

    looks_after = await session.get(
        ReaderGuardian, {"reader_id": child.id, "user_id": user.id}
    )
    link = await session.get(
        SupporterReaderAssociation,
        {"supporter_id": user.id, "reader_id": child.id},
    )
    # Someone who became a grown-up after this was sent already sees and
    # cheers the child's reading, so they are not added as a supporter too.
    if looks_after is None and link is None:
        session.add(
            SupporterReaderAssociation(
                supporter_id=user.id,
                reader_id=child.id,
                supporter_nickname=invitation.nickname,
                allow_email=True,
                allow_phone=False,
                is_active=True,
            )
        )
    elif looks_after is None:
        link.supporter_nickname = invitation.nickname
        link.is_active = True

    invitation.accepted_at = datetime.now(timezone.utc)
    invitation.accepted_by = user.id
    await session.flush()

    inviter = (
        await session.get(User, invitation.invited_by)
        if invitation.invited_by
        else None
    )
    if (
        looks_after is None
        and inviter is not None
        and inviter.is_active
        and inviter.email
    ):
        settings = get_settings()
        rendered = render_supporter_joined(
            inviter_name=inviter.name,
            supporter_name=invitation.name,
            nickname=invitation.nickname,
            child_name=child.first_name or child.name,
            family_url=f"{settings.HUEY_BOOKS_APP_URL.rstrip('/')}/family/",
        )
        await send_email_reliable(
            db=session,
            email_data={
                "from_email": settings.BROADCAST_FROM_EMAIL,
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
    logger.info("Supporter invitation accepted", invitation_id=str(invitation.id))
    return invitation, child
