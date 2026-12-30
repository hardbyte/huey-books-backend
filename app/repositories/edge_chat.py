"""What the student chat outside this service reads, and the chats it returns."""

from uuid import UUID

from sqlalchemy import and_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.cms import (
    ChatTheme,
    ContentVisibility,
    CMSContent,
    ConversationHistory,
    ConversationSession,
    FlowDefinition,
)
from app.models.event import Event
from app.models.hue import Hue
from app.models.reading_ability import ReadingAbility
from app.models.service_account import ServiceAccount

SOURCE = "edge"

# Works are compared and sent in groups of this many ids, so that one changed
# label doesn't resend the catalogue.
WORKS_PER_BUCKET = 500

# Matches what /recommend returns for the same work.
_WORKS = """
    SELECT m.work_id AS id, m.cover_edition_isbn AS isbn, m.cover_url, m.min_age, m.max_age,
           m.recommend_status = 'GOOD' AS good, coalesce(l.huey_summary, '') AS summary,
           coalesce(
               nullif(concat_ws(' ', e.leading_article, e.title), ''),
               nullif(concat_ws(' ', w.leading_article, w.title), ''),
               m.cover_edition_isbn
           ) AS title,
           coalesce((
               SELECT string_agg(concat_ws(' ', a.first_name, a.last_name), ', ' ORDER BY a.id)
               FROM author_work_association awa JOIN authors a ON a.id = awa.author_id
               WHERE awa.work_id = m.work_id
           ), '') AS authors,
           (SELECT coalesce(json_agg(json_build_object('key', h.key, 'name', h.name) ORDER BY h.key), '[]')
            FROM hues h WHERE h.key = ANY (m.hue_keys)) AS hues,
           (SELECT coalesce(json_agg(json_build_object('key', r.key, 'name', r.name) ORDER BY r.key), '[]')
            FROM reading_abilities r WHERE r.key = ANY (m.reading_ability_keys)) AS reading_abilities,
           m.recommend_status::text AS recommend_status
    FROM recommendable_editions m
    JOIN works w ON w.id = m.work_id
    JOIN editions e ON e.isbn = m.cover_edition_isbn
    JOIN labelsets l ON l.id = m.labelset_id
"""


async def _limit_runtime(db: AsyncSession) -> None:
    await db.execute(text("SET LOCAL statement_timeout = '30s'"))


async def work_digests(db: AsyncSession) -> dict[int, str]:
    await _limit_runtime(db)
    rows = await db.execute(
        text(f"""
            SELECT id / :size AS bucket, md5(string_agg(md5(work::text), '' ORDER BY id)) AS digest
            FROM ({_WORKS}) AS work GROUP BY 1
        """),
        {"size": WORKS_PER_BUCKET},
    )
    return {row.bucket: row.digest for row in rows}


async def works_in_bucket(db: AsyncSession, bucket: int) -> list[dict]:
    await _limit_runtime(db)
    rows = await db.execute(
        text(f"{_WORKS} WHERE m.work_id >= :first AND m.work_id < :last ORDER BY id"),
        {
            "first": bucket * WORKS_PER_BUCKET,
            "last": (bucket + 1) * WORKS_PER_BUCKET,
        },
    )
    return [dict(row) for row in rows.mappings()]


async def holdings(db: AsyncSession, library_uuid: UUID) -> list[tuple[int, bool]]:
    """Recommendable works the library holds, and whether it holds the
    recommended edition itself."""
    await _limit_runtime(db)
    rows = await db.execute(
        text("""
            SELECT m.work_id, bool_or(held.isbn = m.cover_edition_isbn) AS preferred
            FROM collections c
            JOIN collection_items i ON i.collection_id = c.id
            JOIN editions held ON held.isbn = i.edition_isbn
            JOIN recommendable_editions m ON m.work_id = held.work_id
            WHERE c.school_id = :library
            GROUP BY m.work_id ORDER BY m.work_id
        """),
        {"library": library_uuid},
    )
    return [(row.work_id, row.preferred) for row in rows]


async def published_flows(
    db: AsyncSession, flow_ids: set[UUID]
) -> list[FlowDefinition]:
    result = await db.scalars(
        select(FlowDefinition).where(
            FlowDefinition.id.in_(flow_ids),
            FlowDefinition.is_active.is_(True),
            FlowDefinition.is_published.is_(True),
        )
    )
    return list(result)


async def get_flow(db: AsyncSession, flow_id: UUID) -> FlowDefinition | None:
    return await db.get(FlowDefinition, flow_id)


async def library_link_flow_ids(db: AsyncSession) -> list[UUID]:
    result = await db.scalars(
        select(FlowDefinition.id)
        .where(
            FlowDefinition.info["library_link"].astext == "true",
            FlowDefinition.is_active.is_(True),
            FlowDefinition.is_published.is_(True),
        )
        .order_by(FlowDefinition.id)
    )
    return list(result)


async def shared_content(db: AsyncSession) -> list[CMSContent]:
    result = await db.scalars(
        select(CMSContent)
        .where(
            CMSContent.is_active.is_(True),
            CMSContent.visibility.in_(
                [ContentVisibility.WRIVETED, ContentVisibility.PUBLIC]
            ),
        )
        .order_by(CMSContent.id)
    )
    return list(result)


async def themes(db: AsyncSession, theme_ids: set[UUID]) -> list[ChatTheme]:
    result = await db.scalars(
        select(ChatTheme)
        .where(ChatTheme.id.in_(theme_ids), ChatTheme.is_active.is_(True))
        .order_by(ChatTheme.id)
    )
    return list(result)


async def label_keys(db: AsyncSession) -> tuple[list[str], list[str]]:
    hues = await db.scalars(select(Hue.key).order_by(Hue.key))
    abilities = await db.scalars(
        select(ReadingAbility.key).order_by(ReadingAbility.key)
    )
    return list(hues), list(abilities)


async def save_session(db: AsyncSession, values: dict) -> bool:
    """Stores the chat unless a later report already has. Returns False when the
    id belongs to a chat this service ran itself."""
    changing = (
        "current_flow_id",
        "current_node_id",
        "state",
        "state_hash",
        "status",
        "revision",
        "last_activity_at",
        "ended_at",
    )
    statement = insert(ConversationSession).values(**values)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[ConversationSession.id],
            set_={name: statement.excluded[name] for name in changing},
            where=and_(
                ConversationSession.info["source"].astext == SOURCE,
                ConversationSession.revision < statement.excluded.revision,
            ),
        )
    )
    source = await db.scalar(
        select(ConversationSession.info["source"].astext).where(
            ConversationSession.id == values["id"]
        )
    )
    return source == SOURCE


async def save_history(db: AsyncSession, rows: list[dict]) -> None:
    if rows:
        await db.execute(insert(ConversationHistory).on_conflict_do_nothing(), rows)


async def save_events(db: AsyncSession, rows: list[dict]) -> None:
    if rows:
        await db.execute(insert(Event).on_conflict_do_nothing(), rows)


async def service_account_ids(db: AsyncSession, names: set[str]) -> dict[str, UUID]:
    if not names:
        return {}
    rows = await db.execute(
        select(ServiceAccount.name, ServiceAccount.id)
        .where(ServiceAccount.name.in_(names))
        .order_by(ServiceAccount.id)
    )
    return {name: id_ for name, id_ in rows}
