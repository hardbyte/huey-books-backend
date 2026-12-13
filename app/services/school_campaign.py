"""Personalised one-off email campaigns to school staff.

A campaign is a reviewed recipient manifest (one row per user, with the
per-school merge fields) and an HTML template. Each recipient gets one rendered
email queued through the outbox as marketing mail with one-click unsubscribe.

Queuing is idempotent per campaign and user: every outbox row carries the
correlation id ``campaign:<name>:<user id>``, and a rerun skips users who
already have one. Recipient state is re-read at queue time, so anyone who has
unsubscribed, been deactivated or lost their email since the manifest was
built is skipped.

A template can ask a yes/no question with ``$<question>_yes_url`` and
``$<question>_no_url`` placeholders. Each is filled with a signed link that
records that recipient's answer as an event when clicked; the latest answer
counts.
"""

import re
from dataclasses import dataclass, field
from html import escape
from string import Template
from typing import Iterable, Literal, Optional, Union
from uuid import UUID

from jose import jwt
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from structlog import get_logger

from app.config import get_settings
from app.models.event import Event
from app.models.event_outbox import EventOutbox
from app.models.service_account import ServiceAccount
from app.models.user import User
from app.repositories.event_repository import event_repository
from app.schemas.sendgrid import SendGridEmailData
from app.services.broadcast import FROM_NAME, unsubscribe_headers, unsubscribe_url
from app.services.email_notification import (
    EmailType,
    create_email_notification_service,
    trigger_email_delivery,
)

logger = get_logger()

CAMPAIGN_NAME = re.compile(r"[a-z0-9][a-z0-9-]{2,63}")
RESPONSE_FIELD = re.compile(r"(?P<question>[a-z][a-z0-9]*)_(?P<answer>yes|no)_url")
RESPONSE_EVENT_TITLE = "Campaign response"

_ALGORITHM = "HS256"
_RESPONSE_PURPOSE = "campaign_response"

SkipReason = Literal[
    "already_queued", "missing_user", "inactive", "no_email", "opted_out"
]


@dataclass(frozen=True)
class CampaignRecipient:
    user_id: UUID
    merge_fields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RenderedEmail:
    user_id: UUID
    to_email: str
    subject: str
    html: str


@dataclass
class CampaignResult:
    queued: list[RenderedEmail] = field(default_factory=list)
    skipped: dict[UUID, SkipReason] = field(default_factory=dict)


@dataclass(frozen=True)
class CampaignResponse:
    campaign: str
    user_id: UUID
    question: str
    answer: Literal["yes", "no"]
    test: bool = False

    @property
    def other_answer(self) -> "CampaignResponse":
        answer = "no" if self.answer == "yes" else "yes"
        return CampaignResponse(
            self.campaign, self.user_id, self.question, answer, self.test
        )


def make_response_token(response: CampaignResponse) -> str:
    return jwt.encode(
        {
            "sub": str(response.user_id),
            "purpose": _RESPONSE_PURPOSE,
            "campaign": response.campaign,
            "question": response.question,
            "answer": response.answer,
            "test": response.test,
        },
        get_settings().SECRET_KEY,
        algorithm=_ALGORITHM,
    )


def verify_response_token(token: str) -> Optional[CampaignResponse]:
    try:
        claims = jwt.decode(token, get_settings().SECRET_KEY, algorithms=[_ALGORITHM])
        if claims.get("purpose") != _RESPONSE_PURPOSE:
            return None
        if claims.get("answer") not in ("yes", "no"):
            return None
        return CampaignResponse(
            campaign=claims["campaign"],
            user_id=UUID(claims["sub"]),
            question=claims["question"],
            answer=claims["answer"],
            test=bool(claims.get("test")),
        )
    except Exception:
        return None


def response_url(response: CampaignResponse) -> str:
    base = get_settings().WRIVETED_API_BASE_URL.rstrip("/")
    return f"{base}/v1/email/respond?token={make_response_token(response)}"


def response_links(
    template: str, campaign: str, user_id: UUID, test: bool
) -> dict[str, str]:
    """Signed answer links for every ``$<question>_<yes|no>_url`` in a template."""
    links = {}
    for identifier in Template(template).get_identifiers():
        match = RESPONSE_FIELD.fullmatch(identifier)
        if match:
            links[identifier] = response_url(
                CampaignResponse(
                    campaign, user_id, match["question"], match["answer"], test
                )
            )
    return links


def latest_answer(db: Session, response: CampaignResponse) -> Optional[str]:
    return db.scalar(
        select(Event.info["answer"].astext)
        .where(
            Event.title == RESPONSE_EVENT_TITLE,
            Event.user_id == response.user_id,
            Event.info["campaign"].astext == response.campaign,
            Event.info["question"].astext == response.question,
        )
        .order_by(Event.timestamp.desc())
        .limit(1)
    )


def record_response(
    db: Session, response: CampaignResponse, user_agent: Optional[str] = None
) -> None:
    """Record a recipient's answer as an event; repeating the latest is a no-op.

    The user agent is kept so answers submitted by link scanners that run
    JavaScript can be filtered out when reading results. Answers from test
    sends are never recorded, so a reviewer clicking a test email can't
    answer on the real recipient's behalf.
    """
    if response.test:
        return
    user = db.get(User, response.user_id)
    if user is None or latest_answer(db, response) == response.answer:
        return
    event_repository.create(
        session=db,
        title=RESPONSE_EVENT_TITLE,
        description=f"Answered {response.answer} to {response.question}",
        info={
            "campaign": response.campaign,
            "question": response.question,
            "answer": response.answer,
            "user_agent": (user_agent or "")[:300],
        },
        school=getattr(user, "school", None),
        account=user,
    )
    logger.info(
        "Campaign response recorded",
        campaign=response.campaign,
        question=response.question,
        answer=response.answer,
    )


