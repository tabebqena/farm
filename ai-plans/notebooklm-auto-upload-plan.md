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
