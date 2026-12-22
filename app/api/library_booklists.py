from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.common.workspace_errors import WorkspaceRoute
from app.api.dependencies.async_db_dep import DBSessionDep
from app.api.dependencies.security import get_current_active_user
from app.models.user import User
from app.schemas.library_booklists import (
    BooklistMatchRequest,
    BooklistMatchResult,
    LibraryBooklistCreate,
    LibraryBooklistDetail,
    LibraryBooklists,
    LibraryBooklistUpdate,
    Promotion,
    PromotionUpdate,
)
from app.services import library_booklists

router = APIRouter(
    prefix="/libraries/{library_uuid}",
    tags=["Library booklists"],
    route_class=WorkspaceRoute,
)
Actor = Annotated[User, Depends(get_current_active_user)]


@router.get("/booklists", response_model=LibraryBooklists)
async def list_library_booklists(
    library_uuid: UUID, session: DBSessionDep, actor: Actor
):
    return await library_booklists.list_booklists(session, actor, library_uuid)


@router.post("/booklists", response_model=LibraryBooklistDetail, status_code=201)
async def create_library_booklist(
    library_uuid: UUID, data: LibraryBooklistCreate, session: DBSessionDep, actor: Actor
):
    return await library_booklists.create_booklist(session, actor, library_uuid, data)


@router.post("/booklists/match", response_model=BooklistMatchResult)
async def match_library_booklist(
    library_uuid: UUID, data: BooklistMatchRequest, session: DBSessionDep, actor: Actor
):
    """Preview which rows of a librarian's list are in the catalogue. Saves nothing."""
    return await library_booklists.match_rows(session, actor, library_uuid, data.items)


@router.get("/booklists/{booklist_id}", response_model=LibraryBooklistDetail)
async def get_library_booklist(
    library_uuid: UUID, booklist_id: UUID, session: DBSessionDep, actor: Actor
):
    return await library_booklists.read_booklist(
        session, actor, library_uuid, booklist_id
    )


@router.patch("/booklists/{booklist_id}", response_model=LibraryBooklistDetail)
async def update_library_booklist(
    library_uuid: UUID,
    booklist_id: UUID,
    data: LibraryBooklistUpdate,
    session: DBSessionDep,
    actor: Actor,
):
    return await library_booklists.update_booklist(
        session, actor, library_uuid, booklist_id, data
    )


@router.delete("/booklists/{booklist_id}", status_code=204)
async def delete_library_booklist(
    library_uuid: UUID, booklist_id: UUID, session: DBSessionDep, actor: Actor
):
    """Delete a booklist, ending its Bookbot promotion if it has one."""
    await library_booklists.delete_booklist(session, actor, library_uuid, booklist_id)


@router.put("/booklist-promotion", response_model=Promotion)
async def put_booklist_promotion(
    library_uuid: UUID, data: PromotionUpdate, session: DBSessionDep, actor: Actor
):
    """Promote one booklist in this library's Bookbot, replacing any current one."""
    return await library_booklists.promote_booklist(session, actor, library_uuid, data)


@router.delete("/booklist-promotion", status_code=204)
async def delete_booklist_promotion(
    library_uuid: UUID, session: DBSessionDep, actor: Actor
):
    await library_booklists.stop_promotion(session, actor, library_uuid)
