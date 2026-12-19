# NotebookLM sync

Each entity can carry a **NotebookLM notebook UID** (`Entity.notebook_uid`) and
send only its own data to that notebook, two ways:

- **Entity detail button** — staff click **Upload to NotebookLM** on the
  entity page; the app builds that entity's scoped Markdown export and uploads
  it as a new source to the notebook registered on the entity. The button is
  shown when `notebook_uid` is set (and hidden for read-only accounts).
- **Nightly cron script** (`scripts/notebooklm_sync.sh`) — one cron line per
  entity; requires `ENTITY_ID`, reads the entity row's `notebook_uid`, exports
  only that entity and uploads to its notebook.

The scoped export is built by `manage.py export_markdown --entity-id <id>` (any
`Entity` type works, not only projects). It contains the anchor entity, every
Operation where it is the source or destination, and the related transactions,
adjustments, settlements, invoice items, inventory movements/valuations/products/
medical records, stakeholders, contacts, files, categories, notes and referenced
users. Other entities appear only as referenced counterparties/stakeholders;
their own operations, transactions, products, notes and unrelated data are
excluded so the notebook cannot mix in another project's records (for example a
finished project). Relation cells never show out-of-scope names.

The export deliberately contains **no precomputed financial snapshot**: instead
its data-model section explains entity types vs roles, the virtual System/World
entities, issuance vs payment transactions, every transaction type's usage, and
exact formulas instructing NotebookLM to calculate fund balances, payables,
receivables and project P&L from the included rows.

> **The one limitation:** the official Gemini Notebook API is in Public
> Preview and has **no source-delete endpoint yet** — Google lists "Supporting
> deleting notebooks and sources" on its roadmap. So both the button and the
> sync upload a new dated snapshot and log/remind you to delete the previous
> source in the NotebookLM web UI. Until you delete it, the notebook holds two
> snapshots and answers can mix stale and current figures. When Google ships
> deletion, `delete_source()` in `apps/app_base/notebooklm_client.py` is the
> single place to wire it in.

The admin "Database export / Download Markdown" card was removed. The
management command remains for scripts and the entity upload flow.

## One-time setup

### 1. Google Cloud project and OAuth client (same project as the farm backup)

The backup's Google project and consent screen can be reused. What matters is
that the consent screen is **Published ("In production")** — not whether it is
verified: a *Testing* app's refresh tokens expire after 7 days (see
[Backup & restore](BACKUP_RESTORE.md)), while a published-but-unverified app
issues long-lived tokens, shows an "unverified app" warning you click through,
and is capped at 100 authorized users (irrelevant for single-operator use).

In that same project:

1. **Enable the API:** Google Cloud Console → APIs & Services → Library →
   enable **Gemini Notebook API** (`notebook.googleapis.com`).
2. **Add the scope:** Google Auth Platform → Data Access → add
   `https://www.googleapis.com/auth/notebook` alongside the existing Drive
   scope (do not remove or alter the Drive scope — `rclone` keeps using it).
   If the scope is unavailable, enable the API first, then use "Manually add
   scopes". You can skip the verification request for personal use; stay
   published + unverified. Confirm the publishing status still reads
   **In production** after saving.
