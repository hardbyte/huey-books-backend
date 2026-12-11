"""Record the free-access trial end on a school billing attempt.

Revision ID: a7c3e9f1b2d4
Revises: 766acb52f237
"""

import sqlalchemy as sa

from alembic import op

revision = "a7c3e9f1b2d4"
down_revision = "766acb52f237"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "school_billing_attempts",
        sa.Column("trial_end", sa.DateTime(), nullable=True),
    )


def downgrade():
    op.drop_column("school_billing_attempts", "trial_end")
