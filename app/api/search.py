import random
from time import perf_counter
from typing import Optional, Union

from fastapi import APIRouter, Depends, HTTPException
from fastapi.params import Query
from structlog import get_logger

from app.api.common.pagination import PaginatedQueryParams
from app.api.dependencies.async_db_dep import DBSessionDep
from app.api.dependencies.security import get_current_active_user_or_service_account
from app.config import get_settings
from app.models import ServiceAccount, User
from app.models.service_account import ServiceAccountType
from app.models.user import UserAccountType
from app.schemas.search_results import SearchQueryInput, SearchResults
from app.services.search import SearchRanking, book_search, compare_rankings

router = APIRouter(
    tags=["Books"], dependencies=[Depends(get_current_active_user_or_service_account)]
)

logger = get_logger()


@router.get(
    "/search",
    response_model=SearchResults,
)
async def get_book_search(
    session: DBSessionDep,
    query: str = Query(None, description="Query string"),
    author_id: Optional[int] = Query(None, description="Author's Wriveted Id"),
    ranking: Optional[SearchRanking] = Query(
        None,
        description="Admin-only override of the configured lexical ranking",
    ),
    # type: Optional[WorkType] = Query(WorkType.BOOK),
    pagination: PaginatedQueryParams = Depends(),
    account: Union[User, ServiceAccount] = Depends(
        get_current_active_user_or_service_account
    ),
):
    settings = get_settings()
    if ranking is not None and not can_override_ranking(account):
        raise HTTPException(status_code=403, detail="Insufficient privileges")
    started = perf_counter()
    results = await book_search(
        session,
        query_param=query,
        pagination=pagination,
        author_id=author_id,
        ranking=ranking or settings.SEARCH_RANKING,
    )
    logger.info(
        "Search query completed",
        duration_ms=round((perf_counter() - started) * 1000, 2),
        result_count=len(results),
        query_present=query is not None,
        limit=pagination.limit,
    )
    if (
        query is not None
        and settings.SEARCH_RANKING_COMPARISON_RATE > 0
        and random.random() < settings.SEARCH_RANKING_COMPARISON_RATE
    ):
        await compare_rankings(session, query, pagination, author_id)
    return SearchResults(
        input=SearchQueryInput(query=query, author_id=author_id),
        books=results,
    )


def can_override_ranking(account: Union[User, ServiceAccount]) -> bool:
    if isinstance(account, User):
        return account.type == UserAccountType.WRIVETED
    return account.type == ServiceAccountType.BACKEND
