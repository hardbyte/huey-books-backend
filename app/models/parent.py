import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from fastapi_permissions import Allow  # type: ignore[import-untyped]
from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.mutable import MutableDict
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.subscription import Subscription
from app.models.user import User, UserAccountType

if TYPE_CHECKING:
    from app.models.reader import Reader
    from app.models.reader_guardian import ReaderGuardian


class Parent(User):
    """
    A concrete Parent of Students or PublicReaders.
    """

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_parent_inherits_user", ondelete="CASCADE"),
        primary_key=True,
    )

    __mapper_args__ = {"polymorphic_identity": UserAccountType.PARENT}

    # backref:
    # children = relationship("Reader")

    # misc
    parent_info: Mapped[Optional[Dict]] = mapped_column(
        MutableDict.as_mutable(JSONB),
        nullable=True,
        default={},  # type: ignore[arg-type]
    )

    subscription: Mapped[Optional["Subscription"]] = relationship(
        "Subscription",
        back_populates="parent",
        uselist=False,
        cascade="all, delete-orphan",
    )

    readers: Mapped[List["Reader"]] = relationship(
        "Reader",
        back_populates="parent",
        foreign_keys="Reader.parent_id",
    )

    guardianships: Mapped[List["ReaderGuardian"]] = relationship(
        "ReaderGuardian",
        primaryjoin="Parent.id == foreign(ReaderGuardian.user_id)",
        viewonly=True,
    )

    @property
    def looked_after(self) -> List["Reader"]:
        """Every child this grown-up looks after, including shared children and
        school students, not only those they created (``children``)."""
        links = sorted(self.guardianships, key=lambda link: link.created_at)
        return [link.reader for link in links]

    def __repr__(self) -> str:
        active = "Active" if self.is_active else "Inactive"
        return f"<Parent {self.name} - {self.readers} - {active}>"

    async def get_principals(self) -> List[str]:
        principals = await super().get_principals()

        for link in await self.awaitable_attrs.guardianships:
            principals.append(f"parent:{link.reader_id}")

        return principals

    def __acl__(self) -> List[tuple[Any, str, str]]:
        """defines who can do what to the instance
        the function returns a list containing tuples in the form of
        (Allow or Deny, principal identifier, permission name)
        If a role is not listed (like "role:user") the access will be
        automatically denied.
        (Deny, Everyone, All) is automatically appended at the end.
        """
        acl = super().__acl__()

        acl.extend(
            [
                (Allow, f"child:{self.id}", "read"),
            ]
        )

        return acl
