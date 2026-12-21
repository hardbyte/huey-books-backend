"""Reading passports: tick off a booklist, celebrate milestones, suggest what's next."""

import re
import secrets
from collections import Counter
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.models.reading_passport import ReadingPassport
from app.repositories import reading_passport as passports
from app.repositories.reading_passport import PassportBook

logger = get_logger()

MILESTONES = (5, 10, 20)
SUGGESTION_COUNT = 3

# Two words and four digits: about 26 bits, easy to copy into a school diary.
ADJECTIVES = """
amber brave breezy bright bubbly calm cheery clever cosmic cosy curious daring
dazzling eager electric epic fearless friendly gentle giant gleaming golden happy
hidden jolly jumpy kind lively lucky magic mellow merry mighty misty nimble noble
polite proud quick quiet quirky rapid royal shiny silver snowy speedy starry
stormy sunny super swift tiny turbo velvet wandering warm wild wise witty zesty
""".split()
ANIMALS = """
alpaca axolotl badger bandicoot beaver bilby bison camel cheetah cockatoo condor
dingo dolphin dragon echidna eagle emu falcon ferret finch fox gecko gibbon giraffe
griffin hedgehog heron iguana jaguar kakapo kangaroo kea kiwi koala lemur leopard
llama lynx magpie meerkat moose narwhal numbat ocelot octopus orca otter owl panda
panther parrot pelican penguin phoenix platypus puffin quokka quoll raven robin seal
tiger toucan tuatara turtle walrus wolf wombat yak zebra
""".split()


def generate_code() -> str:
    return "-".join(
        (
            secrets.choice(ADJECTIVES),
            secrets.choice(ANIMALS),
            f"{secrets.randbelow(10_000):04d}",
        )
    )


def normalize_code(value: object) -> str | None:
    """Accept a code however it was typed: spaces, capitals or missing hyphens."""
    if not isinstance(value, str):
        return None
    parts = re.findall(r"[a-z]+|\d+", value.lower())
    return "-".join(parts)[:40] or None


async def open_passport(
    db: AsyncSession, *, booklist_slug: str, code: object
) -> dict[str, Any]:
    normalized = normalize_code(code)
    if normalized is None:
        return {"status": "no_code"}
    passport = await passports.get_passport(
        db, code=normalized, booklist_slug=booklist_slug
    )
    if passport is None:
        return {"status": "not_found"}
    return await _describe(db, passport)


async def create_passport(
    db: AsyncSession, *, booklist_slug: str, school_id: UUID | None
) -> dict[str, Any]:
    booklist = await passports.get_booklist_by_slug(db, booklist_slug)
    if booklist is None:
        raise ValueError("Passport booklist not found")
    for _ in range(5):
        passport = await passports.create_passport(
            db, code=generate_code(), booklist_id=booklist.id, school_id=school_id
        )
        if passport is not None:
            return await _describe(db, passport)
    raise RuntimeError("Could not allocate a passport code")


async def stamp_books(
    db: AsyncSession, *, booklist_slug: str, code: object, work_ids: object
) -> dict[str, Any]:
    """Mark books as read. Only books on the passport's list count."""
    passport = await _require(db, booklist_slug, code)
    on_list = {book.work_id for book in await _books(db, passport)}
    before = await passports.stamped_work_ids(db, passport.id) & on_list
    added = (_parse_ids(work_ids) & on_list) - before
    await passports.add_stamps(db, passport.id, added)
    crossed = [m for m in MILESTONES if len(before) < m <= len(before) + len(added)]
    return await _describe(
        db, passport, just_read=added, milestone=max(crossed, default=0)
    )


async def unstamp_books(
    db: AsyncSession, *, booklist_slug: str, code: object, work_ids: object
) -> dict[str, Any]:
    passport = await _require(db, booklist_slug, code)
    await passports.remove_stamps(db, passport.id, _parse_ids(work_ids))
    return await _describe(db, passport)


