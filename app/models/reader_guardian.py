from datetime import datetime
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

if TYPE_CHECKING:
    from app.models.reader import Reader
    from app.models.user import User


class ReaderGuardian(Base):
    """A grown-up who looks after a child's reading.

    Any number of grown-ups can look after the same child, and each grown-up can
    look after several children, so households of any shape are links between
    adults and children rather than a single owner per child.
    """

    __tablename__ = "reader_guardians"  # type: ignore[assignment]

    reader_id: Mapped[UUID] = mapped_column(
        ForeignKey("readers.id", name="fk_reader_guardian_reader", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", name="fk_reader_guardian_user", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    added_by: Mapped[Optional[UUID]] = mapped_column(
        ForeignKey("users.id", name="fk_reader_guardian_added_by", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    reader: Mapped["Reader"] = relationship(
        "Reader", back_populates="guardian_links", foreign_keys=[reader_id]
    )
    user: Mapped["User"] = relationship("User", foreign_keys=[user_id], viewonly=True)

    def __repr__(self) -> str:
        return f"<ReaderGuardian reader={self.reader_id} user={self.user_id}>"
