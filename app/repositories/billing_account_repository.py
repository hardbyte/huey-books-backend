from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.billing_account import (
    OPEN_SPONSORSHIP_STATUSES,
    BillingAccount,
    BillingAccountInvitation,
    BillingAccountMember,
    BillingAccountOwnerKind,
    SchoolSponsorship,
    SchoolSponsorshipStatus,
)
from app.models.school import School
from app.models.school_billing import SchoolBillingAccount, SchoolBillingAttempt
from app.models.subscription import Subscription
from app.models.user import User


class BillingAccountRepository:
    async def get(
        self, session: AsyncSession, account_id: UUID, *, for_update: bool = False
    ) -> BillingAccount | None:
        statement = select(BillingAccount).where(BillingAccount.id == account_id)
        if for_update:
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return (await session.execute(statement)).scalar_one_or_none()

    async def legacy_school_customer(
        self, session: AsyncSession, school_uuid: UUID
    ) -> str | None:
        return (
            await session.execute(
                select(SchoolBillingAccount.stripe_customer_id).where(
                    SchoolBillingAccount.school_id == school_uuid
                )
            )
        ).scalar_one_or_none()

    async def get_for_school(
        self, session: AsyncSession, school_uuid: UUID
    ) -> BillingAccount | None:
        return (
            await session.execute(
                select(BillingAccount).where(BillingAccount.school_id == school_uuid)
            )
        ).scalar_one_or_none()

    async def get_for_owner(
        self,
        session: AsyncSession,
        *,
        owner_kind: BillingAccountOwnerKind,
        owner_id: UUID,
    ) -> BillingAccount | None:
        column = {
            BillingAccountOwnerKind.SCHOOL: BillingAccount.school_id,
            BillingAccountOwnerKind.ORGANISATION: BillingAccount.organisation_id,
            BillingAccountOwnerKind.PERSON: BillingAccount.owner_user_id,
        }[owner_kind]
        return (
            await session.execute(select(BillingAccount).where(column == owner_id))
        ).scalar_one_or_none()

    async def insert_if_absent(
        self, session: AsyncSession, values: dict
    ) -> BillingAccount:
        """Create an owner's account, or return the one a concurrent request made."""
        owner_column = {
            BillingAccountOwnerKind.SCHOOL.value: "school_id",
            BillingAccountOwnerKind.ORGANISATION.value: "organisation_id",
            BillingAccountOwnerKind.PERSON.value: "owner_user_id",
        }[values["owner_kind"]]
        await session.execute(
            pg_insert(BillingAccount)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[owner_column])
        )
        account = (
            await session.execute(
                select(BillingAccount)
                .where(getattr(BillingAccount, owner_column) == values[owner_column])
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        return account

    async def set_customer(
        self, session: AsyncSession, account: BillingAccount, stripe_customer_id: str
    ) -> None:
        account.stripe_customer_id = stripe_customer_id
        await session.flush()
        if account.school_id is not None:
            # Dual write for the previous release's school billing code.
            await session.execute(
                pg_insert(SchoolBillingAccount)
                .values(
                    school_id=account.school_id,
                    stripe_customer_id=stripe_customer_id,
                    created_at=datetime.utcnow(),
                    updated_at=datetime.utcnow(),
                )
                .on_conflict_do_nothing()
            )

    async def accounts_for_member(
        self, session: AsyncSession, user_id: UUID
    ) -> list[BillingAccount]:
        return list(
            (
                await session.execute(
                    select(BillingAccount)
                    .join(
                        BillingAccountMember,
                        BillingAccountMember.billing_account_id == BillingAccount.id,
                    )
                    .where(BillingAccountMember.user_id == user_id)
                    .order_by(BillingAccount.created_at)
                )
            ).scalars()
        )

    async def get_member(
        self, session: AsyncSession, account_id: UUID, user_id: UUID
    ) -> BillingAccountMember | None:
        return await session.get(BillingAccountMember, (account_id, user_id))

    async def list_members(
        self, session: AsyncSession, account_id: UUID
    ) -> list[tuple[BillingAccountMember, User]]:
        return [
            (member, user)
            for member, user in (
                await session.execute(
                    select(BillingAccountMember, User)
                    .join(User, User.id == BillingAccountMember.user_id)
                    .where(BillingAccountMember.billing_account_id == account_id)
                    .order_by(BillingAccountMember.created_at)
                )
            ).all()
        ]

    async def add_member(
        self,
        session: AsyncSession,
        account_id: UUID,
        user_id: UUID,
        granted_by: UUID | None,
    ) -> None:
        await session.execute(
            pg_insert(BillingAccountMember)
            .values(
                billing_account_id=account_id, user_id=user_id, granted_by=granted_by
            )
            .on_conflict_do_nothing()
        )

    async def remove_member(
        self, session: AsyncSession, member: BillingAccountMember
    ) -> None:
        await session.delete(member)
        await session.flush()

    async def count_members(self, session: AsyncSession, account_id: UUID) -> int:
        return (
            await session.execute(
                select(func.count()).where(
                    BillingAccountMember.billing_account_id == account_id
                )
            )
        ).scalar_one()

    async def pending_invitations(
        self, session: AsyncSession, account_id: UUID, now
    ) -> list[BillingAccountInvitation]:
        return list(
            (
                await session.execute(
                    select(BillingAccountInvitation)
                    .where(
                        BillingAccountInvitation.billing_account_id == account_id,
                        BillingAccountInvitation.accepted_at.is_(None),
                        BillingAccountInvitation.revoked_at.is_(None),
                        BillingAccountInvitation.expires_at > now,
                    )
                    .order_by(BillingAccountInvitation.created_at)
                )
            ).scalars()
        )

    async def open_invitation_for_email(
        self, session: AsyncSession, account_id: UUID, email: str
    ) -> BillingAccountInvitation | None:
        return (
            await session.execute(
                select(BillingAccountInvitation)
                .where(
                    BillingAccountInvitation.billing_account_id == account_id,
                    BillingAccountInvitation.email == email,
                    BillingAccountInvitation.accepted_at.is_(None),
                    BillingAccountInvitation.revoked_at.is_(None),
                )
                .with_for_update()
            )
        ).scalar_one_or_none()

    async def invitation_by_token_hash(
        self, session: AsyncSession, token_hash: str
    ) -> BillingAccountInvitation | None:
        return (
            await session.execute(
                select(BillingAccountInvitation)
                .where(BillingAccountInvitation.token_hash == token_hash)
                .with_for_update()
            )
        ).scalar_one_or_none()


class SchoolSponsorshipRepository:
    async def get(
        self, session: AsyncSession, sponsorship_id: UUID, *, for_update: bool = False
    ) -> SchoolSponsorship | None:
        statement = select(SchoolSponsorship).where(
            SchoolSponsorship.id == sponsorship_id
        )
        if for_update:
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return (await session.execute(statement)).scalar_one_or_none()

    async def add(self, session: AsyncSession, sponsorship: SchoolSponsorship) -> None:
        session.add(sponsorship)
        await session.flush()

    async def list_for_account(
        self,
        session: AsyncSession,
        account_id: UUID,
        *,
        status: SchoolSponsorshipStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[tuple[SchoolSponsorship, School | None]]:
        query = (
            select(SchoolSponsorship, School)
            .outerjoin(
                School,
                School.wriveted_identifier == SchoolSponsorship.school_id,
            )
            .where(SchoolSponsorship.billing_account_id == account_id)
        )
        # Unpaid sponsorships expire lazily, so filter on the status a reader
        # sees rather than the stored one.
        now = datetime.now(timezone.utc)
        stale = and_(
            SchoolSponsorship.status == SchoolSponsorshipStatus.OFFERED,
            SchoolSponsorship.expires_at <= now,
        )
        if status == SchoolSponsorshipStatus.OFFERED:
            query = query.where(SchoolSponsorship.status == status, not_(stale))
        elif status == SchoolSponsorshipStatus.EXPIRED:
            query = query.where(or_(SchoolSponsorship.status == status, stale))
        elif status is not None:
            query = query.where(SchoolSponsorship.status == status)
        return [
            (sponsorship, school)
            for sponsorship, school in (
                await session.execute(
                    query.order_by(
                        SchoolSponsorship.offered_at.desc(), SchoolSponsorship.id
                    )
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
        ]

    async def list_for_school(
        self, session: AsyncSession, school_uuid: UUID
    ) -> list[tuple[SchoolSponsorship, BillingAccount]]:
        return [
            (sponsorship, account)
            for sponsorship, account in (
                await session.execute(
                    select(SchoolSponsorship, BillingAccount)
                    .join(
                        BillingAccount,
                        BillingAccount.id == SchoolSponsorship.billing_account_id,
                    )
                    .where(SchoolSponsorship.school_id == school_uuid)
                    .order_by(SchoolSponsorship.offered_at.desc())
                )
            ).all()
        ]

    async def get_open(
        self, session: AsyncSession, account_id: UUID, school_uuid: UUID
    ) -> SchoolSponsorship | None:
        return (
            await session.execute(
                select(SchoolSponsorship).where(
                    SchoolSponsorship.billing_account_id == account_id,
                    SchoolSponsorship.school_id == school_uuid,
                    SchoolSponsorship.status.in_(OPEN_SPONSORSHIP_STATUSES),
                )
            )
        ).scalar_one_or_none()

    async def accepted_sponsor_names(
        self, session: AsyncSession, school_uuids: list[UUID]
    ) -> dict[UUID, str]:
        rows = await session.execute(
            select(SchoolSponsorship.school_id, BillingAccount.display_name)
            .join(
                BillingAccount,
                BillingAccount.id == SchoolSponsorship.billing_account_id,
            )
            .where(
                SchoolSponsorship.school_id.in_(school_uuids),
                SchoolSponsorship.status == SchoolSponsorshipStatus.ACCEPTED,
            )
        )
        return {school_id: name for school_id, name in rows.all()}

    async def get_accepted_for_school(
        self, session: AsyncSession, school_uuid: UUID
    ) -> SchoolSponsorship | None:
        return (
            await session.execute(
                select(SchoolSponsorship).where(
                    SchoolSponsorship.school_id == school_uuid,
                    SchoolSponsorship.status == SchoolSponsorshipStatus.ACCEPTED,
                )
            )
        ).scalar_one_or_none()

    async def expire_stale_offers(
        self,
        session: AsyncSession,
        now: datetime,
        *,
        account_id: UUID | None = None,
        school_uuid: UUID | None = None,
    ) -> None:
        """Close offers past their expiry so they stop holding open slots."""
        statement = (
            update(SchoolSponsorship)
            .where(
                SchoolSponsorship.status == SchoolSponsorshipStatus.OFFERED,
                SchoolSponsorship.expires_at <= now,
            )
            .values(status=SchoolSponsorshipStatus.EXPIRED, ended_at=now)
        )
        if account_id is not None:
            statement = statement.where(
                SchoolSponsorship.billing_account_id == account_id
            )
        if school_uuid is not None:
            statement = statement.where(SchoolSponsorship.school_id == school_uuid)
        await session.execute(statement)

    async def count_unpaid_for_account(
        self, session: AsyncSession, account_id: UUID
    ) -> int:
        """Sponsorships started but not yet paid for; payment accepts them."""
        return (
            await session.execute(
                select(func.count()).where(
                    SchoolSponsorship.billing_account_id == account_id,
                    SchoolSponsorship.status == SchoolSponsorshipStatus.OFFERED,
                )
            )
        ).scalar_one()

    async def count_offered_for_school(
        self, session: AsyncSession, school_uuid: UUID
    ) -> int:
        return (
            await session.execute(
                select(func.count()).where(
                    SchoolSponsorship.school_id == school_uuid,
                    SchoolSponsorship.status == SchoolSponsorshipStatus.OFFERED,
                )
            )
        ).scalar_one()

    async def subscriptions_for(
        self, session: AsyncSession, sponsorship_ids: list[UUID]
    ) -> list[Subscription]:
        if not sponsorship_ids:
            return []
        return list(
            (
                await session.execute(
                    select(Subscription).where(
                        Subscription.school_sponsorship_id.in_(sponsorship_ids)
                    )
                )
            ).scalars()
        )

    async def attempts_for_many(
        self, session: AsyncSession, sponsorship_ids: list[UUID]
    ) -> list[SchoolBillingAttempt]:
        if not sponsorship_ids:
            return []
        return list(
            (
                await session.execute(
                    select(SchoolBillingAttempt)
                    .where(
                        SchoolBillingAttempt.school_sponsorship_id.in_(sponsorship_ids)
                    )
                    .order_by(SchoolBillingAttempt.created_at.desc())
                )
            ).scalars()
        )

    async def attempts_for(
        self, session: AsyncSession, sponsorship_id: UUID
    ) -> list[SchoolBillingAttempt]:
        return list(
            (
                await session.execute(
                    select(SchoolBillingAttempt)
                    .where(SchoolBillingAttempt.school_sponsorship_id == sponsorship_id)
                    .order_by(SchoolBillingAttempt.created_at.desc())
                )
            ).scalars()
        )

    async def active_customer_price_ids(
        self, session: AsyncSession, stripe_customer_id: str, now: datetime
    ) -> set[str]:
        """Prices of live subscriptions on a customer, to keep one currency."""
        return set(
            (
                await session.execute(
                    select(Subscription.product_id).where(
                        Subscription.stripe_customer_id == stripe_customer_id,
                        Subscription.is_active.is_(True),
                        Subscription.expiration > now,
                    )
                )
            ).scalars()
        )


billing_account_repository = BillingAccountRepository()
school_sponsorship_repository = SchoolSponsorshipRepository()
