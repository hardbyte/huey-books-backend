from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ReadingPassport(Base):
    """One reader's progress through a booklist, reopened with a memorable code.

    A passport holds no name or account. Anyone with the code can open it, so
    nothing that identifies a child belongs here.
    """

    __tablename__ = "reading_passports"  # type: ignore[assignment]

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    code: Mapped[str] = mapped_column(String(40), unique=True)
    booklist_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "book_lists.id", name="fk_reading_passport_booklist", ondelete="CASCADE"
        ),
        index=True,
    )
    # The school whose chat link the reader started from, when there was one.
    school_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "schools.wriveted_identifier",
            name="fk_reading_passport_school",
            ondelete="SET NULL",
        ),
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ReadingPassportStamp(Base):
    """A book the reader says they have read."""

    __tablename__ = "reading_passport_stamps"  # type: ignore[assignment]

    passport_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "reading_passports.id",
            name="fk_reading_passport_stamp_passport",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    work_id: Mapped[int] = mapped_column(
        ForeignKey(
            "works.id", name="fk_reading_passport_stamp_work", ondelete="CASCADE"
        ),
        primary_key=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
