# Audit Replay Engine — Export & Replay Action Traces

**Status:** ✅ implemented and verified end-to-end (2026-11-20, v1.15.0)

## Problem

The farm database is filled by real rows. A schema change that requires a
custom `User` model (or any other breaking change) cannot be migrated with
`dumpdata`/`loaddata`-style serialization, and `migrate` alone cannot rebuild
meaning. We need a way to **reconstruct a user's action history** from the
`app_audit` journal and **replay it through real HTTP** into a fresh, seeded
database, so the rebuild is:

1. remove the DB → create `User(BaseModel)` → `app_audit`/`app_replay` changes →
   rebuild the new DB → migrate → manual seed + manual `FinancialCategory`
   creation → run a script that reads instances, infers the request, sends it,
   tests it, moves on (ordered by `created_at`).

## Architecture decisions

- **Separation**: `app_audit` records facts; `app_replay` owns replay policy.
  One-way dependency `app_replay` → `app_audit`. Per-model policy is a registry
  in `app_replay` (not base classes on business models).
- **Replay is re-execution, not inference**: each captured action is re-submitted
  with `django.test.Client` (real forms/views/middleware), so derived rows are
  recomputed by current code. The transitional step reconstructs from
  `SaveLog`s; a later capture-v2 will store real request/session data.
- **Scope**: replay covers user actions and mutating admin requests; `shell`,
  `RunPython`, `loaddata` are out of scope. CLI commands are deliberately *not*
  traced in this step: `seed` writes stay orphaned (`trace IS NULL`) because the
  seed fingerprint is built from them — wrapping them in a `command_trace()`
  would erase the fingerprint's evidence. A capture-v2 can trace CLI commands
  explicitly without touching that contract. No UI delete endpoints (project
  rule: domain actions only).
- **Timestamps — accepted drift**: `created_at`/`updated_at` become replay time.
  Only same-date list-ordering tiebreaks are affected
  (`apps/app_operation/views/list.py:76`).
- **Provenance — fresh**: replay generates new `ActionTrace`/`SaveLog` rows
  through the normal middleware. Historical `SaveLog`s are never imported as
  live rows; the bundle file is the archive.
- **Storage**: the DB is the journal; JSON (optionally gzip-able) files are
  transport. No pickle.
- **Users**: default unusable passwords, opt-in `--include-password-hashes`;
  existing usernames are mapped, existing passwords never overwritten;
  permissions exported as natural keys.
- **Secrets**: `app_audit.serialization` masks credential-named fields
  (`password`, `token`, `secret`, ...) at capture time.
- **Bundle format** `farm.audit-replay` v1: `source`, `seed` (+fingerprint),
  `users`, `prelude`, `traces`, `skipped`, `integrity.sha256` (tamper-sealed).
- **Seed fingerprint**: orphan `SaveLog(trace=NULL)` rows, scoped to
  `policy.seeded` models only; target must match before replay.
- **Hard-deleted traces are un-replayable**: `Operation.hard_delete()` bypasses
  the journal; a trace whose saved rows no longer exist is exported as skipped
  (reason recorded), else fund-balance history drifts.
- **Seed rows are re-mapped from natural keys** at replay start (never in
  prelude/traces, but their source PKs appear in trace payloads/kwargs).
- **Session reconstruction**: `project_setup` reads category relations and
  stakeholder links from the trace's own `create` saves (exact rows, no later
  leak-in); template assignment read live, filtered `created_at <= trace`.
  Purchase/sale wizard sessions rebuilt from operation/invoice-item/movement/
  payment saves.

## Implementation

New app `apps/app_replay` (registered in `INSTALLED_APPS`):

- `policy.py` — per-model `Policy` registry (natural keys, modes
  content/identity/derived, seeded flags).
- `naturals.py` — natural-key extraction from instances and shapes, hashable
  keys, `key_text` for messages.
- `bundle.py` — validate/load/dumps, canonical JSON, sha256 integrity seal.
- `adapters.py` — `KWARG_MODELS`/`PAYLOAD_MODELS` reference registries,
  session builders (`_project_setup_draft`, `_invoice_session`),
  `remap_session`, `MissingReference`.
- `export.py` — `build_bundle`, `build_seed`, `_missing_saves` (hard-delete
  detection), `_build_prelude` (with `PRELUDE_SKIP` for platform models),
  payload cleaning (csrf/files).
- `replay.py` — `replay_bundle` (seed-gap check/`--run-seed`, `_apply_users`,
  `_apply_prelude` with dependency retry, `_replay_trace` with SaveLog pairing
  and form-error diagnostics, `ReplayReport`).
