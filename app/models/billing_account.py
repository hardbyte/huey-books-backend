from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.schemas import CaseInsensitiveStringEnum


class BillingAccountOwnerKind(CaseInsensitiveStringEnum):
    SCHOOL = "school"
    ORGANISATION = "organisation"
    PERSON = "person"


class BillingAccount(Base):
    """The payer of school subscriptions: one Stripe customer and its owner.

    A school's own payments use the account the school owns. Any other account
    pays for a school only through an accepted sponsorship.
    """

    __tablename__ = "billing_accounts"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint(
            "owner_kind IN ('school', 'organisation', 'person')",
            name="ck_billing_account_owner_kind",
        ),
        CheckConstraint(
            "num_nonnulls(school_id, organisation_id, owner_user_id) = 1"
            " AND (owner_kind = 'school') = (school_id IS NOT NULL)"
            " AND (owner_kind = 'organisation') = (organisation_id IS NOT NULL)"
            " AND (owner_kind = 'person') = (owner_user_id IS NOT NULL)",
            name="ck_billing_account_one_owner",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    owner_kind: Mapped[str] = mapped_column(String(20))
    school_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "schools.wriveted_identifier",
            name="fk_billing_account_school",
            ondelete="CASCADE",
        ),
        unique=True,
    )
    organisation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organisations.id", name="fk_billing_account_organisation"),
        unique=True,
    )
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_billing_account_owner_user"), unique=True
    )
    display_name: Mapped[str] = mapped_column(String(200))
    billing_email: Mapped[str | None] = mapped_column(String(320))
    stripe_customer_id: Mapped[str | None] = mapped_column(String, unique=True)
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_billing_account_created_by", ondelete="SET NULL"
        ),
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class BillingAccountMember(Base):
    """An explicit billing administrator of an organisation or person account.

    School accounts have no members: the school's ``billing`` permission is
    their authority.
    """

    __tablename__ = "billing_account_members"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint("role IN ('admin')", name="ck_billing_account_member_role"),
    )

    billing_account_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "billing_accounts.id",
            name="fk_billing_account_member_account",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "users.id", name="fk_billing_account_member_user", ondelete="CASCADE"
        ),
        primary_key=True,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(20), server_default="admin")
    granted_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_billing_account_member_granted_by", ondelete="SET NULL"
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SchoolSponsorshipStatus(CaseInsensitiveStringEnum):
    OFFERED = "offered"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    WITHDRAWN = "withdrawn"
    EXPIRED = "expired"
    ENDED = "ended"


OPEN_SPONSORSHIP_STATUSES = (
    SchoolSponsorshipStatus.OFFERED,
    SchoolSponsorshipStatus.ACCEPTED,
)


class SchoolSponsorship(Base):
    """An agreement that a billing account pays for a school it does not own.

    Whether it is currently paying is the state of the latest subscription it
    funded, not a stored status.
    """

    __tablename__ = "school_sponsorships"  # type: ignore[assignment]
    __table_args__ = (
        CheckConstraint(
            "status IN ('offered', 'accepted', 'declined', 'withdrawn', 'expired', 'ended')",
            name="ck_school_sponsorship_status",
        ),
        CheckConstraint(
            "school_id IS NOT NULL OR purpose IS NOT NULL",
            name="ck_school_sponsorship_school_or_purpose",
        ),
        Index(
            "uq_school_sponsorship_one_accepted_per_school",
            "school_id",
            unique=True,
            postgresql_where=text("status = 'accepted'"),
        ),
        Index(
            "uq_school_sponsorship_one_open_per_account_school",
            "billing_account_id",
            "school_id",
            unique=True,
            postgresql_where=text("status IN ('offered', 'accepted')"),
        ),
        Index(
            "ix_school_sponsorships_school_status",
            "school_id",
            "status",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    billing_account_id: Mapped[UUID] = mapped_column(
        ForeignKey("billing_accounts.id", name="fk_school_sponsorship_billing_account"),
        index=True,
    )
    billing_account: Mapped[BillingAccount] = relationship(BillingAccount)
    # Null while a sponsorship earmarked for a purpose waits for staff to
    # place it with a school.
    school_id: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "schools.wriveted_identifier",
            name="fk_school_sponsorship_school",
            ondelete="CASCADE",
        )
    )
    purpose: Mapped[str | None] = mapped_column(String(200))
    # Prices an unplaced sponsorship, which has no school to take it from.
    country_code: Mapped[str | None] = mapped_column(String(3))
    # The subscription that funds an unplaced sponsorship. Once placed, the
    # school's subscriptions row carries it like any sponsored subscription.
    stripe_subscription_id: Mapped[str | None] = mapped_column(String, unique=True)
    paid_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20))
    message: Mapped[str | None] = mapped_column(String(1000))
    offered_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_school_sponsorship_offered_by", ondelete="SET NULL"
        )
    )
    responded_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id", name="fk_school_sponsorship_responded_by", ondelete="SET NULL"
        )
    )
    offered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BillingAccountInvitation(Base):
    """An emailed, single-use invitation to become a billing administrator.

    Only a hash of the token is stored. The link is the credential, so adding
    an administrator never reveals whether an email has a Huey Books account.
    """

    __tablename__ = "billing_account_invitations"  # type: ignore[assignment]
    __table_args__ = (
        Index(
            "uq_billing_account_invitation_pending_email",
            "billing_account_id",
            "email",
            unique=True,
            postgresql_where=text("accepted_at IS NULL AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    billing_account_id: Mapped[UUID] = mapped_column(
        ForeignKey(
            "billing_accounts.id",
            name="fk_billing_account_invitation_account",
            ondelete="CASCADE",
        ),
        index=True,
    )
    email: Mapped[str] = mapped_column(String(320))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_billing_account_invitation_invited_by",
            ondelete="SET NULL",
        )
    )
    accepted_by: Mapped[UUID | None] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_billing_account_invitation_accepted_by",
            ondelete="SET NULL",
        )
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