async def suggest_books(
    db: AsyncSession, *, booklist_slug: str, code: object, liked_work_id: object
) -> dict[str, Any]:
    """Suggest unread books from the list.

    ``reason`` says what the suggestions are based on so the chat never claims a
    likeness that isn't there: ``liked`` and ``history`` share hues with the liked
    book or with everything read so far, ``next`` is simply the next books on the
    list, and ``none`` means nothing suitable is left.
    """
    passport = await _require(db, booklist_slug, code)
    books = await _books(db, passport)
    read = await passports.stamped_work_ids(db, passport.id)
    unread = [book for book in books if book.work_id not in read]
    profiles = await passports.get_profiles(db, [book.work_id for book in books])
    candidates = [
        book
        for book in unread
        if book.work_id in profiles and profiles[book.work_id].recommendable
    ]
    held: set[int] = set()
    if passport.school_id is not None:
        held = await passports.works_held_by_school(
            db, passport.school_id, [book.work_id for book in candidates]
        )

    liked = next((b for b in books if b.work_id in _parse_ids(liked_work_id)), None)
    anchors = [("liked", [liked.work_id])] if liked else []
    anchors.append(("history", [b.work_id for b in books if b.work_id in read]))

    reason, chosen = "next" if candidates else "none", candidates
    for name, work_ids in anchors:
        weights = Counter(
            hue for w in work_ids if w in profiles for hue in profiles[w].hues
        )
        scores = {
            book.work_id: sum(weights[hue] for hue in profiles[book.work_id].hues)
            for book in candidates
        }
        matches = [book for book in candidates if scores[book.work_id] > 0]
        if matches:
            reason = name
            chosen = sorted(
                matches, key=lambda b: (-scores[b.work_id], b.work_id not in held)
            )
            break
    else:
        chosen = sorted(candidates, key=lambda b: b.work_id not in held)

    return {
        "reason": reason,
        "liked_title": liked.title if liked else None,
        "books": [
            {
                "isbn": book.isbn,
                "edition_isbn": book.isbn,
                "display_title": book.title,
                "authors_string": book.authors,
                "summary": profiles[book.work_id].summary,
                "cover_url": book.cover_url,
            }
            for book in chosen[:SUGGESTION_COUNT]
        ],
    }


async def _require(
    db: AsyncSession, booklist_slug: str, code: object
) -> ReadingPassport:
    normalized = normalize_code(code)
    passport = normalized and await passports.get_passport(
        db, code=normalized, booklist_slug=booklist_slug
    )
    if not passport:
        raise ValueError("Reading passport not found")
    return passport


async def _books(db: AsyncSession, passport: ReadingPassport) -> list[PassportBook]:
    return await passports.list_books(db, passport.booklist_id)


async def _describe(
    db: AsyncSession,
    passport: ReadingPassport,
    *,
    just_read: set[int] | None = None,
    milestone: int = 0,
) -> dict[str, Any]:
    """The passport as chat variables, including ready-made answer options."""
    books = await _books(db, passport)
    booklist = await passports.get_booklist(db, passport.booklist_id)
    stamped = await passports.stamped_work_ids(db, passport.id)
    read = [book for book in books if book.work_id in stamped]
    count = len(read)
    next_milestone = next((m for m in MILESTONES if count < m <= len(books)), None)
    return {
        "status": "open",
        "code": passport.code,
        "title": booklist.name if booklist else "",
        "milestone": milestone,
        "read_count": count,
        "total": len(books),
        "remaining": len(books) - count,
        "next_milestone": next_milestone or 0,
        "read": [_option(book) for book in read],
        "unread": [_option(book) for book in books if book.work_id not in stamped],
        # Without covers these stay small enough to leave the celebration in view.
        "just_read": [
            {"value": str(b.work_id), "label": b.title}
            for b in books
            if b.work_id in (just_read or set())
        ],
        "just_read_count": len(just_read or ()),
    }


def _option(book: PassportBook) -> dict[str, Any]:
    return {
        "value": str(book.work_id),
        "label": book.title,
        "description": book.authors,
        "image_url": book.cover_url,
    }


def _parse_ids(value: object) -> set[int]:
    """Read the chat's comma-separated answer, ignoring anything that isn't an id."""
    if not isinstance(value, (str, int)):
        return set()
    return {
        int(part)
        for part in str(value).split(",")
        if part.strip().isdecimal() and len(part.strip()) < 10
    }
