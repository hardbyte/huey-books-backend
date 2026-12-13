"""Record the grown-ups who look after each child.

A child can be looked after by any number of grown-ups, so ownership moves from
the single readers.parent_id column to reader_guardians. parent_id is copied
across and mirrored by a trigger until every writer has moved to the new table;
a later revision drops it.

Revision ID: a7d2c9e41b60
Revises: 0b86975f544a
"""

import sqlalchemy as sa
from alembic_utils.pg_function import PGFunction
from alembic_utils.pg_trigger import PGTrigger

from alembic import op

revision = "a7d2c9e41b60"
down_revision = "0b86975f544a"
branch_labels = None
depends_on = None

MIRROR_READER_PARENT_TO_GUARDIANS = PGFunction(
    schema="public",
    signature="mirror_reader_parent_to_guardians()",
    definition="""returns trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public, pg_temp
    AS $function$
    BEGIN
        IF TG_OP = 'UPDATE' AND OLD.parent_id IS NOT NULL
           AND OLD.parent_id IS DISTINCT FROM NEW.parent_id THEN
            DELETE FROM public.reader_guardians
            WHERE reader_id = NEW.id AND user_id = OLD.parent_id;
        END IF;
        IF NEW.parent_id IS NOT NULL THEN
            INSERT INTO public.reader_guardians (reader_id, user_id, added_by)
            VALUES (NEW.id, NEW.parent_id, NEW.parent_id)
            ON CONFLICT (reader_id, user_id) DO NOTHING;
        END IF;
        RETURN NULL;
    END;
    $function$""",
)

READERS_MIRROR_PARENT_TO_GUARDIANS_TRIGGER = PGTrigger(
    schema="public",
    signature="readers_mirror_parent_to_guardians_trigger",
    on_entity="public.readers",
    is_constraint=False,
    definition=(
        "AFTER INSERT OR UPDATE OF parent_id ON public.readers"
        " FOR EACH ROW EXECUTE FUNCTION public.mirror_reader_parent_to_guardians()"
    ),
)


def upgrade() -> None:
    op.create_table(
        "reader_guardians",
        sa.Column("reader_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("added_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["reader_id"],
            ["readers.id"],
            name="fk_reader_guardian_reader",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_reader_guardian_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["added_by"],
            ["users.id"],
            name="fk_reader_guardian_added_by",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("reader_id", "user_id"),
    )
    op.create_index(
        "ix_reader_guardians_user_id", "reader_guardians", ["user_id"], unique=False
    )
    op.create_entity(MIRROR_READER_PARENT_TO_GUARDIANS)
    # The trigger goes in before the copy: creating it locks readers against
    # writes until this transaction commits, so no child is missed.
    op.create_entity(READERS_MIRROR_PARENT_TO_GUARDIANS_TRIGGER)
    op.execute(
        """
        INSERT INTO reader_guardians (reader_id, user_id, added_by, created_at)
        SELECT r.id, r.parent_id, r.parent_id, u.created_at
        FROM readers r
        JOIN users u ON u.id = r.id
        WHERE r.parent_id IS NOT NULL
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_entity(READERS_MIRROR_PARENT_TO_GUARDIANS_TRIGGER)
    op.drop_entity(MIRROR_READER_PARENT_TO_GUARDIANS)
    op.drop_index("ix_reader_guardians_user_id", table_name="reader_guardians")
    op.drop_table("reader_guardians")
