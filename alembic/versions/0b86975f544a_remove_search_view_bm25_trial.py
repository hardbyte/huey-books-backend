"""Remove the catalogue search view's BM25 trial column and index.

The offline evaluation on issue #779 found no ranking gain from the trial, so
search_view_v1 returns to its pre-trial definition. Offline benchmarks build
their own BM25 index from a snapshot and do not need this one.

Revision ID: 0b86975f544a
Revises: f1b6d2e8a3c4
"""

from sqlalchemy import text

from alembic import op

revision = "0b86975f544a"
down_revision = "f1b6d2e8a3c4"
branch_labels = None
depends_on = None

SELECT_COLUMNS = """
SELECT w.id AS work_id,
       coalesce(authors.author_ids, '[]'::jsonb) AS author_ids,
       NULL::integer AS series_id,
       setweight(to_tsvector('english', coalesce(w.title, '')), 'A') ||
       setweight(to_tsvector('english', coalesce(w.subtitle, '')), 'C') ||
       setweight(to_tsvector('english', coalesce(authors.names, '')), 'C') ||
       setweight(to_tsvector('english', coalesce(series.titles, '')), 'B') AS document"""

SOURCES = """
FROM public.works w
LEFT JOIN (
    SELECT awa.work_id,
           jsonb_agg(a.id ORDER BY a.id) AS author_ids,
           string_agg(concat_ws(' ', a.first_name, a.last_name), ' ' ORDER BY a.id) AS names
    FROM public.author_work_association awa
    JOIN public.authors a ON a.id = awa.author_id
    GROUP BY awa.work_id
) authors ON authors.work_id = w.id
LEFT JOIN (
    SELECT swa.work_id, string_agg(s.title, ' ' ORDER BY s.id) AS titles
    FROM public.series_works_association swa
    JOIN public.series s ON s.id = swa.series_id
    GROUP BY swa.work_id
) series ON series.work_id = w.id
"""

BM25_DEFINITION = (
    SELECT_COLUMNS
    + """,
       concat_ws(' ', w.title, w.subtitle, authors.names, series.titles) AS content"""
    + SOURCES
)

PLAIN_DEFINITION = SELECT_COLUMNS + SOURCES


def replace_view(definition: str, bm25: bool) -> None:
    """Build the replacement beside the live view so readers keep the old one until the swap."""
    connection = op.get_bind()
    quote = connection.dialect.identifier_preparer.quote
    owner = connection.scalar(
        text(
            "SELECT pg_get_userbyid(relowner) FROM pg_class "
            "WHERE oid = 'public.search_view_v1'::regclass"
        )
    )
    grants = (
        connection.execute(
            text("""
        SELECT grantee, privilege_type, is_grantable,
               CASE WHEN grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(grantee) END AS role
        FROM pg_class, LATERAL aclexplode(coalesce(relacl, acldefault('r', relowner)))
        WHERE oid = 'public.search_view_v1'::regclass
    """)
        )
        .mappings()
        .all()
    )
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL statement_timeout = '120s'")
    op.execute(
        "CREATE MATERIALIZED VIEW public.search_view_replacement AS " + definition
    )
    op.execute(
        "CREATE INDEX ix_search_replacement_document ON public.search_view_replacement USING gin (document)"
    )
    op.execute(
        "CREATE UNIQUE INDEX uix_search_replacement ON public.search_view_replacement (work_id)"
    )
    if bm25:
        op.execute(
            "CREATE INDEX ix_search_replacement_content_bm25 ON public.search_view_replacement "
            "USING bm25 (content) WITH (text_config = 'english')"
        )
    default_roles = (
        connection.execute(
            text("""
        SELECT DISTINCT CASE WHEN grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(grantee) END AS role,
                        grantee = 0 AS is_public
        FROM pg_class, LATERAL aclexplode(coalesce(relacl, acldefault('r', relowner)))
        WHERE oid = 'public.search_view_replacement'::regclass
    """)
        )
        .mappings()
        .all()
    )
    for role in default_roles:
        target = "PUBLIC" if role["is_public"] else quote(role["role"])
        op.execute(f"REVOKE ALL ON public.search_view_replacement FROM {target}")
    for grant in grants:
        target = "PUBLIC" if grant["grantee"] == 0 else quote(grant["role"])
        option = " WITH GRANT OPTION" if grant["is_grantable"] else ""
        op.execute(
            f"GRANT {grant['privilege_type']} ON public.search_view_replacement TO {target}{option}"
        )
    op.execute(
        f"ALTER MATERIALIZED VIEW public.search_view_replacement OWNER TO {quote(owner)}"
    )
    op.execute("DROP MATERIALIZED VIEW public.search_view_v1")
    op.execute(
        "ALTER MATERIALIZED VIEW public.search_view_replacement RENAME TO search_view_v1"
    )
    op.execute(
        "ALTER INDEX public.ix_search_replacement_document RENAME TO ix_search_document"
    )
    op.execute(
        "ALTER INDEX public.uix_search_replacement RENAME TO uix_search_view_work_id"
    )
    if bm25:
        op.execute(
            "ALTER INDEX public.ix_search_replacement_content_bm25 RENAME TO ix_search_content_bm25"
        )
    op.execute("""
        INSERT INTO public.search_index_refreshes(index_name, source_snapshot_at, refreshed_at)
        VALUES ('search_view_v1', transaction_timestamp(), clock_timestamp())
        ON CONFLICT (index_name) DO UPDATE
        SET source_snapshot_at = EXCLUDED.source_snapshot_at, refreshed_at = EXCLUDED.refreshed_at
    """)
    op.execute("ANALYZE public.search_view_v1")


def upgrade() -> None:
    replace_view(PLAIN_DEFINITION, bm25=False)


def downgrade() -> None:
    replace_view(BM25_DEFINITION, bm25=True)
