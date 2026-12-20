# NotebookLM automatic upload — Plan

> **Purpose:** periodically upload the exported database (the single
> Markdown document from `manage.py export_markdown`) to a NotebookLM
> notebook and remove the previously uploaded copy, with no manual steps
> except where the platform forces them.

## Decisions (2026-12-18)

- **Official Gemini Notebook API** (`notebook.googleapis.com`, Public
  Preview) over the unofficial `notebooklm-py` library: stable OAuth, but
  it can create/list/upload sources and **cannot delete yet** (deletion is
  on Google's roadmap). The old source is deleted manually in the
  NotebookLM UI, prompted by the sync log; the delete call is isolated in
  `delete_source()` for a one-place swap when Google ships it.
- **Personal Google account** (Workspace is rejected in preview), reusing
  the farm-backup project's **published-but-unverified** consent app —
  publishing status (not verification) is what stops the 7-day refresh
  token expiry. A separate Desktop OAuth client + token file in the same
  project keeps rclone's grant untouched.
- **Nightly**, after `scripts/backup.sh`, as its own cron line (independent
  failure domains), with `manage.py fingerprint` change detection exactly
  like the backup's skip logic.

## Design

1. Preflight: refresh token → `GetNotebook`/`ListSources`; fail before
   exporting on a dead token.
2. Reconcile a pending marker from an interrupted run by display name
   (adopt / wait / discard) — no blind duplicate uploads.
3. Fingerprint unchanged → `skip`, no export/upload; forced re-upload
   after `FARM_NOTEBOOKLM_FORCE_AFTER_DAYS` (7) or `--force`; fingerprint
   failure → full upload.
4. Export inside the `web` container, copy out, validate (size/words/
   UTF-8/sections vs. Google's 200 MiB / 500k-word limits).
5. Write pending marker → multipart `UploadSource` (`text/markdown`,
   dated display name) → poll `PROCESSING → ACTIVE/FAILED`. `FAILED` or
   timeout leaves the old source current/authoritative.
6. On `ACTIVE` only: atomically save state (current + previous source,
   fingerprint), log `ACTION REQUIRED` naming the previous source for
   manual UI deletion, warn on any stale auto-export sources.

Host-side only (`scripts/`, stdlib `urllib`, no new dependencies): the
OAuth refresh token lives on the host at
`~/.config/farm/notebooklm-token.json` (600), never in the repo/image.

## Implementation status (2026-12-18, v2.12.0)

Implemented:

- `scripts/notebooklm_sync.py` — sync engine above (`--dry-run`,
  `--force`, `--list-sources`, `--local`; env-configured notebook/token/
  state/healthcheck), `delete_source()` stub documenting the future
  `DELETE` wiring.
- `scripts/notebooklm_sync.sh` — flock/logging/`last-run.txt` wrapper
  mirroring `backup.sh`; `scripts/notebooklm_auth.py` — one-time loopback
  OAuth+PKCE token minter.
- `apps/app_base/tests/test_notebooklm_sync.py` — 33 tests (token refresh
  incl. the `invalid_grant` publishing trap, multipart upload, pagination,
  401 retry, skip/upload/FAILED/timeout, pending adoption, stale warnings,
  auth helper), all green; existing export tests unaffected.
- `docs/guides/NOTEBOOKLM_SYNC.md` (+ index entry), `CHANGES.md`,
  `VERSION` 2.12.0.

Remaining operator one-time setup (cannot be automated): enable the
Notebook API + add the scope in the existing farm-backup project (keep
Drive scope, stay Published), create the desktop client, run
`notebooklm_auth.py`, copy the token to the host, create the notebook,
set `FARM_NOTEBOOKLM_NOTEBOOK` in crontab — all in the guide.

## Follow-up (2026-12-19, v2.14.0): per-entity notebook UID + button; cron ENTITY_ID

Implemented:

- Removed admin export card/endpoint (`farm_index.html`, `admin_export.py`,
  `admin/export-markdown/`, `test_admin_export.py`); `export_markdown` stays.
- `Entity.notebook_uid` (all entity types; optional, normalized, migration
  0015), inputs on `ProjectForm` + `PersonForm` templates and the admin form.
- `apps/app_base/entity_scope.py`: anchor-entity closure for
  `export_markdown --entity-id` / `build_markdown_document(entity_id=…)`;
  includes anchor, its operations (source/destination), ledger/adjustments/
  settlements/inventory/stakeholders/contacts/files/categories/notes/users;
  excludes unrelated entities' data and masks out-of-scope FK/M2M labels;
  snapshot only for the anchor.
- Entity detail button + `EntityNotebookUploadView` (`entity_notebook_upload`):
  shown for `notebook_uid` + `can_write`; builds/validates scoped export and
  uploads via shared stdlib client (`apps/app_base/notebooklm_client.py`,
  Django helper `apps/app_base/notebooklm.py`); credentials from `.env` /
  `docker-compose.yml` web env.
- Host sync now requires `ENTITY_ID`, resolves `notebook_uid` through
  `manage.py entity_notebook_target`, exports `--entity-id`, uses per-entity
  state/lock files, and skips via scoped-export SHA-256 after the fingerprint
  precheck. Wrapper/guide updated.
- Tests: `test_export_scope.py`, `test_notebook_upload.py`, updated host sync
  tests, Arabic translations; `VERSION` 2.14.0.
- Follow-up 2.14.1: removed `FARM_NOTEBOOKLM_TOKEN_FILE` / `--token-file`;
  both host script and web view read the same `FARM_NOTEBOOKLM_*` env keys,
  with the host script auto-loading `<app-dir>/.env` via `load_env_file`.
- Follow-up 2.16.0: export text corrected/expanded (entity types vs roles,
  System/World details, concrete issuance vs payment examples, transaction
  types usage, removed `## Financial snapshot`; added calculation formulas
  and reversal rules under `### How to calculate the key figures`).

## Follow-up (2026-12-20, v2.20.0): base + delta exports, saved range, header policies

Implemented:

- `EntityNotebookExport` one-to-one range/watermark row (`exported_from`,
  `exported_through`, `last_source_name`), cleared when `notebook_uid`
  changes; migration `0016_entitynotebookexport`; admin registration.
- `export_markdown --since/--until` change-time delta filtering over the full
  entity scope (FK/M2M labels still resolve against full scope); empty delta
  skipped; `MarkdownExport` metadata and `build_markdown_export()`.
- Export header additions: **Reversal policy**, **Adjustment mechanics**,
  delta merge rules; Base/Delta mode + range + row-count bullets; updated
  relationship map (single-row `InvoiceItemAdjustment`, `ExpenseLineAdjustment`)
  and adjustment wording.
- Entity detail: `Entity.notebook_url` link, saved range text, **Upload full
  database** reset action; first upload BASE, later DELTA; range persisted
  only when source is `ACTIVE` (bounded web poll, shared `poll_source`).
- `entity_notebook_mark_exported` command; `entity_notebook_target` includes
  range; host sync exports range via `--since/--until`, names BASE/DELTA
  sources, marks range after `ACTIVE` (including pending adoption), keeps old
  sources, and adds `--full`; `fingerprint` ignores the export-state table.
- Docs (`NOTEBOOKLM_SYNC.md`), Arabic catalog, `CHANGES.md`, `VERSION` 2.20.0;
  tests updated/added.
