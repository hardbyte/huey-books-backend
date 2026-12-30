"""The contract with the student chat that runs outside this service."""

from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.schemas.library_chat import LibraryChatPolicy


class EdgeLibrary(BaseModel):
    """What a chat for one library needs to know before it starts."""

    policy: LibraryChatPolicy
    name: str
    available: bool
    # A campaign can change the flow, the theme and the books, which only this
    # service knows how to apply.
    campaign: bool


class EdgeContent(BaseModel):
    default_flow_id: UUID | None
    # Flows a library's link may open instead of the default one.
    library_link_flow_ids: list[UUID]
    flows: list[dict[str, Any]]
    themes: list[dict[str, Any]]
    items: list[dict[str, Any]]
    hues: list[str]
    reading_abilities: list[str]
    libraries: dict[UUID, EdgeLibrary]


class EdgeHoldings(BaseModel):
    # Any edition of the work is held, which is what a library-only chat needs.
    held: list[int]
    # The recommended edition itself is held, which is what ranks a book higher.
    preferred: list[int]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EdgeHistoryEntry(_Strict):
    sequence: int = Field(ge=0)
    at: AwareDatetime
    node_id: str = Field(max_length=255)
    interaction_type: Literal["MESSAGE", "INPUT", "ACTION"]
    content: dict[str, Any]


class EdgeEvent(_Strict):
    sequence: int = Field(ge=0)
    at: AwareDatetime
    title: str = Field(max_length=256)
    description: str = ""
    level: Literal["normal", "warning"] = "normal"
    service_account: str | None = None
    info: dict[str, Any] = {}


class EdgeChat(_Strict):
    """A chat as it stands, with everything that happened since the last report."""

    flow_id: UUID
    current_flow_id: UUID | None = None
    current_node_id: str | None = Field(default=None, max_length=255)
    library_uuid: UUID
    policy: LibraryChatPolicy
    library_name: str
    state: dict[str, Any]
    status: Literal["ACTIVE", "COMPLETED", "ABANDONED"]
    revision: int = Field(ge=1)
    started_at: AwareDatetime
    last_activity_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    history: list[EdgeHistoryEntry] = Field(default=[], max_length=500)
    events: list[EdgeEvent] = Field(default=[], max_length=500)
