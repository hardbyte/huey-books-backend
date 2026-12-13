"""Invite another grown-up to look after some children.

Revision ID: b3e8f1a9c274
Revises: a7d2c9e41b60
"""

import sqlalchemy as sa

from alembic import op

revision = "b3e8f1a9c274"
down_revision = "a7d2c9e41b60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "guardian_invitations",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("invited_by", sa.Uuid(), nullable=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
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
            ["invited_by"],
            ["users.id"],
            name="fk_guardian_invitation_invited_by",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["accepted_by"],
            ["users.id"],
            name="fk_guardian_invitation_accepted_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        "ix_guardian_invitations_invited_by", "guardian_invitations", ["invited_by"]
    )
    op.create_table(
        "guardian_invitation_readers",
        sa.Column("invitation_id", sa.Uuid(), nullable=False),
        sa.Column("reader_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["invitation_id"],
            ["guardian_invitations.id"],
            name="fk_guardian_invitation_reader_invitation",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reader_id"],
            ["readers.id"],
            name="fk_guardian_invitation_reader_reader",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("invitation_id", "reader_id"),
    )
    op.create_index(
        "ix_guardian_invitation_readers_reader_id",
        "guardian_invitation_readers",
        ["reader_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_guardian_invitation_readers_reader_id",
        table_name="guardian_invitation_readers",
    )
    op.drop_table("guardian_invitation_readers")
    op.drop_index(
        "ix_guardian_invitations_invited_by", table_name="guardian_invitations"
    )
    op.drop_table("guardian_invitations")