def correlation_id(campaign: str, user_id: UUID) -> str:
    if not CAMPAIGN_NAME.fullmatch(campaign):
        raise ValueError(
            f"Campaign name {campaign!r} must be 3-64 lowercase letters, digits "
            "or hyphens."
        )
    return f"campaign:{campaign}:{user_id}"


def render(template: str, merge_fields: dict[str, str], unsubscribe_link: str) -> str:
    """Fill ``$name`` placeholders with HTML-escaped values.

    ``$unsubscribe_url`` is always provided. A placeholder with no value raises
    ``KeyError`` so a half-filled email can never be queued.
    """
    values = {key: escape(str(value)) for key, value in merge_fields.items()}
    values["unsubscribe_url"] = escape(unsubscribe_link)
    return Template(template).substitute(values)


def _skip_reason(user: Optional[User]) -> Optional[SkipReason]:
    if user is None:
        return "missing_user"
    if not user.is_active:
        return "inactive"
    if not user.email:
        return "no_email"
    if user.marketing_opt_out:
        return "opted_out"
    return None


def _already_queued(db: Session, campaign: str, user_ids: list[UUID]) -> set[UUID]:
    if not user_ids:
        return set()
    wanted = {correlation_id(campaign, user_id): user_id for user_id in user_ids}
    found = db.scalars(
        select(EventOutbox.correlation_id).where(
            EventOutbox.correlation_id.in_(list(wanted))
        )
    ).all()
    return {wanted[value] for value in found}


def prepare(
    db: Session,
    *,
    campaign: str,
    subject_template: str,
    html_template: str,
    recipients: Iterable[CampaignRecipient],
    test: bool = False,
) -> CampaignResult:
    """Render every eligible recipient's email without queuing anything.

    ``test`` renders answer links that show the confirmation page but record
    nothing, for emails sent to reviewers instead of their recipient.
    """
    recipients = list(recipients)
    user_ids = [recipient.user_id for recipient in recipients]
    if len(set(user_ids)) != len(user_ids):
        raise ValueError("Each user may appear only once in a campaign manifest.")

    users = {
        user.id: user
        for user in db.scalars(select(User).where(User.id.in_(user_ids))).all()
    }
    queued_before = _already_queued(db, campaign, user_ids)
    result = CampaignResult()
    for recipient in recipients:
        if recipient.user_id in queued_before:
            result.skipped[recipient.user_id] = "already_queued"
            continue
        user = users.get(recipient.user_id)
        reason = _skip_reason(user)
        if reason:
            result.skipped[recipient.user_id] = reason
            continue
        fields = {
            **response_links(html_template, campaign, user.id, test),
            **recipient.merge_fields,
        }
        result.queued.append(
            RenderedEmail(
                user_id=user.id,
                to_email=user.email,
                subject=Template(subject_template).substitute(recipient.merge_fields),
                html=render(html_template, fields, unsubscribe_url(user.id)),
            )
        )
    return result


def queue(
    db: Session,
    *,
    campaign: str,
    emails: list[RenderedEmail],
    account: Optional[Union[ServiceAccount, User]] = None,
) -> int:
    """Queue rendered emails in one transaction and nudge delivery.

    A transaction-scoped advisory lock per campaign serialises overlapping
    runs, and the already-queued check is repeated under it, so two runs
    can't both queue the same user. Returns how many emails were queued.
    """
    settings = get_settings()
    service = create_email_notification_service()
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(f"campaign:{campaign}")))
    )
    queued_meanwhile = _already_queued(db, campaign, [e.user_id for e in emails])
    emails = [e for e in emails if e.user_id not in queued_meanwhile]
    for email in emails:
        service.send_email_via_outbox_sync(
            db,
            SendGridEmailData(
                from_email=settings.BROADCAST_FROM_EMAIL,
                from_name=FROM_NAME,
                reply_to=settings.BROADCAST_REPLY_TO,
                to_emails=[email.to_email],
                subject=email.subject,
                html_content=email.html,
                headers=unsubscribe_headers(email.user_id),
            ),
            email_type=EmailType.MARKETING,
            user_id=str(email.user_id),
            correlation_id=correlation_id(campaign, email.user_id),
        )
    if emails:
        event_repository.create(
            session=db,
            title="Campaign sent",
            description=f"Campaign {campaign} queued to {len(emails)} users",
            info={"campaign": campaign, "recipients": len(emails)},
            account=account,
            commit=False,
        )
    db.commit()
    if emails:
        trigger_email_delivery()
    logger.info("Campaign queued", campaign=campaign, recipients=len(emails))
    return len(emails)


def queue_test(db: Session, *, email: RenderedEmail, to_email: str) -> None:
    """Queue one rendered email to a reviewer instead of its recipient.

    Test sends carry no campaign correlation id, so they never count as the
    recipient's campaign email. The caller commits.
    """
    settings = get_settings()
    create_email_notification_service().send_email_via_outbox_sync(
        db,
        SendGridEmailData(
            from_email=settings.BROADCAST_FROM_EMAIL,
            from_name=FROM_NAME,
            reply_to=settings.BROADCAST_REPLY_TO,
            to_emails=[to_email],
            subject=f"[Test] {email.subject}",
            html_content=email.html,
        ),
        email_type=EmailType.MARKETING,
    )
