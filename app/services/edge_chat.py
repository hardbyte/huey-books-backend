"""Feeds the student chat that runs outside this service, and records its chats.

Books, content and library settings go one way, out of this database. Finished
turns come back as reports, so that Library Insights, KPIs and event webhooks
see every chat wherever it ran.
"""

import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from sqlalchemy.ext.asyncio import AsyncSession
from structlog import get_logger

from app.models.cms import InteractionType, SessionStatus
from app.models.event import EventLevel
from app.repositories import edge_chat as repository
from app.repositories import library_chat as library_chat_repository
from app.repositories.chat_repository import chat_repo
from app.repositories.organisation_repository import organisation_repository
from app.schemas.edge_chat import EdgeChat, EdgeContent, EdgeHoldings, EdgeLibrary
from app.schemas.library_chat import LibraryChatPolicy
from app.services import library_chat
from app.services.flow_snapshot import build_snapshot_from_db
from app.services.workspace_errors import WorkspaceConflict, WorkspaceNotFound

logger = get_logger()


async def content(db: AsyncSession, library_uuids: list[UUID]) -> EdgeContent:
    default_flow_id = await library_chat_repository.default_flow_id(db)
    flows = await _flows_from(db, default_flow_id) if default_flow_id else []
    theme_ids = {
        UUID(str(flow["flow_data"]["theme_id"]))
        for flow in flows
        if flow["flow_data"].get("theme_id")
    }
    hues, abilities = await repository.label_keys(db)
    return EdgeContent(
        default_flow_id=default_flow_id,
        library_link_flow_ids=await repository.library_link_flow_ids(db),
        flows=flows,
        themes=[
            {
                "id": str(theme.id),
                "name": theme.name,
                "config": theme.config,
                "logo_url": theme.logo_url,
                "avatar_url": theme.avatar_url,
            }
            for theme in await repository.themes(db, theme_ids)
        ],
        items=[
            {
                "id": str(item.id),
                "type": item.type.value.lower(),
                "tags": item.tags or [],
                "info": item.info or {},
                "content": item.content or {},
            }
            for item in await repository.shared_content(db)
        ],
        hues=hues,
        reading_abilities=abilities,
        libraries=await _libraries(db, library_uuids),
    )


async def _flows_from(db: AsyncSession, root: UUID) -> list[dict]:
    """The flow and every flow it can enter, as documents."""
    documents: dict[UUID, dict] = {}
    waiting = {root}
    while waiting:
        found = await repository.published_flows(db, waiting)
        waiting = set()
        for flow in found:
            snapshot = await build_snapshot_from_db(db, flow.id)
            documents[flow.id] = {
                "id": str(flow.id),
                "seed_key": (flow.info or {}).get("seed_key"),
                "name": flow.name,
                "version": flow.version,
                "entry_node_id": flow.entry_node_id,
                "flow_data": {
                    "theme_id": snapshot.get("theme_id")
                    or (flow.info or {}).get("theme_id"),
                    "nodes": [
                        {key: node[key] for key in ("id", "type", "content")}
                        for node in sorted(snapshot["nodes"], key=lambda n: n["id"])
                    ],
                    "connections": sorted(
                        (
                            {
                                key: connection[key]
                                for key in ("source", "target", "type", "conditions")
                            }
                            for connection in snapshot["connections"]
                        ),
                        key=lambda c: (c["source"], c["type"], c["target"]),
                    ),
                },
            }
            for node in snapshot["nodes"]:
                entered = node["content"].get("composite_flow_id")
                if entered and UUID(entered) not in documents:
                    waiting.add(UUID(entered))
        waiting -= documents.keys()
    return [documents[id_] for id_ in sorted(documents)]


