# Query-result caching

Phase 1 caches **computed values** — report statements and entity money
aggregates — never querysets or model instances. A computation that runs
against the database once is served from the cache on later calls until a
committed ledger write invalidates it.

## How it works

- Entry point: `get_or_set(namespace, parts, producer)` in
  `apps/app_base/cache.py`. On a miss it runs `producer()` (the real
  queries) and stores the result; on a hit it returns the stored value
  without touching the database. `None` results are never stored.
- **All ledger-cached data uses the single `"ledger"` namespace**,
  distinguished by key parts: `("entity", "balance_at", pk, as_of)`,
  `("report", "income_statement", pk, start, end)`, and so on. Every key
  embeds the current ledger *generation*; entries stored under an older
  generation are unreachable orphans that expire by TTL.
- **Invalidation:** saving a ledger-affecting model (see
  `LEDGER_MODEL_LABELS` in `apps/app_base/cache.py` — transactions,
  operations, adjustments, invoice items, movement lines, products,
  product templates, expense lines, capital valuations, entities) bumps
  the generation via `transaction.on_commit` in `BaseModel.save()`, so
  only *committed* writes invalidate. Hard deletes bypass `save()`, so a
  `post_delete` receiver bumps the generation for them instead.
- **TTL backstop:** `FARM_CACHE_TIMEOUT` seconds (default 300) bounds how
  long an orphaned entry can linger and how long data can be stale if an
  invalidation bump is ever lost (see Limitations).

## What is cached (Phase 1)

- Report builders in `apps/app_report/reporting.py` (all except
  `sold_animal_profitability`, whose rows embed live `Operation`/`Product`
  instances for template rendering — cached values must stay plain
  picklable data).
- `Entity.balance_at` / `payables_at` / `receivables_at` / `profit_loss`
  in `apps/app_entity/models/__init__.py` (the `_*_compute` methods hold
  the uncached queries).

Rules for anything new: store only plain picklable data
(`Decimal`/`date`/`str`/`bool`/dict/list); resolve lazy translations to
`str` first and include `get_language()` in the key when localized text
is stored (see `reporting._plain` / `basic_numbers`); never cache
querysets, model instances, or anything user/session-dependent.

## Backend and configuration

- Production: `FileBasedCache` (`DJANGO_CACHE_DIR`, default
  `<repo>/cache`; Docker uses `/data/cache` on the data volume). Shared
  by all gunicorn workers in the single deployment container; no extra
  service or dependency.
- Tests: `DummyCache` by default (a process-wide cache would leak values
  between tests with rolled-back databases). Cache-specific tests opt
  into locmem via `@override_settings(CACHES=...)`.
- Every cache failure is swallowed (logged, treated as a miss): caching
  must never break a page load or a ledger write.

## Limitations / upgrade path

- The file backend's `incr` (generation bump) is not atomic across
  workers: two concurrent bumps can lose one increment, leaving stale
  entries served until the TTL backstop expires. Accepted for Phase 1.
- The file backend does not share across containers/hosts. If the
  deployment scales out (multiple instances, or Postgres-backed
  multi-worker setups), swap the backend to Redis — only
  `farm/settings.py` `CACHES` changes; the helper and invalidation
  design stay the same, and atomic `incr` removes the race above.
- Cached dict shapes: bump the cache `KEY_PREFIX`/`VERSION` in settings
  when a cached value's structure changes, or stale-shaped entries will
  be served until they expire.
