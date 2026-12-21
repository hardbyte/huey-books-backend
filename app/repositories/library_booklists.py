"""Persistence for the booklists a library owns. Never commits."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload, selectinload

from app.models.booklist import BookList, ListSharingType, ListType
from app.models.booklist_work_association import BookListItem
from app.models.campaign import Campaign
from app.models.collection import Collection
from app.models.collection_item import CollectionItem
from app.models.edition import Edition
from app.models.labelset import LabelSet, RecommendStatus
from app.models.work import Work


@dataclass(frozen=True)
class BookFacts:
    """What decides whether Huey can recommend a work, read from live tables.

    Mirrors the ``recommendable_editions`` view, which lags by up to one refresh.
    """

    work: Work
    isbn: str | None
    cover_url: str | None
    recommend_status: RecommendStatus | None
    min_age: int | None
    max_age: int | None
    held: bool


def _owned_by(library_id: int):
    return (BookList.school_id == library_id, BookList.type == ListType.SCHOOL)


async def list_booklists(session: AsyncSession, library_id: int) -> list[BookList]:
    rows = await session.scalars(
        select(BookList)
        .where(*_owned_by(library_id))
        .options(noload(BookList.user))
        .order_by(BookList.updated_at.desc(), BookList.id)
    )
    return list(rows)


async def get_booklist(
    session: AsyncSession, library_id: int, booklist_id: UUID, *, lock: bool = False
) -> BookList | None:
    query = (
        select(BookList)
        .where(BookList.id == booklist_id, *_owned_by(library_id))
        .options(noload(BookList.user))
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update(of=BookList)
    return await session.scalar(query)


async def create_booklist(
    session: AsyncSession, library_id: int, name: str, info: dict
) -> BookList:
    booklist = BookList(
        name=name,
        type=ListType.SCHOOL,
        sharing=ListSharingType.PRIVATE,
        school_id=library_id,
        info=info,
    )
    session.add(booklist)
    await session.flush()
    return booklist


async def ordered_work_ids(session: AsyncSession, booklist_id: UUID) -> list[int]:
    return list(
        await session.scalars(
            select(BookListItem.work_id)
            .where(BookListItem.booklist_id == booklist_id)
            .order_by(BookListItem.order_id, BookListItem.work_id)
        )
    )


async def existing_work_ids(session: AsyncSession, work_ids: Iterable[int]) -> set[int]:
    return set(await session.scalars(select(Work.id).where(Work.id.in_(work_ids))))


async def change_items(
    session: AsyncSession,
    booklist_id: UUID,
    *,
    add: Sequence[int] = (),
    remove: Sequence[int] = (),
) -> None:
    """Remove then append works, leaving the remaining order untouched."""
    if remove:
        await session.execute(
            delete(BookListItem).where(
                BookListItem.booklist_id == booklist_id,
                BookListItem.work_id.in_(remove),
            )
        )
    if add:
        last = await session.scalar(
            select(func.max(BookListItem.order_id)).where(
                BookListItem.booklist_id == booklist_id
            )
        )
        start = 0 if last is None else last + 1
        session.add_all(
            BookListItem(booklist_id=booklist_id, work_id=work_id, order_id=position)
            for position, work_id in enumerate(add, start)
        )
    await session.flush()


async def work_ids_by_isbn(
    session: AsyncSession, isbns: Iterable[str]
) -> dict[str, int]:
    rows = await session.execute(
        select(Edition.isbn, Edition.work_id).where(
            Edition.isbn.in_(isbns), Edition.work_id.is_not(None)
        )
    )
    return {isbn: work_id for isbn, work_id in rows}


async def works_by_title(
    session: AsyncSession, lowered_titles: Iterable[str]
) -> list[Work]:
    rows = await session.scalars(
        select(Work)
        .where(func.lower(Work.title).in_(lowered_titles))
        .options(noload("*"), selectinload(Work.authors))
        .order_by(Work.id)
    )
    return list(rows)


async def book_facts(
    session: AsyncSession, library_uuid: UUID, work_ids: Iterable[int]
) -> dict[int, BookFacts]:
    latest = (
        select(
            LabelSet.work_id,
            LabelSet.recommend_status,
            LabelSet.min_age,
            LabelSet.max_age,
        )
        .distinct(LabelSet.work_id)
        .where(LabelSet.work_id.in_(work_ids))
        .order_by(LabelSet.work_id, LabelSet.id.desc())
        .subquery()
    )
    edition = (
        select(Edition.work_id, Edition.isbn, Edition.cover_url)
        .distinct(Edition.work_id)
        .where(Edition.work_id.in_(work_ids))
        .order_by(Edition.work_id, Edition.cover_url.is_(None), Edition.isbn)
        .subquery()
    )
    held_edition = Edition.__table__.alias("held_edition")
    held = (
        select(literal(1))
        .select_from(CollectionItem)
        .join(held_edition, held_edition.c.isbn == CollectionItem.edition_isbn)
        .join(Collection, Collection.id == CollectionItem.collection_id)
        .where(held_edition.c.work_id == Work.id, Collection.school_id == library_uuid)
        .correlate(Work)
        .exists()
    )
    rows = await session.execute(
        select(
            Work,
            edition.c.isbn,
            edition.c.cover_url,
            latest.c.recommend_status,
            latest.c.min_age,
            latest.c.max_age,
            held.label("held"),
        )
        .outerjoin(latest, latest.c.work_id == Work.id)
        .outerjoin(edition, edition.c.work_id == Work.id)
        .where(Work.id.in_(work_ids))
        .options(noload("*"), selectinload(Work.authors))
    )
    return {row.Work.id: BookFacts(*row) for row in rows}


async def get_campaign_by_slug(session: AsyncSession, slug: str) -> Campaign | None:
    return await session.scalar(
        select(Campaign)
        .where(Campaign.slug == slug)
        .execution_options(populate_existing=True)
    )