- `models.py` + `0001_initial` — `ReplayRun` operational log (plain `Model`,
  deliberately outside the journal).
- Commands: `export_action_traces` (`--output`, `--to-stdout`,
  `--exclude-admin`, `--include-failed`, `--users`, `--include-password-hashes`)
  and `replay_action_traces` (`--dry-run`, `--limit`, `--from/--to`,
  `--stop-on-error`, `--skip-unsupported`, `--allow-existing`, `--run-seed`).

Audit change: `apps/app_audit/serialization.py` now masks
`SECRET_FIELD_NAMES` with `<redacted>` in every `SaveLog` shape.

Tests: `apps/app_replay/tests/` — `test_bundle`, `test_naturals`,
`test_adapters`, `test_export`, `test_replay`, `test_commands` (110 tests),
plus a serialization redaction test in `apps/app_audit/tests/test_context.py`.

## Verification (live DB)

- Export: 111 traces, 6 skipped (3 file uploads, 3 hard-deleted via the
  grace-window Undo), 0 prelude rows, 90 seed rows, 1 user. Dry-run URL
  resolution passes for all traces (admin `admin:<view>` fallback).
- Full replay into `tmp/replay-target.sqlite3` (fresh migrate + seed):
  **111 replayed, 0 skipped, 0 failed**. A source-vs-target diff
  (`tmp/verify_replay.py`, business fields only) is **OK on every model**:
  entities 14, stakeholders 19, categories 36, templates 57, products 48,
  invoice items 35, movement lines 48, operations 59, periods 12,
  transactions 121, expense lines 29, adjustments 2.
- `manage.py test apps.app_audit apps.app_replay --parallel=8` → 161 tests OK.

## Follow-up: deterministic movement batch numbers (2026-11-20, v1.16.0)

The random 8-hex `InventoryMovementLine.group_key` was the last business
column that differed between a database and its replay. Replaced with a
per-operation batch number (Option A of the follow-up analysis):

- `group_key` is now `PositiveIntegerField` **not null** — every line belongs
  to a batch; lines created in one submission share the number (1, 2, 3, ...
  within their operation) and a single line is a batch of one. A missing
  number is auto-assigned in `full_clean()` via `next_batch_number()` (counts
  soft-deleted rows, per operation, so it is replay-deterministic and immune
  to the grace-window hard delete).
- The batch-reverse URL now scopes by operation
  (`/movement-lines/batch-reverse/<operation_pk>/<group_key>/`) since batch
  numbers are only unique within their operation.
- Migrations `0020` (backfill existing random keys → 1..N per operation in
  creation order, raw SQL to avoid journal noise) and `0021` (number any
  unnumbered rows, then NOT NULL). Production data had zero unnumbered lines.
- All generation sites switched to `next_batch_number`: purchase, sale,
  birth/death/consumption, deferred movements, single-line and batch
  reversal (one shared number per reversal batch), the movement formset and
  the `create_movements` fallback.
- **Re-verified end-to-end**: export → fresh migrate+seed → replay =
  111 replayed, 0 failed, and the raw per-column diff now shows
  `inventorymovementline` differing only in `operation_id` (the accepted
  id-renumbering ripple) — `group_key` is byte-identical across the two DBs.
- Tests: 1814 unit tests OK (`apps`, parallel 10); new coverage for
  `next_batch_number` (per-op scope, soft-deleted rows, batch-of-one
  reversals) and the scoped batch-reverse URL.

## Follow-up: two-step replay verification (2026-11-20, v1.17.0)

The user's 2-step test, built as `manage.py verify_replay_roundtrip`
(`apps/app_replay/roundtrip.py` + `compare.py` + the command):

