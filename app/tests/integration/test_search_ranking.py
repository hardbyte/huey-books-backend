from sqlalchemy import func, literal_column, select, text

from app.api.common.pagination import PaginatedQueryParams
from app.services import search
from app.services.search import book_search, compare_rankings


async def insert_work(session, title: str, subtitle: str | None = None) -> int:
    return await session.scalar(
        text(
            "INSERT INTO works(title, subtitle, type) VALUES (:title, :subtitle, 'BOOK') RETURNING id"
        ),
        {"title": title, "subtitle": subtitle},
    )


async def test_bm25_ranks_the_same_matches_without_field_weights(async_session):
    # Native ranking weights the title above the subtitle; BM25 scores the
    # unweighted text, so the shorter document with one match ranks first.
    long_title = await insert_work(
        async_session,
        "Rankprobeword alpha beta gamma delta epsilon zeta theta iota kappa",
    )
    subtitle_match = await insert_work(async_session, "Lambda", "Rankprobeword")
    await insert_work(async_session, "Unrelated rankprobe neighbour")
    await async_session.execute(text("SELECT public.refresh_search_index()"))

    page = PaginatedQueryParams(skip=0, limit=10)
    native = await book_search(async_session, page, "Rankprobeword")
    bm25 = await book_search(async_session, page, "Rankprobeword", ranking="bm25")

    assert [int(row.id) for row in native] == [long_title, subtitle_match]
    assert [int(row.id) for row in bm25] == [subtitle_match, long_title]
    assert "<b>" in bm25[1].title

    paged = await book_search(
        async_session,
        PaginatedQueryParams(skip=1, limit=1),
        "Rankprobeword",
        ranking="bm25",
    )
    assert [int(row.id) for row in paged] == [long_title]

    # websearch syntax still decides eligibility under BM25 ranking.
    excluded = await book_search(
        async_session, page, "Rankprobeword -lambda", ranking="bm25"
    )
    assert [int(row.id) for row in excluded] == [long_title]


async def test_bm25_index_follows_concurrent_refresh(async_session):
    work_id = await insert_work(async_session, "Refreshprobeword")
    await async_session.execute(text("SELECT public.refresh_search_index()"))
    page = PaginatedQueryParams(skip=0, limit=10)
    found = await book_search(async_session, page, "Refreshprobeword", ranking="bm25")
    assert [int(row.id) for row in found] == [work_id]

    await async_session.execute(
        text("UPDATE works SET title = 'Renamedprobeword' WHERE id = :id"),
        {"id": work_id},
    )
    await async_session.execute(text("SELECT public.refresh_search_index()"))
    assert (
        await book_search(async_session, page, "Refreshprobeword", ranking="bm25") == []
    )
    renamed = await book_search(async_session, page, "Renamedprobeword", ranking="bm25")
    assert [int(row.id) for row in renamed] == [work_id]
    assert await async_session.scalar(
        text(
            "SELECT indexdef LIKE '%USING bm25 (content)%' FROM pg_indexes "
            "WHERE indexname = 'ix_search_content_bm25'"
        )
    )


async def test_ranking_comparison_reports_page_agreement(async_session):
    await insert_work(
        async_session, "Compareprobe alpha beta gamma delta epsilon zeta theta"
    )
    await insert_work(async_session, "Mu", "Compareprobe")
    await async_session.execute(text("SELECT public.refresh_search_index()"))

    comparison = await compare_rankings(
        async_session, "Compareprobe", PaginatedQueryParams(skip=0, limit=10)
    )

    assert comparison is not None
    assert comparison["result_count"] == 2
    assert comparison["same_page_works"] is True
    assert comparison["same_order"] is False
    assert comparison["top1_match"] is False
    assert comparison["overlap_at_10"] == 1.0
    assert comparison["native_ms"] >= 0 and comparison["bm25_ms"] >= 0
    assert "query" not in comparison


async def test_failed_comparison_leaves_the_request_transaction_usable(
    async_session, monkeypatch
):
    original_timeout = await async_session.scalar(
        text("SELECT current_setting('statement_timeout')")
    )
    work_id = await insert_work(async_session, "Timeoutprobeword")

    def slow_page(*args, **kwargs):
        return select(literal_column("1").label("work_id")).where(
            func.pg_sleep(1).is_not(None)
        )

    monkeypatch.setattr(search, "COMPARISON_TIMEOUT_MS", 50)
    monkeypatch.setattr(search, "search_page", slow_page)

    assert (
        await compare_rankings(
            async_session, "Timeoutprobeword", PaginatedQueryParams(skip=0, limit=10)
        )
        is None
    )
    assert (
        await async_session.scalar(text("SELECT current_setting('statement_timeout')"))
        == original_timeout
    )
    assert (
        await async_session.scalar(
            text("SELECT id FROM works WHERE id = :id"), {"id": work_id}
        )
        == work_id
    )


def test_ranking_override_requires_admin(
    client, test_user_account_headers, test_wrivetedadmin_account_headers
):
    params = {"query": "anything", "ranking": "bm25"}
    response = client.get(
        "/v1/search", params=params, headers=test_user_account_headers
    )
    assert response.status_code == 403

    response = client.get(
        "/v1/search", params=params, headers=test_wrivetedadmin_account_headers
    )
    assert response.status_code == 200, response.text

    response = client.get(
        "/v1/search",
        params={"query": "anything", "ranking": "other"},
        headers=test_wrivetedadmin_account_headers,
    )
    assert response.status_code == 422


def test_sampled_comparison_does_not_change_the_response(
    client, test_user_account_headers, monkeypatch
):
    from app.api import search as search_api

    settings = search_api.get_settings().model_copy(
        update={"SEARCH_RANKING_COMPARISON_RATE": 1.0}
    )
    monkeypatch.setattr(search_api, "get_settings", lambda: settings)
    comparisons = []

    async def record(*args, **kwargs):
        comparisons.append(args[1])
        return await compare_rankings(*args, **kwargs)

    monkeypatch.setattr(search_api, "compare_rankings", record)

    response = client.get(
        "/v1/search", params={"query": "anything"}, headers=test_user_account_headers
    )
    assert response.status_code == 200, response.text
    assert comparisons == ["anything"]

    client.get("/v1/search", headers=test_user_account_headers)
    assert comparisons == ["anything"]