async def _libraries(
    db: AsyncSession, library_uuids: list[UUID]
) -> dict[UUID, EdgeLibrary]:
    libraries = {}
    for library_uuid in sorted(set(library_uuids)):
        library = await organisation_repository.get_library(db, library_uuid)
        if library is None:
            continue
        settings = await library_chat.settings_for_library(db, library)
        campaign = await library_chat.resolve_campaign_for_start(db, library)
        libraries[library_uuid] = EdgeLibrary(
            policy=LibraryChatPolicy(
                **settings.model_dump(include=set(LibraryChatPolicy.model_fields))
            ),
            name=library.name,
            available=settings.available,
            campaign=campaign is not None,
        )
    return libraries


async def holdings(db: AsyncSession, library_uuid: UUID) -> EdgeHoldings:
    found = await repository.holdings(db, library_uuid)
    return EdgeHoldings(
        held=[work_id for work_id, _ in found],
        preferred=[work_id for work_id, preferred in found if preferred],
    )


async def record(db: AsyncSession, chat_id: UUID, chat: EdgeChat) -> None:
    """Stores a report. The sender repeats a report until it is accepted, so
    storing the same one twice must change nothing."""
    library = await organisation_repository.get_library(db, chat.library_uuid)
    # The flow may have been unpublished since the chat began.
    flow = await repository.get_flow(db, chat.flow_id)
    if library is None or flow is None:
        raise WorkspaceNotFound("Library or flow not found")

    stored = await repository.save_session(
        db,
        {
            "id": chat_id,
            "flow_id": chat.flow_id,
            "flow_version": flow.version,
            "school_id": library.school_uuid,
            "library_id": library.school_uuid,
            # Nobody holds this token: the chat can only be continued where it runs.
            "session_token": secrets.token_urlsafe(32),
            "current_flow_id": chat.current_flow_id,
            "current_node_id": chat.current_node_id,
            "state": chat.state,
            "state_hash": chat_repo._calculate_state_hash(chat.state),
            "info": {
                "source": repository.SOURCE,
                "school_attribution_version": 1,
                "library_chat": {
                    **chat.policy.model_dump(),
                    "library_uuid": str(chat.library_uuid),
                    "name": chat.library_name,
                },
            },
            "status": SessionStatus(chat.status),
            "revision": chat.revision,
            "started_at": _utc(chat.started_at),
            "last_activity_at": _utc(chat.last_activity_at),
            "ended_at": _utc(chat.ended_at) if chat.ended_at else None,
            "trace_enabled": False,
        },
    )
    if not stored:
        await db.rollback()
        raise WorkspaceConflict("This chat did not run outside the service")

    await repository.save_history(
        db,
        [
            {
                "id": uuid5(chat_id, f"history:{entry.sequence}"),
                "session_id": chat_id,
                "node_id": entry.node_id,
                "interaction_type": InteractionType(entry.interaction_type),
                "content": entry.content,
                "created_at": _in_order(entry.at, entry.sequence),
            }
            for entry in chat.history
        ],
    )
    accounts = await repository.service_account_ids(
        db, {event.service_account for event in chat.events if event.service_account}
    )
    await repository.save_events(
        db,
        [
            {
                "id": uuid5(chat_id, f"event:{event.sequence}"),
                "title": event.title,
                "info": {**event.info, "description": event.description},
                "level": EventLevel(event.level),
                "timestamp": _in_order(event.at, event.sequence),
                "school_id": library.id,
                "service_account_id": accounts.get(event.service_account or ""),
            }
            for event in chat.events
        ],
    )
    await db.commit()
    logger.info(
        "Recorded a chat from outside the service",
        session_id=str(chat_id),
        revision=chat.revision,
        status=chat.status,
    )


def _utc(value: datetime) -> datetime:
    """The database keeps UTC without an offset."""
    return value.astimezone(UTC).replace(tzinfo=None)


def _in_order(at: datetime, sequence: int) -> datetime:
    """One turn stores several entries in the same millisecond, and readers of
    the history sort by time."""
    return _utc(at).replace(microsecond=at.microsecond // 1000 * 1000) + timedelta(
        microseconds=sequence % 1000
    )
