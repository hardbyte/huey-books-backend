# BM25 experiment setup

Cloud SQL's [native BM25 preview](https://cloud.google.com/blog/products/databases/native-bm25-search-in-alloydb-and-cloud-sql) uses `pg_textsearch`. Enabling the extension prepares experiments; application search continues to use the queries described in [Search and indexes](search-and-indexes.md).


## Deployment order

1. Apply the infrastructure repository's `cloudsql.enable_pg_textsearch=on` flag to development, then production. Cloud SQL reports that this flag **requires an instance restart**. Preserve existing flags, and allow the instance to become healthy before migrating databases. See the infrastructure repository's `docs/cloudsql-bm25.md` for the import and rollout procedure.
2. Deploy the backend through its normal pipeline. Alembic revision `c13ed852fa90` creates `public.pg_textsearch` in each migrated database. Its definition is registered in `app/db/extensions.py` and `alembic/env.py` for future schema comparisons. A missing preload or unavailable extension fails deployment instead of silently skipping enablement.
3. Verify the installed version and index access method:

   ```sql
   SELECT extname, extversion FROM pg_extension WHERE extname = 'pg_textsearch';
   SELECT amname FROM pg_am WHERE amname = 'bm25';
   SHOW shared_preload_libraries;
   ```

The local development image pins pg_textsearch **1.3.1**. The migration installs the provider's default version; existing installations are not upgraded by application startup. Review extension upgrades separately and record the actual server version in every benchmark.

## Local development and CI

`docker/postgres.Dockerfile` builds the checksum-pinned upstream 1.3.1 release against PostgreSQL 18. Compose and the migration workflow use this image with the extension preloaded. Rebuild the database image with `docker compose build db`, then recreate the database container with `docker compose up -d db` and apply migrations. Keep existing volumes. A standalone PostgreSQL server also needs the extension files installed and the preload configured before applying migrations.

The integration test creates an isolated probe, builds a BM25 index and checks ranking. Migration CI tests a fresh installation and a ten-revision downgrade/re-upgrade.

## Bounded production probes

Use a privileged experiment connection and an explicit transaction for disposable probes. Keep statement and lock timeouts bounded. Start with a small synthetic table, then use a separately reviewed dataset/index for catalogue experiments:

```sql
BEGIN;
SET LOCAL statement_timeout = '10s';
SET LOCAL lock_timeout = '2s';
CREATE TEMP TABLE bm25_probe (id integer PRIMARY KEY, content text);
INSERT INTO bm25_probe VALUES
  (1, 'dragon books and dragon stories'),
  (2, 'gardening tips'),
  (3, 'books about dragon adventures');
CREATE INDEX ON bm25_probe USING bm25(content) WITH (text_config='english');
SELECT id, content <@> 'dragon' AS score
FROM bm25_probe ORDER BY content <@> 'dragon' LIMIT 2;
ROLLBACK;
```

The distance operator sorts ascending: more negative scores rank higher. See [Cloud SQL's extension guide](https://docs.cloud.google.com/sql/docs/postgres/pg-textsearch). Evaluate tenant/library filters, authorless works, series cardinality, popularity weighting, typo/substring behavior and relevance before routing user searches to it. In particular, test restrictive filters and result counts against the installed version: upstream [1.3.1 documentation](https://github.com/timescale/pg_textsearch/blob/v1.3.1/README.md) describes limitations when filtering top-k results. Track experiments in [issue #779](https://github.com/hardbyte/huey-books-backend/issues/779).

## December 2026 trial and results

Revision `766acb52f237` added an unweighted `content` column and a BM25 index to `search_view_v1`, plus a flag that swapped `ts_rank` for BM25 while keeping the `websearch_to_tsquery` match predicate and popularity multiplier. Revision `0b86975f544a` removed both after the evaluation below. `GET /v1/search` received no production traffic during the trial, so live sampling produced no data.

The offline evaluation used a production snapshot of 96,798 works, pg_textsearch 1.3.1 on PostgreSQL 18.7, and 108 metadata-derived queries in 19 families at five library scopes (540 cases per engine, 249 judged). Timings are warm local SQL, not API latency.

| Engine | nDCG@10 | hit@10 | p50 | p95 |
|---|---:|---:|---:|---:|
| `fts_weighted_popularity` (current search) | 0.653 | 0.719 | 0.28 ms | 1.3 ms |
| `bm25_fts_popularity` (BM25 score, current match predicate) | 0.657 | 0.739 | 0.29 ms | 3.0 ms |
| `bm25_index` (ordered BM25 index scan) | 0.716 | 0.807 | 1.24 ms | 20.3 ms |
| `bm25_exact` (exhaustive BM25 reference) | 0.716 | 0.807 | 62 ms | 962 ms |
| `trgm_title_knn` (title trigram distance) | 0.704 | 0.783 | 17.5 ms | 30 ms |

- Swapping the scorer alone is within noise of current search.
- The ordered index scan matched exhaustive scoring in every case, including the smallest library scope, but that scope was slower (p95 54 ms) because the scan filters after retrieval.
- Pure BM25's gain comes from typo (0 to 0.94) and short-title queries (0.25 to 0.50), because its terms are OR-ed. It regresses prefix queries (0.96 to 0.49). No engine handled single-word typos, single-word prefixes or accents.
- Scoring every full-text match with `<@>` re-tokenizes `content` per row, so broad queries cost far more than `ts_rank`.
- Concurrent refreshes grew the BM25 index without returning space to `VACUUM`; `REINDEX INDEX CONCURRENTLY` restored the built size.

A future attempt should combine BM25 index retrieval with a prefix or trigram path for short and partial input, and measure it with `scripts/search_evaluation` before adding anything to the search view. Judgments are silver labels, not human relevance ratings.

## Rollback

An application rollback can leave the unused extension installed. The migration's downgrade uses `DROP EXTENSION ... RESTRICT`: it refuses to remove an extension that experiment indexes depend on. Inventory and explicitly remove experiment objects before downgrading. Do not use `CASCADE`. Removing the Cloud SQL flag is a separate infrastructure change requiring another restart, and must follow removal of extension dependencies from every database on the instance.
