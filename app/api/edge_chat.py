import hashlib
import secrets
from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from pydantic import BaseModel, TypeAdapter

from app.api.dependencies.async_db_dep import DBSessionDep
from app.config import Settings, get_settings
from app.repositories import edge_chat as repository
from app.schemas.edge_chat import EdgeChat
from app.services import edge_chat
from app.services.workspace_errors import WorkspaceConflict, WorkspaceNotFound


def require_edge_token(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str, Header()] = "",
) -> None:
    if settings.EDGE_CHAT_TOKEN is None:
        raise HTTPException(status_code=404, detail="Not Found")
    expected = f"Bearer {settings.EDGE_CHAT_TOKEN.get_secret_value()}"
    if not secrets.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid credential")


router = APIRouter(
    prefix="/edge",
    include_in_schema=False,
    dependencies=[Depends(require_edge_token)],
)


def _unless_unchanged(request: Request, body: bytes) -> Response:
    tag = f'"{hashlib.sha256(body).hexdigest()}"'
    headers = {"ETag": tag, "Cache-Control": "private, no-cache"}
    if request.headers.get("If-None-Match") == tag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


def _json(value: BaseModel | list | dict) -> bytes:
    if isinstance(value, BaseModel):
        return value.model_dump_json().encode()
    return TypeAdapter(type(value)).dump_json(value)


@router.get("/content")
async def get_content(
    request: Request,
    db: DBSessionDep,
    library: Annotated[list[UUID], Query(max_length=1000)] = [],
):
    """Flows, themes, content and the settings of the libraries asked for."""
    return _unless_unchanged(request, _json(await edge_chat.content(db, library)))


@router.get("/works")
async def get_work_digests(request: Request, db: DBSessionDep):
    """A digest of each group of works, to see which have changed."""
    return _unless_unchanged(request, _json(await repository.work_digests(db)))


@router.get("/works/{bucket}")
async def get_works(
    request: Request, db: DBSessionDep, bucket: Annotated[int, Path(ge=0, le=1_000_000)]
):
    return _unless_unchanged(
        request, _json(await repository.works_in_bucket(db, bucket))
    )


@router.get("/libraries/{library_uuid}/holdings")
async def get_holdings(request: Request, db: DBSessionDep, library_uuid: UUID):
    return _unless_unchanged(request, _json(await edge_chat.holdings(db, library_uuid)))


@router.put("/chats/{chat_id}", status_code=204)
async def put_chat(db: DBSessionDep, chat_id: UUID, chat: EdgeChat) -> None:
    try:
        await edge_chat.record(db, chat_id, chat)
    except WorkspaceNotFound as exc:
        raise HTTPException(404, detail=exc.detail) from exc
    except WorkspaceConflict as exc:
        raise HTTPException(409, detail=exc.detail) from exc
