"""Supporters cheering on a child's reading.

When a child logs reading, each active supporter who takes emails gets at most
one alert a day. The alert's links carry signed, single-purpose tokens: one
lets the supporter cheer that reading, another lets them pause or stop the
emails. Neither signs anyone in. Following a link only opens a page; the cheer
is sent when the supporter taps Send, because mail scanners open every link.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from structlog import get_logger

from app.config import get_settings
from app.models.collection_item import CollectionItem
from app.models.event import Event
from app.models.reader import Reader
from app.models.reader_guardian import ReaderGuardian
from app.models.supporter_reaction import SupporterReaction
from app.models.supporter_reader_association import SupporterReaderAssociation
from app.models.user import User
from app.services import signed_links
from app.services.email_notification import (
    EmailType,
    send_email_reliable,
    send_email_reliable_sync,
)
from app.services.family_emails import (
    CheerLink,
    render_cheer_received,
    render_reading_alert,
)
from app.services.workspace_errors import (
    WorkspaceConflict,
    WorkspaceInvalid,
    WorkspaceNotFound,
)

logger = get_logger()

READING_LOGGED = "Reader timeline event: Reading logged"
CHEER_PURPOSE = "supporter-cheer"
EMAIL_PREFS_PURPOSE = "supporter-email-preferences"
CHEER_LINK_VALID_FOR = timedelta(days=14)
EMAIL_PREFS_LINK_VALID_FOR = timedelta(days=180)
ALERT_INTERVAL = timedelta(hours=24)
LINK_INVALID = "This link has expired or is no longer active"

# Keys travel in links and are stored; the characters are only for display.
EMOJI = {
    "clap": "👏",
    "star_struck": "🤩",
    "books": "📚",
    "muscle": "💪",
    "heart": "❤️",
    "party": "🎉",
    "laugh": "😂",
    "rocket": "🚀",
}
EMAIL_EMOJI = ["clap", "star_struck", "books", "muscle", "heart"]
READY_MESSAGES = [
    "So proud of you, keep going!",
    "What a great book to pick!",
    "I love hearing about your reading!",
    "Tell me about it next time I see you!",
    "You're a reading superstar!",
    "Keep turning those pages!",
]
MAX_MESSAGE_LENGTH = 280


def _book(item: CollectionItem | None) -> tuple[str, str | None]:
    if item is None:
        return "a book", None
    return item.get_display_title() or "a book", item.get_cover_url()


def _guardians_of(reader_id: UUID):
    """The grown-ups who look after a child, longest-standing first."""
    return (
        select(User)
        .join(ReaderGuardian, ReaderGuardian.user_id == User.id)
        .where(ReaderGuardian.reader_id == reader_id)
        .order_by(ReaderGuardian.created_at, User.id)
    )


def _app_url(path: str, **params: str) -> str:
    base = get_settings().HUEY_BOOKS_APP_URL.rstrip("/")
    return f"{base}{path}?{urlencode(params)}"


def _days_read_this_week(session: Session, reader_id: UUID, today: date) -> int:
    week_start = datetime.combine(
        today - timedelta(days=today.weekday()), datetime.min.time()
    )
    return session.scalar(
        select(func.count(func.distinct(func.date(Event.timestamp)))).where(
            Event.user_id == reader_id,
            Event.title == READING_LOGGED,
            Event.timestamp >= week_start,
        )
    )


def email_preference_headers(token: str) -> dict[str, str]:
    """RFC 8058 one-click unsubscribe, which a POST from the mail client uses."""
    base = get_settings().WRIVETED_API_BASE_URL.rstrip("/")
    return {
        "List-Unsubscribe": f"<{base}/v1/cheers/unsubscribe?{urlencode({'t': token})}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }


def alert_supporters(
    session: Session,
    reader: Reader,
    item: CollectionItem | None,
    event: Event,
    *,
    emoji: str,
    descriptor: str,
    finished: bool,
) -> int:
    """Email each supporter who is due an alert about this reading.

    Returns how many were emailed.
    """
    now = datetime.now(timezone.utc)
    links = session.scalars(
        select(SupporterReaderAssociation)
        .where(
            SupporterReaderAssociation.reader_id == reader.id,
            SupporterReaderAssociation.is_active.is_(True),
            SupporterReaderAssociation.allow_email.is_(True),
        )
        .with_for_update(skip_locked=True)
    ).all()
    due = [
        link
        for link in links
        if link.last_alerted_at is None or now - link.last_alerted_at >= ALERT_INTERVAL
    ]
    if not due:
        return 0

    book_title, cover_url = _book(item)
    days = _days_read_this_week(session, reader.id, now.date())
    parent = session.scalars(_guardians_of(reader.id)).first()
    child_name = reader.first_name or reader.name
    sent = 0
    for link in due:
        supporter = session.get(User, link.supporter_id)
        if supporter is None or not supporter.is_active or not supporter.email:
            continue
        cheer = signed_links.sign(
            CHEER_PURPOSE,
            {"s": str(supporter.id), "e": str(event.id)},
            CHEER_LINK_VALID_FOR,
        )
        prefs = signed_links.sign(
            EMAIL_PREFS_PURPOSE,
            {"s": str(supporter.id), "r": str(reader.id)},
            EMAIL_PREFS_LINK_VALID_FOR,
        )
        rendered = render_reading_alert(
            supporter_name=supporter.name,
            child_name=child_name,
            nickname=link.supporter_nickname,
            inviter_name=parent.name if parent else "Their family",
            book_title=book_title,
            cover_url=cover_url,
            emoji=emoji,
            descriptor=descriptor,
            finished=finished,
            days_read_this_week=days,
            cheers=[
                CheerLink(EMOJI[key], key, _app_url("/cheer/", t=cheer, emoji=key))
                for key in EMAIL_EMOJI
            ],
            note_url=_app_url("/cheer/", t=cheer),
            pause_url=_app_url("/cheer/emails/", t=prefs, action="pause"),
            leave_url=_app_url("/cheer/emails/", t=prefs, action="leave"),
        )
        send_email_reliable_sync(
            db=session,
            email_data={
                "from_email": get_settings().BROADCAST_FROM_EMAIL,
                "from_name": "Huey Books",
                "to_emails": [supporter.email],
                "subject": rendered.subject,
                "html_content": rendered.html,
                "text_content": rendered.text,
                "headers": email_preference_headers(prefs),
                **({"reply_to": parent.email} if parent and parent.email else {}),
            },
            email_type=EmailType.NOTIFICATION,
            user_id=str(supporter.id),
        )
        link.last_alerted_at = now
        sent += 1
    session.commit()
    logger.info("Supporters alerted about reading", alerted=sent)
    return sent


@dataclass
class CheerContext:
    supporter: User
    link: SupporterReaderAssociation
    reader: Reader
    event: Event
    book_title: str
    cover_url: str | None
    existing: SupporterReaction | None


async def _cheer_context(session: AsyncSession, token: str) -> CheerContext:
    try:
        claims = signed_links.verify(CHEER_PURPOSE, token)
        supporter_id, event_id = UUID(claims["s"]), UUID(claims["e"])
    except (signed_links.InvalidLink, KeyError, ValueError) as exc:
        raise WorkspaceNotFound(LINK_INVALID) from exc
    event = await session.get(Event, event_id)
    if event is None or event.title != READING_LOGGED or event.user_id is None:
        raise WorkspaceNotFound(LINK_INVALID)
    link = await session.get(
        SupporterReaderAssociation,
        {"supporter_id": supporter_id, "reader_id": event.user_id},
    )
    supporter = await session.get(User, supporter_id)
    if link is None or not link.is_active or supporter is None:
        raise WorkspaceNotFound(LINK_INVALID)
    reader = await session.get(Reader, event.user_id)
    item_id = (event.info or {}).get("collection_item_id")
    item = await session.get(CollectionItem, item_id) if item_id else None
    if item is not None:
        await session.refresh(item, ["edition", "info"])
    book_title, cover_url = _book(item)
    existing = await session.scalar(
        select(SupporterReaction).where(
            SupporterReaction.reading_event_id == event.id,
            SupporterReaction.supporter_id == supporter_id,
        )
    )
    return CheerContext(supporter, link, reader, event, book_title, cover_url, existing)


async def preview_cheer(session: AsyncSession, token: str) -> CheerContext:
    return await _cheer_context(session, token)


async def send_cheer(
    session: AsyncSession, token: str, *, emoji: str, message: str | None
) -> CheerContext:
    """Record the cheer, then tell the parent exactly what was sent."""
    context = await _cheer_context(session, token)
    if context.existing is not None:
        raise WorkspaceConflict("You've already cheered this reading")
    if emoji not in EMOJI:
        raise WorkspaceInvalid("Choose one of the emoji on the page")
    message = " ".join(message.split()) if message else None
    if message and len(message) > MAX_MESSAGE_LENGTH:
        raise WorkspaceInvalid(f"Keep the note under {MAX_MESSAGE_LENGTH} characters")
    if message and not context.link.allow_free_text and message not in READY_MESSAGES:
        raise WorkspaceInvalid("Choose one of the ready-made messages")

    reaction = SupporterReaction(
        reading_event_id=context.event.id,
        reader_id=context.reader.id,
        supporter_id=context.supporter.id,
        emoji=emoji,
        message=message,
    )
    session.add(reaction)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise WorkspaceConflict("You've already cheered this reading") from exc

    rendered = render_cheer_received(
        child_name=context.reader.first_name or context.reader.name,
        nickname=context.link.supporter_nickname,
        emoji=EMOJI[emoji],
        message=message,
        book_title=context.book_title,
        family_url=_app_url("/dashboard/", child=str(context.reader.id)),
    )
    for guardian in await session.scalars(_guardians_of(context.reader.id)):
        if not guardian.is_active or not guardian.email:
            continue
        await send_email_reliable(
            db=session,
            email_data={
                "from_email": get_settings().BROADCAST_FROM_EMAIL,
                "from_name": "Huey Books",
                "to_emails": [guardian.email],
                "subject": rendered.subject,
                "html_content": rendered.html,
                "text_content": rendered.text,
            },
            email_type=EmailType.NOTIFICATION,
            user_id=str(guardian.id),
        )
    await session.commit()
    context.existing = reaction
    return context


async def change_email_preferences(
    session: AsyncSession, token: str, action: str
) -> tuple[SupporterReaderAssociation | None, Reader | None]:
    """Pause, resume or leave, from a link in a supporter's email."""
    try:
        claims = signed_links.verify(EMAIL_PREFS_PURPOSE, token)
        supporter_id, reader_id = UUID(claims["s"]), UUID(claims["r"])
    except (signed_links.InvalidLink, KeyError, ValueError) as exc:
        raise WorkspaceNotFound(LINK_INVALID) from exc
    reader = await session.get(Reader, reader_id)
    link = await session.get(
        SupporterReaderAssociation,
        {"supporter_id": supporter_id, "reader_id": reader_id},
    )
    if action == "leave":
        if link is not None:
            await session.delete(link)
        link = None
    elif link is None:
        # Already left: pausing or resuming has nothing to change.
        pass
    elif action in ("pause", "resume"):
        link.allow_email = action == "resume"
    else:
        raise WorkspaceInvalid("Unknown action")
    await session.commit()
    return link, reader


