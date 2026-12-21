"""Data access for reading passports and the booklists they follow."""

from collections.abc import Collection as CollectionOf
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import case, column, delete, exists, select, table
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload, selectinload

from app.models.booklist import BookList
from app.models.booklist_work_association import BookListItem
from app.models.collection import Collection
from app.models.collection_item import CollectionItem
from app.models.edition import Edition
from app.models.labelset import LabelSet, RecommendStatus
from app.models.reading_passport import ReadingPassport, ReadingPassportStamp
from app.models.work import Work

_recommendable = table(
    "recommendable_editions",
    column("work_id"),
    column("labelset_id"),
    column("recommend_status", LabelSet.__table__.c.recommend_status.type),
    column("hue_keys"),
)


@dataclass(frozen=True)
class PassportBook:
    work_id: int
    title: str
    authors: str
    isbn: str | None
    cover_url: str | None


@dataclass(frozen=True)
class BookProfile:
    hues: frozenset[str]
    summary: str | None
    recommendable: bool


async def get_booklist_by_slug(db: AsyncSession, slug: str) -> BookList | None:
    result = await db.scalars(
        select(BookList).where(BookList.slug == slug).options(raiseload("*"))
    )
    return result.one_or_none()


async def get_booklist(db: AsyncSession, booklist_id: UUID) -> BookList | None:
    result = await db.scalars(
        select(BookList).where(BookList.id == booklist_id).options(raiseload("*"))
    )
    return result.one_or_none()


async def create_passport(
    db: AsyncSession, *, code: str, booklist_id: UUID, school_id: UUID | None
) -> ReadingPassport | None:
    """Create a passport, or return None when the code is already taken."""
    result = await db.scalars(
        insert(ReadingPassport)
        .values(code=code, booklist_id=booklist_id, school_id=school_id)
        .on_conflict_do_nothing(index_elements=[ReadingPassport.code])
        .returning(ReadingPassport)
    )
    return result.one_or_none()


async def get_passport(
    db: AsyncSession, *, code: str, booklist_slug: str
) -> ReadingPassport | None:
    result = await db.scalars(
        select(ReadingPassport)
        .join(BookList, BookList.id == ReadingPassport.booklist_id)
        .where(ReadingPassport.code == code, BookList.slug == booklist_slug)
    )
    return result.one_or_none()


async def stamped_work_ids(db: AsyncSession, passport_id: UUID) -> set[int]:
    return set(
        await db.scalars(
            select(ReadingPassportStamp.work_id).where(
                ReadingPassportStamp.passport_id == passport_id
            )
        )
    )


async def add_stamps(
    db: AsyncSession, passport_id: UUID, work_ids: CollectionOf[int]
) -> None:
    if work_ids:
        await db.execute(
            insert(ReadingPassportStamp)
            .values([{"passport_id": passport_id, "work_id": w} for w in work_ids])
            .on_conflict_do_nothing()
        )


async def remove_stamps(
    db: AsyncSession, passport_id: UUID, work_ids: CollectionOf[int]
) -> None:
    await db.execute(
        delete(ReadingPassportStamp).where(
            ReadingPassportStamp.passport_id == passport_id,
            ReadingPassportStamp.work_id.in_(work_ids),
        )
    )


async def list_books(db: AsyncSession, booklist_id: UUID) -> list[PassportBook]:
    """The booklist in order, each with the list's chosen edition or one with a cover."""
    rows = (
        await db.execute(
            select(Work, BookListItem.info)
            .join(BookListItem, BookListItem.work_id == Work.id)
            .where(BookListItem.booklist_id == booklist_id)
            .order_by(BookListItem.order_id, Work.id)
            .options(raiseload("*"), selectinload(Work.authors))
        )
    ).all()
    chosen = [
        info["edition"] for _, info in rows if info and info.get("edition") is not None
    ]
    editions = {
        row.work_id: row
        for row in await db.execute(
            select(Edition.work_id, Edition.isbn, Edition.cover_url)
            .distinct(Edition.work_id)
            .where(Edition.work_id.in_([work.id for work, _ in rows]))
            .order_by(
                Edition.work_id,
                Edition.cover_url.is_(None),
                case((Edition.isbn.in_(chosen), 0), else_=1),
                Edition.isbn,
            )
        )
    }
    books = []
    for work, _ in rows:
        edition = editions.get(work.id)
        books.append(
            PassportBook(
                work_id=work.id,
                title=work.get_display_title(),
                authors=work.get_authors_string(),
                isbn=edition.isbn if edition else None,
                cover_url=edition.cover_url if edition else None,
            )
        )
    return books


async def get_profiles(
    db: AsyncSession, work_ids: CollectionOf[int]
) -> dict[int, BookProfile]:
    rows = await db.execute(
        select(
            _recommendable.c.work_id,
            _recommendable.c.hue_keys,
            _recommendable.c.recommend_status,
            LabelSet.huey_summary,
        )
        .join(LabelSet, LabelSet.id == _recommendable.c.labelset_id)
        .where(_recommendable.c.work_id.in_(work_ids))
    )
    return {
        row.work_id: BookProfile(
            hues=frozenset(row.hue_keys),
            summary=row.huey_summary,
            recommendable=row.recommend_status == RecommendStatus.GOOD,
        )
        for row in rows
    }


async def works_held_by_school(
    db: AsyncSession, school_id: UUID, work_ids: CollectionOf[int]
) -> set[int]:
    return set(
        await db.scalars(
            select(Work.id).where(
                Work.id.in_(work_ids),
                exists()
                .where(
                    Edition.work_id == Work.id,
                    CollectionItem.edition_isbn == Edition.isbn,
                    Collection.id == CollectionItem.collection_id,
                    Collection.school_id == school_id,
                )
                .correlate(Work),
            )
        )
    )