3. **Create a new Desktop OAuth client** in that project (separate from
   rclone's client so each automation has its own token pool). Do **not** use
   the built-in `gcloud` client (Application Default Credentials) for the
   permanent setup: that shared client is not authorized for the sensitive
   `auth/notebook` scope and gets blocked.
4. Sign in at [notebook.google.com](https://notebook.google.com) once with a
   **personal Google Account** (Workspace accounts are rejected during
   preview). Create the notebook in the UI and copy its `<uuid>` from the URL:
   the API resource name is `notebooks/<uuid>`. Keep the notebook **private** —
   do not share it; it contains the full books for that entity.

### 2. Mint the OAuth credentials and put them in `.env`

`scripts/notebooklm_auth.py` runs the OAuth loopback flow (PKCE, stdlib-only)
and writes the token JSON:

```bash
# On the machine whose browser approves the consent (usually your laptop):
./scripts/notebooklm_auth.py --client-secret ~/Downloads/client_secret.json
```

Copy the values from the resulting JSON (`~/.config/farm/notebooklm-token.json`)
into the host's checkout `.env` (read by `docker compose`, Django and the host
sync script — see `.env.example`):

```dotenv
FARM_NOTEBOOKLM_CLIENT_ID=...
FARM_NOTEBOOKLM_CLIENT_SECRET=...
FARM_NOTEBOOKLM_REFRESH_TOKEN=...
# Optional GCP quota project id (the token JSON's project_id).
FARM_NOTEBOOKLM_PROJECT_ID=...
```

Both paths use these same four environment keys:
- the Django `web` container receives them through `docker-compose.yml`;
- the host cron script `scripts/notebooklm_sync.py` loads them from
  `<app-dir>/.env` automatically (real process env vars override the file).

There is no separate token-file path config. After editing `.env`, restart the
stack (`docker compose up -d`) for the web button. If the three required keys
are empty, clicking the button shows a clear "NotebookLM uploads are not
configured on this server" error; nothing is uploaded.

### 3. Set the entity's notebook UID

Edit the entity (project or person — any entity type) in the UI, paste the
notebook UID into **NotebookLM notebook UID** (a bare id, `notebooks/<id>`, or
the notebook URL all normalize to the bare id), and save. The entity detail
page then shows **Upload to NotebookLM** for staff accounts.

### 4. Cron for periodic sync (one line per entity)

On the host, as the deploy user:

```cron
PATH=/usr/local/bin:/usr/bin:/bin
MAILTO=you@example.com
30 2 * * *  /home/<deploy-user>/farm-hisab/scripts/backup.sh
45 2 * * *  ENTITY_ID=7 /home/<deploy-user>/farm-hisab/scripts/notebooklm_sync.sh
```

`ENTITY_ID` is **required** for the sync script; it reads the target
`notebook_uid` from that entity's row (there is no notebook environment
variable). Add one cron line per entity you want synced. If a row's
`notebook_uid` is later changed, the next run targets the new notebook. The
script loads the OAuth keys from the checkout `.env` automatically, so the
crontab does not need client id/secret/token variables.

`FARM_NOTEBOOKLM_HEALTHCHECK_URL` (optional) makes the sync ping
healthchecks.io on success and `/fail` on failure. A separate cron line (rather
than hooking into `backup.sh`) keeps failures independent.

## What a cron run does

`scripts/notebooklm_sync.sh` wraps `scripts/notebooklm_sync.py` with flock,
logging under `~/.farm-notebooklm/logs/`, and a one-line `last-run.txt`.

1. **Resolves the entity** via `manage.py entity_notebook_target --entity-id
   $ENTITY_ID` inside the `web` container: entity must exist and have a
   non-empty `notebook_uid`; otherwise it fails with a clear configuration
   error and uploads nothing.
2. **Preflights Google:** refreshes the access token and calls
   `GetNotebook` + `ListSources` on the entity's notebook before exporting.
3. **Reconciles an interrupted upload** from the per-entity pending marker by
   display name (adopt / wait / clear) instead of blindly creating duplicates.
4. **Skips unchanged data:** the whole-DB `manage.py fingerprint` is the fast
   precheck, then the canonical SHA-256 of the entity-scoped export (ignoring
   the `Generated:` header) is compared with the last successful upload.
   Changes outside this entity (other projects, audit rows, logins) therefore
   do not re-upload. Force a re-upload with `--force` or after
   `FARM_NOTEBOOKLM_FORCE_AFTER_DAYS` (default 7).
