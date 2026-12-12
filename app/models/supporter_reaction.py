from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class SupporterReaction(Base):
    """A supporter's cheer for one logged reading: an emoji and an optional note.

    Rows go with the reading log, the child or the supporter when any of them
    is deleted.
    """

    __tablename__ = "supporter_reactions"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint(
            "reading_event_id", "supporter_id", name="uq_supporter_reaction_once"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    reading_event_id: Mapped[UUID] = mapped_column(
        ForeignKey("events.id", name="fk_supporter_reaction_event", ondelete="CASCADE")
    )
    reader_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "readers.id", name="fk_supporter_reaction_reader", ondelete="CASCADE"
        ),
        index=True,
    )
    supporter_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id", name="fk_supporter_reaction_supporter", ondelete="CASCADE"
        )
    )
    # A key from app.services.cheers.EMOJI, not the character itself.
    emoji: Mapped[str] = mapped_column(String(20))
    message: Mapped[str | None] = mapped_column(String(280))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When the child first saw it, so it is shown with confetti only once.
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
