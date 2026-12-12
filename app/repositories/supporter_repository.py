"""Data access for the links between supporters and the readers they encourage."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.supporter_reader_association import SupporterReaderAssociation


def active_supported_reader_ids(db: Session, supporter_id: UUID) -> list[UUID]:
    """Readers this account is currently allowed to encourage."""
    return list(
        db.scalars(
            select(SupporterReaderAssociation.reader_id).where(
                SupporterReaderAssociation.supporter_id == supporter_id,
                SupporterReaderAssociation.is_active.is_(True),
            )
        )
    )


def get_active_link(
    db: Session, *, supporter_id: UUID, reader_id: UUID
) -> SupporterReaderAssociation | None:
    return db.scalar(
        select(SupporterReaderAssociation).where(
            SupporterReaderAssociation.supporter_id == supporter_id,
            SupporterReaderAssociation.reader_id == reader_id,
            SupporterReaderAssociation.is_active.is_(True),
        )
    )
