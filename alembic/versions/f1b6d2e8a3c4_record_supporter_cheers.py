"""Record supporter cheers and throttle reading alerts.

Revision ID: f1b6d2e8a3c4
Revises: e5a7c1d3b902
"""

import sqlalchemy as sa

from alembic import op

revision = "f1b6d2e8a3c4"
down_revision = "e5a7c1d3b902"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "supporter_reactions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("reading_event_id", sa.Uuid(), nullable=False),
        sa.Column("reader_id", sa.Uuid(), nullable=False),
        sa.Column("supporter_id", sa.Uuid(), nullable=False),
        sa.Column("emoji", sa.String(20), nullable=False),
        sa.Column("message", sa.String(280), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["reading_event_id"],
            ["events.id"],
            name="fk_supporter_reaction_event",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reader_id"],
            ["readers.id"],
            name="fk_supporter_reaction_reader",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["supporter_id"],
            ["users.id"],
            name="fk_supporter_reaction_supporter",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "reading_event_id", "supporter_id", name="uq_supporter_reaction_once"
        ),
    )
    op.create_index(
        "ix_supporter_reactions_reader_id", "supporter_reactions", ["reader_id"]
    )
    op.add_column(
        "supporter_reader_association",
        sa.Column("last_alerted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade():
    op.drop_column("supporter_reader_association", "last_alerted_at")
    op.drop_table("supporter_reactions")
