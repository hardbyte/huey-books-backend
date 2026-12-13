from datetime import datetime
from uuid import UUID

from sqlalchemy import Column, DateTime, ForeignKey, String, Table, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

guardian_invitation_readers = Table(
    "guardian_invitation_readers",
    Base.metadata,
    Column(
        "invitation_id",
        ForeignKey(
            "guardian_invitations.id",
            name="fk_guardian_invitation_reader_invitation",
            ondelete="CASCADE",
        ),
        primary_key=True,
    ),
    Column(
        "reader_id",
        ForeignKey(
            "readers.id",
            name="fk_guardian_invitation_reader_reader",
            ondelete="CASCADE",
        ),
        primary_key=True,
        index=True,
    ),
)


class GuardianInvitation(Base):
    """An emailed invitation for another grown-up to look after some children.

    Only a hash of the token is stored. Unlike a supporter invitation, the link
    alone is not enough: accepting grants control of a child, so the person must
    be signed in with the invited address.
    """

    __tablename__ = "guardian_invitations"  # type: ignore[assignment]

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    invited_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_guardian_invitation_invited_by", ondelete="SET NULL"
        ),
        index=True,
    )
    email: Mapped[str] = mapped_column(String(320))
    name: Mapped[str] = mapped_column(String(200))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    accepted_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_guardian_invitation_accepted_by", ondelete="SET NULL"
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
