"""Booklists a library brings itself, and promoting one in its own Bookbot.

A promotion is stored as the library's own school-scoped campaign, so it follows
the same precedence and date-window rules as every other campaign.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.models.booklist import BookList
from app.models.campaign import Campaign
from app.models.cms import ContentVisibility
from app.models.labelset import RecommendStatus
from app.models.school import School
from app.models.user import User
from app.models.work import Work
from app.repositories import library_booklists as repository
from app.repositories.library_booklists import BookFacts
from app.repositories.organisation_repository import organisation_repository
from app.schemas.library_booklists import (
    MAX_BOOKLIST_ITEMS,
    BooklistMatchResult,
    BooklistRow,
    BooklistRowMatch,
    BookReadiness,
    LibraryBook,
    LibraryBooklistCreate,
    LibraryBooklistDetail,
    LibraryBooklists,
    LibraryBooklistSummary,
    LibraryBooklistUpdate,
    Promotion,
    PromotionStatus,
    PromotionUpdate,
)
from app.services.editions import get_definitive_isbn
from app.services.library_chat import settings_for_library
from app.services.organisation_workspace import resolve_library
from app.services.workspace_errors import WorkspaceInvalid, WorkspaceNotFound

logger = get_logger()

_ARTICLES = ("the ", "a ", "an ")
_UNMATCHED = "unmatched_books"


def _promotion_slug(library: School) -> str:
    """One promotion per library, enforced by the unique campaign slug."""
    return f"library-booklist-{library.school_uuid}"


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _naive_utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC).replace(tzinfo=None) if value else None


def _normalise(value: str) -> str:
    return " ".join(re.sub(r"[^\w\s]|_", "", value.casefold()).split())


def _title_key(title: str) -> str:
    key = _normalise(title)
    for article in _ARTICLES:
        if key.startswith(article):
            return key.removeprefix(article)
    return key


def _title_variants(title: str) -> set[str]:
    """Spellings to look up: catalogues differ on where the leading article goes."""
    lowered = " ".join(title.lower().split())
    bare = lowered
    for article in _ARTICLES:
        if lowered.startswith(article):
            bare = lowered.removeprefix(article)
            break
    variants = {lowered, bare, *(f"{article}{bare}" for article in _ARTICLES)}
    return variants | {variant.replace("’", "'") for variant in variants}


def _author_matches(work: Work, author: str) -> bool:
    wanted = set(_normalise(author).split())
    return any(
        surname and set(surname.split()) <= wanted
        for surname in (_normalise(item.last_name or "") for item in work.authors)
    )


def _definitive_isbn(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return get_definitive_isbn(value)
    except (AssertionError, ValueError, TypeError):
        return None


def _readiness(facts: BookFacts, *, library_only: bool) -> BookReadiness:
    if facts.recommend_status is None:
        return "needs_labels"
    if facts.recommend_status != RecommendStatus.GOOD:
        return "not_recommended"
    if facts.min_age is None or facts.max_age is None:
        return "needs_labels"
    if facts.cover_url is None:
        return "needs_cover"
    if library_only and not facts.held:
        return "not_held"
    return "ready"


async def _describe(
    session: AsyncSession, library: School, work_ids: Iterable[int]
) -> dict[int, LibraryBook]:
    ids = set(work_ids)
    if not ids:
        return {}
    policy = await settings_for_library(session, library)
    library_only = policy.catalogue_policy == "library_only"
    facts = await repository.book_facts(session, library.school_uuid, ids)
    return {
        work_id: LibraryBook(
            work_id=work_id,
            title=item.work.get_display_title(),
            authors=item.work.get_authors_string(),
            isbn=item.isbn,
            cover_url=item.cover_url,
            min_age=item.min_age,
            max_age=item.max_age,
            readiness=_readiness(item, library_only=library_only),
        )
        for work_id, item in facts.items()
    }


def _promotion(campaign: Campaign | None) -> Promotion | None:
    if campaign is None or campaign.booklist_id is None or not campaign.is_active:
        return None
    now = _utcnow()
    status: PromotionStatus = "active"
    if campaign.active_until and campaign.active_until < now:
        status = "ended"
    elif campaign.active_from and campaign.active_from > now:
        status = "scheduled"
    return Promotion(
        booklist_id=campaign.booklist_id,
        mode=campaign.bias_mode,
        active_from=campaign.active_from,
        active_until=campaign.active_until,
        status=status,
    )


def _summary_fields(booklist: BookList, book_count: int) -> dict:
    return {
        "id": booklist.id,
        "name": booklist.name,
        "description": (booklist.info or {}).get("description"),
        "book_count": book_count,
        "updated_at": booklist.updated_at,
    }


async def _detail(
    session: AsyncSession, library: School, booklist: BookList
) -> LibraryBooklistDetail:
    work_ids = await repository.ordered_work_ids(session, booklist.id)
    books = await _describe(session, library, work_ids)
    return LibraryBooklistDetail(
        **_summary_fields(booklist, len(work_ids)),
        books=[books[work_id] for work_id in work_ids if work_id in books],
        unmatched=(booklist.info or {}).get(_UNMATCHED, []),
    )


async def _require_booklist(
    session: AsyncSession, library: School, booklist_id: UUID, *, lock: bool = False
) -> BookList:
    booklist = await repository.get_booklist(
        session, library.id, booklist_id, lock=lock
    )
    if booklist is None:
        raise WorkspaceNotFound("Booklist not found in this library")
    return booklist


async def _require_works(session: AsyncSession, work_ids: Sequence[int]) -> None:
    if work_ids and set(work_ids) - await repository.existing_work_ids(
        session, work_ids
    ):
        raise WorkspaceInvalid("Some of these books are no longer in the catalogue")


def _stored_rows(rows: Sequence[BooklistRow]) -> list[dict]:
    return [row.model_dump(exclude_none=True) for row in rows]


async def list_booklists(
    session: AsyncSession, actor: User, library_uuid: UUID
) -> LibraryBooklists:
    library = (await resolve_library(session, actor, library_uuid)).library
    booklists = await repository.list_booklists(session, library.id)
    campaign = await repository.get_campaign_by_slug(session, _promotion_slug(library))
    return LibraryBooklists(
        data=[
            LibraryBooklistSummary(**_summary_fields(item, item.book_count))
            for item in booklists
        ],
        promotion=_promotion(campaign),
    )


async def match_rows(
    session: AsyncSession, actor: User, library_uuid: UUID, rows: Sequence[BooklistRow]
) -> BooklistMatchResult:
    """Find each row in the shared catalogue: by ISBN first, then title and author."""
    library = (
        await resolve_library(session, actor, library_uuid, "catalogue_write")
    ).library
    isbns = [_definitive_isbn(row.isbn) for row in rows]
    by_isbn = await repository.work_ids_by_isbn(session, {i for i in isbns if i})
    work_ids = [by_isbn.get(isbn) if isbn else None for isbn in isbns]

    titles = {
        variant
        for row, work_id in zip(rows, work_ids)
        if work_id is None and row.title
        for variant in _title_variants(row.title)
    }
    candidates: dict[str, list[Work]] = {}
    if titles:
        for work in await repository.works_by_title(session, titles):
            candidates.setdefault(_title_key(work.title), []).append(work)
    options: list[list[int]] = []
    for row, work_id in zip(rows, work_ids):
        if work_id is not None:
            options.append([work_id])
            continue
        same_title = candidates.get(_title_key(row.title), []) if row.title else []
        if row.author:
            same_title = [w for w in same_title if _author_matches(w, row.author)]
        elif len(same_title) > 1:
            # Unrelated books share titles, so a bare title must be unambiguous.
            same_title = []
        options.append([work.id for work in same_title])

    books = await _describe(session, library, (i for ids in options for i in ids))
    data = []
    for row, work_id, ids in zip(rows, work_ids, options):
        # Duplicate catalogue records are common; choose one Huey can recommend.
        found = sorted(
            (books[i] for i in ids if i in books),
            key=lambda book: (book.readiness != "ready", book.work_id),
        )
        data.append(
            BooklistRowMatch(
                row=row,
                matched_by=None
                if not found
                else ("isbn" if work_id is not None else "title"),
                book=found[0] if found else None,
            )
        )
    return BooklistMatchResult(data=data)


async def create_booklist(
    session: AsyncSession, actor: User, library_uuid: UUID, data: LibraryBooklistCreate
) -> LibraryBooklistDetail:
    library = (
        await resolve_library(session, actor, library_uuid, "catalogue_write")
    ).library
    work_ids = list(dict.fromkeys(data.work_ids))
    await _require_works(session, work_ids)
    booklist = await repository.create_booklist(
        session,
        library.id,
        data.name,
        {
            "description": data.description,
            _UNMATCHED: _stored_rows(data.unmatched),
        },
    )
    await repository.change_items(session, booklist.id, add=work_ids)
    await session.commit()
    logger.info(
        "Library booklist created",
        actor_id=str(actor.id),
        library_uuid=str(library_uuid),
        booklist_id=str(booklist.id),
        books=len(work_ids),
        unmatched=len(data.unmatched),
    )
    return await _detail(session, library, booklist)


async def read_booklist(
    session: AsyncSession, actor: User, library_uuid: UUID, booklist_id: UUID
) -> LibraryBooklistDetail:
    library = (await resolve_library(session, actor, library_uuid)).library
    booklist = await _require_booklist(session, library, booklist_id)
    return await _detail(session, library, booklist)


async def update_booklist(
    session: AsyncSession,
    actor: User,
    library_uuid: UUID,
    booklist_id: UUID,
    data: LibraryBooklistUpdate,
) -> LibraryBooklistDetail:
    library = (
        await resolve_library(session, actor, library_uuid, "catalogue_write")
    ).library
    booklist = await _require_booklist(session, library, booklist_id, lock=True)
    current = await repository.ordered_work_ids(session, booklist.id)
    remaining = set(current) - set(data.remove_work_ids)
    added = [i for i in dict.fromkeys(data.add_work_ids) if i not in remaining]
    if len(remaining) + len(added) > MAX_BOOKLIST_ITEMS:
        raise WorkspaceInvalid(f"A booklist holds up to {MAX_BOOKLIST_ITEMS} books")
    await _require_works(session, added)
    await repository.change_items(
        session, booklist.id, add=added, remove=data.remove_work_ids
    )
    if data.name is not None:
        booklist.name = data.name
    info = dict(booklist.info or {})
    if "description" in data.model_fields_set:
        info["description"] = data.description
    if data.unmatched is not None:
        info[_UNMATCHED] = _stored_rows(data.unmatched)
    booklist.info = info
    booklist.updated_at = _utcnow()
    await session.commit()
    logger.info(
        "Library booklist updated",
        actor_id=str(actor.id),
        library_uuid=str(library_uuid),
        booklist_id=str(booklist_id),
        added=len(added),
        removed=len(current) - len(remaining),
    )
    return await _detail(session, library, booklist)


async def delete_booklist(
    session: AsyncSession, actor: User, library_uuid: UUID, booklist_id: UUID
) -> None:
    access = await resolve_library(session, actor, library_uuid, "catalogue_write")
    library = access.library
    booklist = await _require_booklist(session, library, booklist_id, lock=True)
    campaign = await repository.get_campaign_by_slug(session, _promotion_slug(library))
    if campaign is not None and campaign.booklist_id == booklist.id:
        # Deleting a promoted list changes the Bookbot, so it needs that permission too.
        access.require("manage_details")
        await session.delete(campaign)
    await session.delete(booklist)
    await session.commit()
    logger.info(
        "Library booklist deleted",
        actor_id=str(actor.id),
        library_uuid=str(library_uuid),
        booklist_id=str(booklist_id),
    )


async def promote_booklist(
    session: AsyncSession, actor: User, library_uuid: UUID, data: PromotionUpdate
) -> Promotion:
    await resolve_library(session, actor, library_uuid, "manage_details")
    # Serialises concurrent first promotions, which would collide on the slug.
    library = await organisation_repository.get_library(
        session, library_uuid, lock=True
    )
    if library is None:
        raise WorkspaceNotFound("Library not found")
    booklist = await _require_booklist(session, library, data.booklist_id)
    books = await _describe(
        session, library, await repository.ordered_work_ids(session, booklist.id)
    )
    if not any(book.readiness == "ready" for book in books.values()):
        raise WorkspaceInvalid(
            "Huey can’t recommend any of the books on this list yet, so promoting it would have no effect"
        )
    slug = _promotion_slug(library)
    campaign = await repository.get_campaign_by_slug(session, slug)
    if campaign is None:
        campaign = Campaign(slug=slug, created_by=actor.id)
        session.add(campaign)
    campaign.name = f"{library.name}: {booklist.name}"[:200]
    campaign.booklist_id = booklist.id
    campaign.bias_mode = data.mode
    campaign.school_id = library.id
    campaign.school_ids = [library.id]
    campaign.visibility = ContentVisibility.SCHOOL
    campaign.is_active = True
    campaign.active_from = _naive_utc(data.active_from)
    campaign.active_until = _naive_utc(data.active_until)
    await session.commit()
    await session.refresh(campaign)
    logger.info(
        "Library booklist promoted",
        actor_id=str(actor.id),
        library_uuid=str(library_uuid),
        booklist_id=str(data.booklist_id),
        mode=data.mode.value,
    )
    promotion = _promotion(campaign)
    assert promotion is not None
    return promotion


async def stop_promotion(
    session: AsyncSession, actor: User, library_uuid: UUID
) -> None:
    library = (
        await resolve_library(session, actor, library_uuid, "manage_details")
    ).library
    campaign = await repository.get_campaign_by_slug(session, _promotion_slug(library))
    if campaign is None:
        return
    await session.delete(campaign)
    await session.commit()
    logger.info(
        "Library booklist promotion stopped",
        actor_id=str(actor.id),
        library_uuid=str(library_uuid),
    )
