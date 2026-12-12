from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class SupporterInvitation(Base):
    """A parent's emailed invitation for someone to cheer on one of their children.

    Only a hash of the token is stored. Receiving the email is what proves the
    supporter's address, so accepting needs no sign-in, and the response never
    reveals whether the address already has a Huey Books account.
    """

    __tablename__ = "supporter_invitations"  # type: ignore[assignment]
    __table_args__ = (
        Index(
            "uq_supporter_invitation_pending_email",
            "reader_id",
            "email",
            unique=True,
            postgresql_where=text("accepted_at IS NULL AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    reader_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "readers.id", name="fk_supporter_invitation_reader", ondelete="CASCADE"
        ),
        index=True,
    )
    invited_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_supporter_invitation_invited_by", ondelete="SET NULL"
        )
    )
    email: Mapped[str] = mapped_column(String(320))
    # The supporter's own name, used to greet them.
    name: Mapped[str] = mapped_column(String(200))
    # What the child calls them, e.g. "Nana"; shown to the child with each cheer.
    nickname: Mapped[str] = mapped_column(String(60))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    accepted_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_supporter_invitation_accepted_by", ondelete="SET NULL"
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
