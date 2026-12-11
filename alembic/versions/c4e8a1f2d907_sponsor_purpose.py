"""Let a sponsorship be earmarked for a purpose before it has a school.

Revision ID: c4e8a1f2d907
Revises: b7d2e9a4c513
"""

import sqlalchemy as sa

from alembic import op

revision = "c4e8a1f2d907"
down_revision = "b7d2e9a4c513"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "school_sponsorships", sa.Column("purpose", sa.String(200), nullable=True)
    )
    op.add_column(
        "school_sponsorships", sa.Column("country_code", sa.String(3), nullable=True)
    )
    op.add_column(
        "school_sponsorships",
        sa.Column("stripe_subscription_id", sa.String(), nullable=True),
    )
    op.add_column(
        "school_sponsorships",
        sa.Column("paid_through", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint(
        "school_sponsorships_stripe_subscription_id_key",
        "school_sponsorships",
        ["stripe_subscription_id"],
    )
    op.alter_column("school_sponsorships", "school_id", nullable=True)
    op.create_check_constraint(
        "ck_school_sponsorship_school_or_purpose",
        "school_sponsorships",
        "school_id IS NOT NULL OR purpose IS NOT NULL",
    )


def downgrade():
    op.execute("DELETE FROM school_sponsorships WHERE school_id IS NULL")
    op.drop_constraint(
        "ck_school_sponsorship_school_or_purpose", "school_sponsorships", type_="check"
    )
    op.alter_column("school_sponsorships", "school_id", nullable=False)
    op.drop_constraint(
        "school_sponsorships_stripe_subscription_id_key",
        "school_sponsorships",
        type_="unique",
    )
    op.drop_column("school_sponsorships", "paid_through")
    op.drop_column("school_sponsorships", "stripe_subscription_id")
    op.drop_column("school_sponsorships", "country_code")
    op.drop_column("school_sponsorships", "purpose")