async def cheers_for_child(
    session: AsyncSession, reader_id: UUID, *, unseen_only: bool = False
) -> list[tuple[SupporterReaction, str, str]]:
    """Each cheer with the supporter's nickname and the book it was for."""
    query = (
        select(SupporterReaction, SupporterReaderAssociation.supporter_nickname, Event)
        .join(Event, Event.id == SupporterReaction.reading_event_id)
        .outerjoin(
            SupporterReaderAssociation,
            (SupporterReaderAssociation.supporter_id == SupporterReaction.supporter_id)
            & (SupporterReaderAssociation.reader_id == SupporterReaction.reader_id),
        )
        .where(SupporterReaction.reader_id == reader_id)
        .order_by(SupporterReaction.created_at.desc())
    )
    if unseen_only:
        query = query.where(SupporterReaction.seen_at.is_(None))
    rows = (await session.execute(query)).all()
    items = {}
    item_ids = {
        (event.info or {}).get("collection_item_id") for _, _, event in rows
    } - {None}
    for item_id in item_ids:
        item = await session.get(CollectionItem, item_id)
        if item is not None:
            await session.refresh(item, ["edition", "info"])
        items[item_id] = item
    return [
        (
            reaction,
            nickname or "Someone who cheers for you",
            _book(items.get((event.info or {}).get("collection_item_id")))[0],
        )
        for reaction, nickname, event in rows
    ]


async def mark_seen(session: AsyncSession, reader_id: UUID) -> None:
    now = datetime.now(timezone.utc)
    reactions = await session.scalars(
        select(SupporterReaction).where(
            SupporterReaction.reader_id == reader_id,
            SupporterReaction.seen_at.is_(None),
        )
    )
    for reaction in reactions:
        reaction.seen_at = now
    await session.commit()


async def delete_cheer(session: AsyncSession, reader_id: UUID, cheer_id: UUID) -> None:
    result = await session.execute(
        delete(SupporterReaction).where(
            SupporterReaction.id == cheer_id,
            SupporterReaction.reader_id == reader_id,
        )
    )
    if result.rowcount == 0:
        raise WorkspaceNotFound("Cheer not found")
    await session.commit()