5. **Exports and validates** with `manage.py export_markdown --entity-id
   $ENTITY_ID -o /tmp/...` inside the container (limit/format checks against
   Google's 200 MiB / 500,000-word per-source limits).
6. **Uploads a new dated source** (`text/markdown`, multipart `UploadSource`)
   named `<prefix> — <Entity Name> (#id) — YYYY-MM-DD HH:MM` and polls until
   `ACTIVE`. `FAILED`/timeout leaves the old source current authoritative;
   a timeout keeps the pending marker for the next run's reconciliation.
7. **Records state only after `ACTIVE`** in a per-entity state file
   `~/.farm-notebooklm/state-<ENTITY_ID>.json` (mode 600), then logs the
   manual-delete instruction and warns about stale auto-export sources.

## Day-to-day commands

```bash
cd ~/farm-hisab

# Entity detail button: use the UI (staff).

# Periodic host sync for one entity:
ENTITY_ID=7 ./scripts/notebooklm_sync.sh                # run now (skips if unchanged)
ENTITY_ID=7 ./scripts/notebooklm_sync.sh --force        # upload even if unchanged
ENTITY_ID=7 ./scripts/notebooklm_sync.sh --dry-run      # export + validate, send nothing
ENTITY_ID=7 ./scripts/notebooklm_sync.sh --list-sources # show that entity's notebook sources
cat ~/.farm-notebooklm/last-run.txt                     # one-line status
tail -f ~/.farm-notebooklm/logs/notebooklm-7-*.log
```

From a dev checkout without Docker, add `--local` and
`--state-file <path>` (runs `manage.py` with the current interpreter).

## The manual-delete routine

After an upload, the UI message / cron log names the new source and reminds
you to delete any previous dated source in the NotebookLM UI. The sync also
warns on any stale auto-export sources in that notebook and
`--list-sources` marks them with `*`. Free-tier notebooks hold 50 sources, so
cleanup matters. Manual (non-auto) sources are never touched — matching is by
the `Farm database — auto-export` display-name prefix only.

## Failure modes

| Symptom | Cause | Fix |
| --- | --- | --- |
| Button click: `NotebookLM uploads are not configured on this server` | `.env` credentials missing | Add `FARM_NOTEBOOKLM_CLIENT_ID`, `_CLIENT_SECRET`, `_REFRESH_TOKEN` to the checkout `.env`, recreate the `web` service |
| `invalid_grant` | Consent app left in *Testing* (7-day token expiry), grant revoked, or password change | Publish the app (Audience → Publish app), re-mint with `scripts/notebooklm_auth.py`, update the three `FARM_NOTEBOOKLM_*` values in `.env` |
| `403 WORKSPACE_ACCOUNT_NOT_SUPPORTED` | Authorized with a Workspace account | Re-run with the personal Google Account |
| `404 ... Account not found for user` | Account never opened notebook.google.com | Sign in once in the browser |
| `ENTITY_ID is required` | Missing env in crontab | Add `ENTITY_ID=<id>` to the cron line (one line per entity) |
| `entity #N has no notebook_uid configured` | Entity row has no notebook UID | Fill **NotebookLM notebook UID** in the entity edit form |
| `entity #N does not exist` | Wrong `ENTITY_ID` | Check the id in the entity URL |
| `still PROCESSING after 900s` | Google still ingesting; pending marker retained | Next run reconciles automatically; raise `FARM_NOTEBOOKLM_POLL_TIMEOUT_SECONDS` if needed |
| `source failed processing: code=3` | Export exceeded a source limit or was rejected | Old source remains authoritative; inspect export size/words |
| Stale auto-export warning | Previous source not yet deleted | Delete the named source(s) in the NotebookLM UI |
| Uploads stop while `last-run.txt` says `ok` | Scoped data genuinely unchanged (skip) | Expected; `--force` uploads regardless; stale re-upload after 7 days |

## Security notes

- The scoped export excludes other entities' operations/ledger/inventory and
  leaves out audit rows and password hashes, but contains the entity's names,
  balances, notes and contacts. Treat each notebook as private: no sharing,
  2FA on the Google account.
- The refresh token grants only the `auth/notebook` scope. It lives in the
  host's checkout `.env` (mode 600; never committed—`.env` is git-ignored) and
  is injected into the `web` container by `docker-compose.yml`; it never enters
  the repo/image or logs.
- The web button is staff-only (`can_write`); read-only accounts get 403 on the
  POST and never see the button.

## Notes

- The Gemini Notebook API is a free Public Preview; endpoints and quotas may
  change. The client is isolated in
  `apps/app_base/notebooklm_client.py` (stdlib `urllib`, no new pip
  dependency).
- Rate limits are generous for this job (20 uploads/minute/user); each upload
  is one source per action/run.
