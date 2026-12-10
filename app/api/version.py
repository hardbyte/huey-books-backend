import platform
from importlib import metadata
from importlib.metadata import PackageNotFoundError
from textwrap import dedent

from fastapi import APIRouter
from pydantic import BaseModel
from pydantic_settings import BaseSettings
from sqlalchemy import text
from starlette.responses import Response

from app.api.dependencies.async_db_dep import DBSessionDep


class CloudRunEnvironment(BaseSettings):
    K_SERVICE: str | None = None
    K_REVISION: str | None = None
    K_CONFIGURATION: str | None = None


class Version(BaseModel):
    version: str
    python_version: str
    cloud_run_revision: str


class DatabaseHealth(BaseModel):
    database_revision: str


cloud_run_config = CloudRunEnvironment()

router = APIRouter()


@router.get("/version", response_model=Version)
async def get_version():
    try:
        application_version = metadata.version("wriveted-api")
    except PackageNotFoundError:
        application_version = "unknown"

    cloud_run_revision = cloud_run_config.K_REVISION or "Unknown"

    return {
        "version": application_version,
        "python_version": platform.python_version(),
        "cloud_run_revision": cloud_run_revision,
    }


@router.get("/healthcheck/db", response_model=DatabaseHealth, include_in_schema=False)
async def get_database_health(session: DBSessionDep):
    revisions = await session.scalars(
        text("SELECT version_num FROM alembic_version ORDER BY version_num")
    )
    return {"database_revision": ",".join(revisions) or "development"}


@router.get("/.well-known/security.txt")
async def get_security_policy():
    data = dedent(
        """
    Contact: mailto:security@wriveted.com
    Expires: 2025-12-31T11:00:00.000Z
    Preferred-Languages: en
    """
    )
    return Response(content=data, media_type="text/plain")