- **Step 1** — export DB1 → fresh migrate+seed+replay into DB2 → compare
  row by row. The literal expectation ("identical except
  `created_at`/`updated_at`") is achievable only with the documented
  acceptance classes, because the live DB has 3 grace-window hard-deleted
  operations whose traces are skipped on export:
  - id shifts (ops 8/13/40 removed → target contiguous) ripple into
    `operation_id` columns, `transaction.object_id` and
    `transaction.description` text;
  - `app_entity_entityfile` rows exist only in the source (file uploads are
    un-replayable);
  - `auth_user` password/`last_login`/`date_joined` are fresh;
  - provenance tables are regenerated by design.
- The comparator (raw sqlite3, `Counter` per column, no Django connection
  aliasing) pairs operations by creation order into a src→tgt id map — the
  pairing is verified pairwise on every business column — then realigns
  `operation_id` columns (source side only), `transaction.object_id` (only
  for the operation content type) and the four trailing description shapes
  (`(9)`, `#25`, `EXPENSE 28`, `Operation 13`), rewriting a number only when
  it is a map key.
- **Step 2** — export DB2 → replay into DB3 → compare all three pair by
  pair. DB2 has no gaps, no skipped traces, no file-upload rows, so the
  step-2 comparison includes `id` columns and must be byte-identical.
- Guards: abort on `replay_prelude` rows (not exportable) and on any skip in
  the step-2 export; trace counts must match.
- **Live-DB result**: step 1 = 29/29 tables OK with only the documented
  acceptance notes; step 2 = 29/29 byte-identical (ids included); cross-check
  DB1 vs DB3 = 29/29. The engine reaches a fixed point:
  `replay(replay(DB1)) == replay(DB1)`.
- Also applied the previously pending `app_replay` migration to the live DB
  (content type + 4 permissions), removing the last `auth_permission` gap.
- Two bugs found by the real run that the synthetic fixtures missed: the id
  map was applied to *both* sides (target ids are themselves source ids →
  double shift; fixed by mapping the source side only) and the `#N`
  description pattern matched mid-text entity ids (now trailing-anchored).
- Tests: 146 `app_replay` tests OK (35 new: comparator, pipeline with a fake
  subprocess runner, command output/errors).

## Follow-up: `--dumpdata` for external comparison (2026-11-22, v1.18.0)

The user wanted raw `manage.py dumpdata` output for each of the three
databases so a third-party diff tool can compare them:

- `verify_replay_roundtrip --dumpdata` writes `roundtrip-db{1,2,3}.json`
  (JSON, one object per line) into the work directory after each database
  reaches its final state, and always keeps them (the intermediate DBs and
  bundles still clean up unless `--keep`).
- Live-DB check of what an external diff sees:
  - db1 vs db2: 1440 vs 1420 rows — the documented classes (entityfile ×3,
    hard-delete ripple, timestamps, provenance).
  - db2 vs db3: same row set; differing rows are only fresh session keys,
    `app_audit.savelog.new_shape` (snapshots whose embedded timestamps are
    replay time), `actiontrace.duration_ms` and the `replayrun` metadata
    (`bundle_path`, `bundle_sha256`, `replayed_at`) — zero business columns.
- Tests: 147 `app_replay` tests OK (new coverage for the dumpdata sequence,
  env routing and retention without `--keep`).

## Follow-up: seamless user export/replay (2026-11-25, v1.19.0)

Plan: `/home/dr/.opencode/plan/user-export-replay-seamless-plan.md`
(changes 1–4 implemented; the BaseModel-user future-proofing stays parked).

- **`_apply_users` fully reconciles** existing users (seed-created
  admin/officer): identity fields, `is_staff`/`is_superuser` are applied,
  groups and permissions reconcile **set-wise** (add and remove), with a
  "reconciled to the bundle" note. The users section is the single source
  of truth for user state.
- **Admin user-management traces are skipped on export** with the reason
  "user state is covered by the bundle's users section", tracked in
  `doc["notes"]["user_state_skipped"]` and warned about by the command
  (points at `--users all`). The live DB has zero such traces, so the
  live export is unchanged (still 111 traces).
- **Inactive actors**: `is_active` is forced active during the trace loop
  (they were active when they acted); `_apply_final_user_flags` applies
  the bundle's final flag after the traces, with a note.
- **Password policy**: `report.users_without_password` counts created
  users without hashes; the replay notes "reset their passwords after
  the replay". Export command help documents `--users all` as the
  migration mode.
- Tests: 155 `app_replay` tests OK (8 new: reconcile, group/permission
  removal, forced-active + final flags, replay-level final state, the
  password note, the admin user-trace skip). Live roundtrip re-verified:
  both steps pass, 29/29 tables.

## Follow-up: batch_number + origin columns (2026-11-25, v1.20.0)

The user asked for a column on the auto-written tables (movement lines,
transactions, ...) plus an auto/manual distinction, backfilled from the
current data — executed before the User-model migration:

- **Design**: `batch_number` (write-event number scoped to the parent
  record) + `origin` (AUTO = same action as the parent, MANUAL = later).
  Products excluded (no operation FK); movement lines keep `group_key` as
  their batch and only gain `origin`.
- **Assignment**: implicit — `full_clean()` defaults (origin → MANUAL,
  batch → `next_batch_number(parent)`, counting soft-deleted rows) and
  explicit shared batches at every multi-row creation site: the creation
  formset (`BatchOriginInvoiceItemFormsetMixin`), purchase/sale/expense/
  capital-valuation proxies, adjustment `create_from_item_changes`, and a
  stashed `_transaction_batch()` shared by the issuance + one-shot payment
  post-save tasks.
- **Backfill**: timestamps do NOT cluster per event (verified: 58/61
  transaction parents have one timestamp per row) — the user's chosen
  timestamp rule would have split every batch — so both columns come from
  the journal instead: origin via the create-SaveLog trace vs the parent's
  creation trace (plus the orphaned-create-then-parent-update case, e.g.
  live expense lines 15/16), batch one per trace per parent in
  ``created_at`` order. Migrations carry an explicit ``MANUAL`` default
  before the NOT NULL flip (Django's sqlite rebuild otherwise fills
  leftover NULLs with ``''``) and depend on the audit app's last migration
  (fresh DBs have no journal at that point).
- **Live roundtrip re-verified**: 29/29 tables in all three comparisons,
  including the new columns — the code assignments equal the backfill, and
  step 2 stays byte-identical. Two real mismatches surfaced and were fixed:
  the ``''`` default (CharField), and expense lines 15/16 (out-of-band
  creation later updated by the creation trace — now AUTO per the refined
  rule).
- Tests: Transaction batch/origin unit tests + movement-line origin tests;
  migrations are coverage-omitted. Full suite pending at time of writing.

## Follow-up: replayable timestamps (2026-11-25, v1.21.0)

The user asked to stop the export/replay from erasing and re-stamping
`created_at` / `updated_at` / `deleted_at`, so the replayed database carries
the source's exact timestamps:

- **Model change**: `BaseModel` drops `auto_now_add` / `auto_now` for
  `default=timezone.now` + `editable=False` (`editable=False` is what the
  auto flags implied — it keeps the fields out of forms and out of
  `full_clean()` validation, which would otherwise reject a not-yet-defaulted
  `None`). `BaseModel.save()` re-stamps `updated_at` on every update (the
  former `auto_now`), including partial `update_fields` saves; `created_at`
  keeps its creation-time default. `_get_reverse_kwargs` now skips the three
  columns — previously `auto_now` masked the clone, so reversal records
  would have inherited the original's stamps.
- **Override mechanism** (`apps/app_base/timestamps.py`): a thread-local
  queue the replay runner installs around each replayed POST; every
  `BaseModel.save()` consumes the next matching entry (model+kind, then
  model-only for pre-journal kind drift) and applies the source values.
  Matches on the *concrete* model label — the first live roundtrip failed
  because operations are proxy models and `label_lower` is the proxy's.
- **Export**: save entries carry the journaled timestamps
  (`SaveLog.new_shape`), seed rows carry theirs (read from the live rows —
  an out-of-band update keeps its final `updated_at` only in the table).
  Bundle stays v1 with optional keys; old bundles replay unchanged.
- **Replay**: seed timestamps are patched onto the freshly seeded rows with
  raw SQL (an ORM re-save would re-run `Entity.save()`'s period sync and
  fabricate rows) formatted exactly the way Django's SQLite backend stores
  datetimes (naive UTC, space separator) — the first attempt wrote ISO
  strings and the raw-text comparator flagged every seed table. The replayed
  `ActionTrace.created_at` is pointed back at the source trace time, because
  `adapters._created_before()` filters session reconstruction by it: with
  replayed business rows carrying past timestamps but traces carrying replay
  time, a later export saw "rows that existed when the trace ran" wrongly
  (2 phantom prelude rows killed step 2). Prelude rows now keep their
  timestamps, and a soft-deleted prelude row is recreated already-soft-deleted.
- **Comparator**: timestamp columns are now compared in both steps (step 2
  stays byte-identical, ids included); `build_operation_id_map` verifies the
  timestamps per pair. `auth_user` credential columns remain the only
  accepted value differences.
- **Live proof**: roundtrip re-run after each fix; final run is 29/29 tables
  in all three comparisons with timestamps compared. Full suite: 1884 tests
  OK (19 new: BaseModel override/stamping tests, reversal timestamp
  regression, export/seed/prelude/flow timestamp tests, proxy-label test).

## Debugging log (root causes fixed during development)

- Seed-category mapping, undone/hard-deleted traces (op #8/#13/#40),
  duplicate stakeholder from live-snapshot session reconstruction,
  `QuerySet.iterator()` with `prefetch_related`, natural-key hashing of nested
  dicts, payload `lines-*-id` model mapping, `--stdout` arg clash with
  `BaseCommand.stdout`, prelude trace binding leaking into later requests,
  `/dev/null` file-handle leak.
