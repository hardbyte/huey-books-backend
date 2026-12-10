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

## Application trial

`search_view_v1` carries `content`, the same unweighted `concat_ws` text the private evaluation tooling indexes, and `ix_search_content_bm25`, a BM25 index on it (`text_config='english'`, default `k1`/`b`). Concurrent refreshes maintain the index like any other.

`SEARCH_RANKING` selects the lexical factor of `GET /v1/search`:

- `native` (default): `ts_rank` over the weighted tsvector.
- `bm25`: `-(content <@> to_bm25query(query, 'public.ix_search_content_bm25'))`.

Both keep the `websearch_to_tsquery` match predicate, the `1 + log(1 + frequency)` popularity multiplier and the `work_id` tie-break. Results, counts, pagination and highlighting are unchanged; only order differs. Empty queries still browse by popularity. This isolates the scorer: BM25 has no field weights, so title matches lose the boost the native `A` weight gives them.

WRIVETED admins and backend service accounts can pass `ranking=native|bm25` to compare one request. Other callers receive 403.

`SEARCH_RANKING_COMPARISON_RATE` (default 0) samples non-empty searches. A sampled request retrieves the same page with both rankings, in random order, inside a savepoint with a 1-second statement timeout, then logs `Search ranking comparison`: durations, result count, top-1 match, overlap in the first 10 and whether order differs. It logs no query text or work IDs. Timeouts log `Search ranking comparison failed` with `sqlstate=57014`. Sampled requests pay for both retrievals before responding, so keep the rate low.

### Cost of scoring every match

BM25 here scores every matching row outside the index: `<@>` re-tokenizes `content` for each row. On a synthetic 150,000-work catalogue (local PostgreSQL 18, pg_textsearch 1.3.1, warm cache, limit 20), median page retrieval was:

| Query band | Median matches | Native | BM25 |
|---|---:|---:|---:|
| Top-20 terms | 6,208 | 32 ms | 143 ms |
| Terms ranked 200 to 1,000 | 193 | 1.5 ms | 4.5 ms |
| Terms ranked 5,000+ | 13 | 0.6 ms | 0.9 ms |
| Whole titles | 1 | 0.8 ms | 1.0 ms |

The most frequent term matched 41,159 works: summing `ts_rank` took 24 ms and BM25 656 ms. Synthetic vocabulary says nothing about relevance, and real query and term distributions decide whether this matters. Measure production with a low comparison rate before changing `SEARCH_RANKING`.

The index's own ordered scan (`ORDER BY content <@> ... LIMIT n`) returned the same broad query in about 1 ms. It cannot apply the popularity multiplier and treats query terms as OR. Using it needs the indexed-versus-exhaustive checks described above.

### Index size

A fresh build was 5 MB for the synthetic catalogue. Each concurrent refresh that changed 1% of works added about 200 kB, and `VACUUM` and `bm25_force_merge` did not return the space. Replacing every row through a concurrent refresh grew it to 47 MB. Track `pg_relation_size('ix_search_content_bm25')`; `REINDEX INDEX CONCURRENTLY` restores the built size.

## Rollback

Set `SEARCH_RANKING=native` and `SEARCH_RANKING_COMPARISON_RATE=0` to stop using the index without a deployment. Downgrading revision `766acb52f237` rebuilds `search_view_v1` without `content` or the BM25 index. An application rollback can leave the unused extension installed. The migration's downgrade uses `DROP EXTENSION ... RESTRICT`: it refuses to remove an extension that experiment indexes depend on. Inventory and explicitly remove experiment objects before downgrading. Do not use `CASCADE`. Removing the Cloud SQL flag is a separate infrastructure change requiring another restart, and must follow removal of extension dependencies from every database on the instance.
