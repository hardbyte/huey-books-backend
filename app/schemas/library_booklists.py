from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from app.models.campaign import CampaignBiasMode
from app.schemas.organisation import StrictInput

MAX_BOOKLIST_ITEMS = 500

BookReadiness = Literal[
    "ready", "needs_labels", "needs_cover", "not_recommended", "not_held"
]
PromotionStatus = Literal["scheduled", "active", "ended"]
UtcDatetime = Annotated[datetime, Field(description="UTC timestamp")]


class BooklistRow(StrictInput):
    """One row of a librarian's own list, before it is matched to the catalogue."""

    isbn: str | None = Field(default=None, max_length=32)
    title: str | None = Field(default=None, max_length=512)
    author: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def require_identifier(self):
        if not self.isbn and not self.title:
            raise ValueError("Each book needs an ISBN or a title")
        return self


class BooklistMatchRequest(StrictInput):
    items: list[BooklistRow] = Field(min_length=1, max_length=MAX_BOOKLIST_ITEMS)


class LibraryBook(BaseModel):
    work_id: int
    title: str
    authors: str
    isbn: str | None
    cover_url: str | None
    min_age: int | None
    max_age: int | None
    readiness: BookReadiness


class BooklistRowMatch(BaseModel):
    row: BooklistRow
    matched_by: Literal["isbn", "title"] | None
    book: LibraryBook | None


class BooklistMatchResult(BaseModel):
    data: list[BooklistRowMatch]


class LibraryBooklistCreate(StrictInput):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    work_ids: list[int] = Field(default_factory=list, max_length=MAX_BOOKLIST_ITEMS)
    unmatched: list[BooklistRow] = Field(
        default_factory=list, max_length=MAX_BOOKLIST_ITEMS
    )


class LibraryBooklistUpdate(StrictInput):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    add_work_ids: list[int] = Field(default_factory=list, max_length=MAX_BOOKLIST_ITEMS)
    remove_work_ids: list[int] = Field(
        default_factory=list, max_length=MAX_BOOKLIST_ITEMS
    )
    unmatched: list[BooklistRow] | None = Field(
        default=None,
        max_length=MAX_BOOKLIST_ITEMS,
        description="Replaces the rows still waiting for a catalogue match.",
    )

    @field_validator("name")
    @classmethod
    def name_cannot_be_cleared(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("A booklist needs a name")
        return value


class PromotionUpdate(StrictInput):
    booklist_id: UUID
    mode: CampaignBiasMode
    active_from: AwareDatetime | None = None
    active_until: AwareDatetime | None = None

    @model_validator(mode="after")
    def window_is_ordered(self):
        if (
            self.active_from
            and self.active_until
            and self.active_until <= self.active_from
        ):
            raise ValueError("The end date must be after the start date")
        return self


class Promotion(BaseModel):
    booklist_id: UUID
    mode: CampaignBiasMode
    active_from: UtcDatetime | None
    active_until: UtcDatetime | None
    status: PromotionStatus

    @field_validator("active_from", "active_until")
    @classmethod
    def stored_as_naive_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class LibraryBooklistSummary(BaseModel):
    id: UUID
    name: str
    description: str | None
    book_count: int
    updated_at: datetime


class LibraryBooklists(BaseModel):
    data: list[LibraryBooklistSummary]
    promotion: Promotion | None


class LibraryBooklistDetail(LibraryBooklistSummary):
    books: list[LibraryBook]
    unmatched: list[BooklistRow]
