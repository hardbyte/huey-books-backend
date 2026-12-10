import random
from time import perf_counter
from typing import Literal

from sqlalchemy import Float, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.models import Author, Work
from app.models.author_work_association import author_work_association_table as awa
from app.models.search_view import search_view_v1
from app.models.work_collection_frequency import work_collection_frequency as cf
from app.schemas.author import AuthorBrief
from app.schemas.work import WorkBrief, WorkType

logger = get_logger()


SearchRanking = Literal["native", "bm25"]
SEARCH_RANKINGS: tuple[SearchRanking, ...] = ("native", "bm25")
BM25_INDEX = "public.ix_search_content_bm25"
COMPARISON_TIMEOUT_MS = 1000


def lexical_score(query_param: str, ranking: SearchRanking):
    if ranking == "bm25":
        # pg_textsearch's <@> yields the negated BM25 score so that ascending
        # index scans return the best match first.
        return -search_view_v1.c.content.op("<@>", return_type=Float)(
            func.to_bm25query(query_param, BM25_INDEX)
        )
    return func.ts_rank(
        search_view_v1.c.document, func.websearch_to_tsquery("english", query_param)
    )


def search_candidates(
    query_param: str | None = None,
    author_id: int | None = None,
    ranking: SearchRanking = "native",
):
    """Rank one row per work before response hydration or pagination.

    Both rankings share the websearch_to_tsquery match predicate, so they
    return the same works and differ only in lexical score.
    """
    frequency = func.greatest(func.coalesce(cf.c.collection_frequency, 0), 0)
    score = frequency
    statement = select(search_view_v1.c.work_id).select_from(
        search_view_v1.join(Work, Work.id == search_view_v1.c.work_id).outerjoin(
            cf, cf.c.work_id == search_view_v1.c.work_id
        )
    )
    if query_param is not None:
        query = func.websearch_to_tsquery("english", query_param)
        score = lexical_score(query_param, ranking) * (1 + func.log(1 + frequency))
        statement = statement.where(search_view_v1.c.document.op("@@")(query))
    if author_id is not None:
        statement = statement.where(
            select(1)
            .where(
                awa.c.work_id == search_view_v1.c.work_id,
                awa.c.author_id == author_id,
            )
            .exists()
        )
    return statement.add_columns(score.label("score"))


def search_page(
    query_param: str | None,
    author_id: int | None,
    pagination,
    ranking: SearchRanking,
):
    candidates = search_candidates(query_param, author_id, ranking).subquery()
    return (
        select(candidates)
        .order_by(candidates.c.score.desc(), candidates.c.work_id)
        .offset(pagination.skip)
        .limit(pagination.limit)
    )


async def book_search(
    session: AsyncSession,
    pagination,
    query_param: str | None = None,
    author_id: int | None = None,
    ranking: SearchRanking = "native",
) -> list[WorkBrief]:
    started = perf_counter()
    page = search_page(query_param, author_id, pagination, ranking).cte("search_page")
    highlight_config = 'StartSel="<b>", StopSel="</b>"'

    def highlighted(column):
        value = func.coalesce(column, "")
        if query_param is None:
            return value
        return func.ts_headline(
            "english",
            value,
            func.websearch_to_tsquery("english", query_param),
            highlight_config,
        )

    statement = (
        select(
            Work.id,
            Work.leading_article,
            highlighted(Work.title).label("title"),
            highlighted(Work.subtitle).label("subtitle"),
        )
        .join(page, page.c.work_id == Work.id)
        .order_by(page.c.score.desc(), page.c.work_id)
    )
    rows = (await session.execute(statement)).all()
    retrieved = perf_counter()
    authors_by_work: dict[int, list[AuthorBrief]] = {row.id: [] for row in rows}
    if rows:
        authors = await session.execute(
            select(
                awa.c.work_id,
                Author.id,
                highlighted(Author.first_name).label("first_name"),
                highlighted(Author.last_name).label("last_name"),
            )
            .select_from(awa.join(Author, Author.id == awa.c.author_id))
            .where(awa.c.work_id.in_(authors_by_work))
            .order_by(awa.c.work_id, Author.id)
        )
        for author in authors:
            authors_by_work[author.work_id].append(
                AuthorBrief(
                    id=str(author.id),
                    first_name=author.first_name,
                    last_name=author.last_name,
                )
            )
    loaded = perf_counter()
    results = [
        WorkBrief(
            id=str(row.id),
            leading_article=row.leading_article,
            type=WorkType.BOOK,
            authors=authors_by_work[row.id],
            title=row.title,
            subtitle=row.subtitle,
        )
        for row in rows
    ]
    logger.info(
        "Search phases",
        ranking=ranking if query_param is not None else "popularity",
        retrieval_ms=(retrieved - started) * 1000,
        authors_ms=(loaded - retrieved) * 1000,
        response_ms=(perf_counter() - loaded) * 1000,
    )
    return results


async def compare_rankings(
    session: AsyncSession,
    query_param: str,
    pagination,
    author_id: int | None = None,
) -> dict | None:
    """Time each ranking's page retrieval and log how far the pages differ.

    Runs inside a savepoint with a short statement timeout so a slow or failed
    comparison cannot abort the caller's transaction. The log omits query text
    and work IDs.
    """
    order = list(SEARCH_RANKINGS)
    random.shuffle(order)
    pages: dict[str, list[int]] = {}
    durations: dict[str, float] = {}
    ranking = order[0]
    set_timeout = text("SELECT set_config('statement_timeout', :timeout, true)")
    try:
        previous_timeout = await session.scalar(
            text("SELECT current_setting('statement_timeout')")
        )
        async with session.begin_nested():
            await session.execute(set_timeout, {"timeout": str(COMPARISON_TIMEOUT_MS)})
            for ranking in order:
                started = perf_counter()
                rows = await session.execute(
                    search_page(query_param, author_id, pagination, ranking)
                )
                pages[ranking] = [row.work_id for row in rows]
                durations[ranking] = (perf_counter() - started) * 1000
            await session.execute(set_timeout, {"timeout": previous_timeout})
    except SQLAlchemyError as error:
        logger.warning(
            "Search ranking comparison failed",
            ranking=ranking,
            sqlstate=getattr(getattr(error, "orig", None), "pgcode", None),
            timeout_ms=COMPARISON_TIMEOUT_MS,
        )
        return None
    comparison = ranking_comparison(pages["native"], pages["bm25"])
    comparison.update(
        native_ms=round(durations["native"], 2),
        bm25_ms=round(durations["bm25"], 2),
        first_ranking=order[0],
        query_terms=len(query_param.split()),
        skip=pagination.skip,
        limit=pagination.limit,
        author_filter=author_id is not None,
    )
    logger.info("Search ranking comparison", **comparison)
    return comparison


def ranking_comparison(native: list[int], bm25: list[int]) -> dict:
    top = min(10, len(native))
    return {
        "result_count": len(native),
        "same_page_works": set(native) == set(bm25),
        "same_order": native == bm25,
        "top1_match": bool(native) and native[:1] == bm25[:1],
        "overlap_at_10": (len(set(native[:top]) & set(bm25[:top])) / top)
        if top
        else None,
    }


async def update_search_view_v1(session: AsyncSession):
    logger.info("Refreshing search view v1")
    await session.execute(text("SET LOCAL lock_timeout = '5s'"))
    await session.execute(text("SET LOCAL statement_timeout = '120s'"))
    stmt = text("SELECT public.refresh_search_index()")
    await session.execute(stmt)
    await session.commit()
    logger.info("Refreshed search view v1")
