"""Cheers: a supporter's emoji and note for a child's logged reading.

The supporter's side needs no sign-in. The signed token from their email is
the credential and travels in the request body, so it stays out of access logs.
The parent's side lists, hides and deletes the cheers their child received.
"""

from datetime import datetime
from typing import Annotated, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field

from app.api.common.workspace_errors import WorkspaceRoute
from app.api.dependencies.async_db_dep import DBSessionDep
from app.api.dependencies.security import get_current_active_user
from app.models.user import User
from app.services import cheers, family

router = APIRouter(tags=["Cheers"], route_class=WorkspaceRoute)

Parent = Annotated[User, Depends(get_current_active_user)]
Token = Annotated[str, Field(min_length=20, max_length=600)]


class CheerTokenIn(BaseModel):
    token: Token


class CheerIn(CheerTokenIn):
    emoji: Annotated[str, Field(max_length=20)]
    message: Optional[Annotated[str, Field(max_length=1000)]] = None


class EmojiOption(BaseModel):
    key: str
    emoji: str


class SentCheer(BaseModel):
    emoji: str
    message: Optional[str] = None
    created_at: datetime


class CheerPreviewOut(BaseModel):
    child_name: str
    nickname: str
    book_title: str
    cover_url: Optional[str] = None
    reading_emoji: Optional[str] = None
    reading_descriptor: Optional[str] = None
    finished: bool
    logged_at: datetime
    allow_free_text: bool
    emoji_options: list[EmojiOption]
    ready_messages: list[str]
    max_message_length: int
    sent: Optional[SentCheer] = None


class EmailPreferencesIn(CheerTokenIn):
    action: Literal["pause", "resume", "leave"]


class EmailPreferencesOut(BaseModel):
    child_name: Optional[str] = None
    supporting: bool
    receiving_emails: bool


class ChildCheerOut(BaseModel):
    id: UUID
    from_nickname: str
    emoji: str
    message: Optional[str] = None
    book_title: str
    created_at: datetime
    seen: bool


def _preview(context: cheers.CheerContext) -> CheerPreviewOut:
    info = context.event.info or {}
    sent = context.existing
    return CheerPreviewOut(
        child_name=context.reader.first_name or context.reader.name,
        nickname=context.link.supporter_nickname,
        book_title=context.book_title,
        cover_url=context.cover_url,
        reading_emoji=info.get("emoji"),
        reading_descriptor=info.get("descriptor"),
        finished=bool(info.get("finished")),
        logged_at=context.event.timestamp,
        allow_free_text=context.link.allow_free_text,
        emoji_options=[EmojiOption(key=k, emoji=v) for k, v in cheers.EMOJI.items()],
        ready_messages=cheers.READY_MESSAGES,
        max_message_length=cheers.MAX_MESSAGE_LENGTH,
        sent=SentCheer(
            emoji=cheers.EMOJI.get(sent.emoji, sent.emoji),
            message=sent.message,
            created_at=sent.created_at,
        )
        if sent
        else None,
    )


@router.post("/cheers/preview", response_model=CheerPreviewOut)
async def preview_cheer(body: CheerTokenIn, session: DBSessionDep):
    return _preview(await cheers.preview_cheer(session, body.token))


@router.post(
    "/cheers", response_model=CheerPreviewOut, status_code=status.HTTP_201_CREATED
)
async def send_cheer(body: CheerIn, session: DBSessionDep):
    context = await cheers.send_cheer(
        session, body.token, emoji=body.emoji, message=body.message
    )
    return _preview(context)


@router.post("/cheers/email-preferences", response_model=EmailPreferencesOut)
async def change_email_preferences(body: EmailPreferencesIn, session: DBSessionDep):
    link, reader = await cheers.change_email_preferences(
        session, body.token, body.action
    )
    return EmailPreferencesOut(
        child_name=(reader.first_name or reader.name) if reader else None,
        supporting=link is not None,
        receiving_emails=bool(link and link.allow_email),
    )


@router.post("/cheers/unsubscribe", status_code=status.HTTP_204_NO_CONTENT)
async def one_click_unsubscribe(
    session: DBSessionDep, t: Annotated[str, Query(min_length=20, max_length=600)]
):
    """RFC 8058 one-click unsubscribe from a mail client: pauses the emails."""
    await cheers.change_email_preferences(session, t, "pause")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/family/children/{child_id}/cheers", response_model=list[ChildCheerOut])
async def list_child_cheers(
    child_id: UUID,
    session: DBSessionDep,
    actor: Parent,
    unseen_only: bool = False,
):
    child = await family.get_child(session, actor, child_id)
    rows = await cheers.cheers_for_child(session, child.id, unseen_only=unseen_only)
    return [
        ChildCheerOut(
            id=reaction.id,
            from_nickname=nickname,
            emoji=cheers.EMOJI.get(reaction.emoji, reaction.emoji),
            message=reaction.message,
            book_title=book_title,
            created_at=reaction.created_at,
            seen=reaction.seen_at is not None,
        )
        for reaction, nickname, book_title in rows
    ]


@router.post(
    "/family/children/{child_id}/cheers/seen",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def mark_child_cheers_seen(child_id: UUID, session: DBSessionDep, actor: Parent):
    child = await family.get_child(session, actor, child_id)
    await cheers.mark_seen(session, child.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/family/children/{child_id}/cheers/{cheer_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_child_cheer(
    child_id: UUID, cheer_id: UUID, session: DBSessionDep, actor: Parent
):
    """A parent removes a cheer before or after their child sees it."""
    child = await family.get_child(session, actor, child_id)
    await cheers.delete_cheer(session, child.id, cheer_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
