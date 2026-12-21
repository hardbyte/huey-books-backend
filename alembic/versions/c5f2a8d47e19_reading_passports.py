"""Keep readers' progress through a booklist in reading passports.

Revision ID: c5f2a8d47e19
Revises: b3e8f1a9c274
"""

import sqlalchemy as sa

from alembic import op

revision = "c5f2a8d47e19"
down_revision = "b3e8f1a9c274"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reading_passports",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("booklist_id", sa.Uuid(), nullable=False),
        sa.Column("school_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["booklist_id"],
            ["book_lists.id"],
            name="fk_reading_passport_booklist",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["school_id"],
            ["schools.wriveted_identifier"],
            name="fk_reading_passport_school",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )
    op.create_index(
        "ix_reading_passports_booklist_id", "reading_passports", ["booklist_id"]
    )
    op.create_index(
        "ix_reading_passports_school_id", "reading_passports", ["school_id"]
    )
    op.create_table(
        "reading_passport_stamps",
        sa.Column("passport_id", sa.Uuid(), nullable=False),
        sa.Column("work_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["passport_id"],
            ["reading_passports.id"],
            name="fk_reading_passport_stamp_passport",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["work_id"],
            ["works.id"],
            name="fk_reading_passport_stamp_work",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("passport_id", "work_id"),
    )
    op.create_index(
        "ix_reading_passport_stamps_work_id", "reading_passport_stamps", ["work_id"]
    )


def downgrade():
    op.drop_table("reading_passport_stamps")
    op.drop_table("reading_passports")
