"""Invite billing administrators by email.

Revision ID: d9b3f6c2a481
Revises: c4e8a1f2d907
"""

import sqlalchemy as sa

from alembic import op

revision = "d9b3f6c2a481"
down_revision = "c4e8a1f2d907"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "billing_account_invitations",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("invited_by", sa.Uuid(), nullable=True),
        sa.Column("accepted_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["billing_account_id"],
            ["billing_accounts.id"],
            name="fk_billing_account_invitation_account",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by"],
            ["users.id"],
            name="fk_billing_account_invitation_invited_by",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["accepted_by"],
            ["users.id"],
            name="fk_billing_account_invitation_accepted_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        "ix_billing_account_invitations_billing_account_id",
        "billing_account_invitations",
        ["billing_account_id"],
    )
    op.create_index(
        "uq_billing_account_invitation_pending_email",
        "billing_account_invitations",
        ["billing_account_id", "email"],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"),
    )


def downgrade():
    op.drop_table("billing_account_invitations")
