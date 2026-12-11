"""Add billing accounts and school sponsorships.

Revision ID: b7d2e9a4c513
Revises: 766acb52f237
"""

import sqlalchemy as sa

from alembic import op

revision = "b7d2e9a4c513"
down_revision = "766acb52f237"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "billing_accounts",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("owner_kind", sa.String(length=20), nullable=False),
        sa.Column("school_id", sa.Uuid(), nullable=True),
        sa.Column("organisation_id", sa.Uuid(), nullable=True),
        sa.Column("owner_user_id", sa.Uuid(), nullable=True),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("billing_email", sa.String(length=320), nullable=True),
        sa.Column("stripe_customer_id", sa.String(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "owner_kind IN ('school', 'organisation', 'person')",
            name="ck_billing_account_owner_kind",
        ),
        sa.CheckConstraint(
            "num_nonnulls(school_id, organisation_id, owner_user_id) = 1"
            " AND (owner_kind = 'school') = (school_id IS NOT NULL)"
            " AND (owner_kind = 'organisation') = (organisation_id IS NOT NULL)"
            " AND (owner_kind = 'person') = (owner_user_id IS NOT NULL)",
            name="ck_billing_account_one_owner",
        ),
        sa.ForeignKeyConstraint(
            ["school_id"],
            ["schools.wriveted_identifier"],
            name="fk_billing_account_school",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organisation_id"],
            ["organisations.id"],
            name="fk_billing_account_organisation",
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"], ["users.id"], name="fk_billing_account_owner_user"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_billing_account_created_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id"),
        sa.UniqueConstraint("organisation_id"),
        sa.UniqueConstraint("owner_user_id"),
        sa.UniqueConstraint("stripe_customer_id"),
    )
    op.create_index(
        "ix_billing_accounts_created_by", "billing_accounts", ["created_by"]
    )

    op.create_table(
        "billing_account_members",
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=20), server_default="admin", nullable=False),
        sa.Column("granted_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("role IN ('admin')", name="ck_billing_account_member_role"),
        sa.ForeignKeyConstraint(
            ["billing_account_id"],
            ["billing_accounts.id"],
            name="fk_billing_account_member_account",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_billing_account_member_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["granted_by"],
            ["users.id"],
            name="fk_billing_account_member_granted_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("billing_account_id", "user_id"),
    )
    op.create_index(
        "ix_billing_account_members_user_id", "billing_account_members", ["user_id"]
    )

    op.create_table(
        "school_sponsorships",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("school_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("message", sa.String(length=1000), nullable=True),
        sa.Column("offered_by", sa.Uuid(), nullable=True),
        sa.Column("responded_by", sa.Uuid(), nullable=True),
        sa.Column(
            "offered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('offered', 'accepted', 'declined', 'withdrawn', 'expired', 'ended')",
            name="ck_school_sponsorship_status",
        ),
        sa.ForeignKeyConstraint(
            ["billing_account_id"],
            ["billing_accounts.id"],
            name="fk_school_sponsorship_billing_account",
        ),
        sa.ForeignKeyConstraint(
            ["school_id"],
            ["schools.wriveted_identifier"],
            name="fk_school_sponsorship_school",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["offered_by"],
            ["users.id"],
            name="fk_school_sponsorship_offered_by",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["responded_by"],
            ["users.id"],
            name="fk_school_sponsorship_responded_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_school_sponsorships_billing_account_id",
        "school_sponsorships",
        ["billing_account_id"],
    )
    op.create_index(
        "ix_school_sponsorships_school_status",
        "school_sponsorships",
        ["school_id", "status"],
    )
    op.create_index(
        "uq_school_sponsorship_one_accepted_per_school",
        "school_sponsorships",
        ["school_id"],
        unique=True,
        postgresql_where=sa.text("status = 'accepted'"),
    )
    op.create_index(
        "uq_school_sponsorship_one_open_per_account_school",
        "school_sponsorships",
        ["billing_account_id", "school_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('offered', 'accepted')"),
    )

    for table, prefix in (
        ("school_billing_attempts", "school_billing_attempt"),
        ("subscriptions", "subscription"),
    ):
        op.add_column(table, sa.Column("billing_account_id", sa.Uuid(), nullable=True))
        op.add_column(
            table, sa.Column("school_sponsorship_id", sa.Uuid(), nullable=True)
        )
        op.create_foreign_key(
            f"fk_{prefix}_billing_account",
            table,
            "billing_accounts",
            ["billing_account_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_foreign_key(
            (
                "fk_school_billing_attempt_sponsorship"
                if table == "school_billing_attempts"
                else "fk_subscription_school_sponsorship"
            ),
            table,
            "school_sponsorships",
            ["school_sponsorship_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_index(f"ix_{table}_billing_account_id", table, ["billing_account_id"])
        op.create_index(
            f"ix_{table}_school_sponsorship_id", table, ["school_sponsorship_id"]
        )

    # Every existing school customer becomes that school's own billing account.
    op.execute("""
        INSERT INTO billing_accounts
            (owner_kind, school_id, display_name, stripe_customer_id, created_at, updated_at)
        SELECT 'school', account.school_id, LEFT(school.name, 200), account.stripe_customer_id,
               account.created_at AT TIME ZONE 'UTC', account.updated_at AT TIME ZONE 'UTC'
        FROM school_billing_accounts account
        JOIN schools school ON school.wriveted_identifier = account.school_id
    """)
    # Until now every attempt was a school paying for itself.
    op.execute("""
        UPDATE school_billing_attempts attempt
        SET billing_account_id = account.id
        FROM billing_accounts account
        WHERE account.school_id = attempt.school_id
    """)
    # Only where the subscription's own school owns the customer it is on: a
    # payer who used a school's shareable link has no account to attribute.
    op.execute("""
        UPDATE subscriptions subscription
        SET billing_account_id = account.id
        FROM billing_accounts account
        WHERE account.school_id = subscription.school_id
          AND account.stripe_customer_id = subscription.stripe_customer_id
    """)


def downgrade():
    # The previous schema can only represent a school paying for itself.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM school_sponsorships)
               OR EXISTS (SELECT 1 FROM billing_accounts WHERE owner_kind <> 'school')
            THEN
                RAISE EXCEPTION 'Refusing to discard sponsorships or non-school billing accounts';
            END IF;
        END $$;
    """)
    for table in ("subscriptions", "school_billing_attempts"):
        op.drop_index(f"ix_{table}_school_sponsorship_id", table_name=table)
        op.drop_index(f"ix_{table}_billing_account_id", table_name=table)
    op.drop_constraint(
        "fk_subscription_school_sponsorship", "subscriptions", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_subscription_billing_account", "subscriptions", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_school_billing_attempt_sponsorship",
        "school_billing_attempts",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_school_billing_attempt_billing_account",
        "school_billing_attempts",
        type_="foreignkey",
    )
    for table in ("subscriptions", "school_billing_attempts"):
        op.drop_column(table, "school_sponsorship_id")
        op.drop_column(table, "billing_account_id")
    op.drop_table("school_sponsorships")
    op.drop_table("billing_account_members")
    op.drop_table("billing_accounts")
