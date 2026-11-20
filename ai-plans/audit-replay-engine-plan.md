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

## Debugging log (root causes fixed during development)

- Seed-category mapping, undone/hard-deleted traces (op #8/#13/#40),
  duplicate stakeholder from live-snapshot session reconstruction,
  `QuerySet.iterator()` with `prefetch_related`, natural-key hashing of nested
  dicts, payload `lines-*-id` model mapping, `--stdout` arg clash with
  `BaseCommand.stdout`, prelude trace binding leaking into later requests,
  `/dev/null` file-handle leak.
