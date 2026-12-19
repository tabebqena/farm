# NotebookLM sync

A nightly, host-side job that uploads the farm Markdown database export
(the same document as the admin "Database export" download,
`manage.py export_markdown`) to a
[Gemini Notebook](https://notebook.google.com) notebook through the
official Gemini Notebook API, so the notebook always holds a current copy
of the books for questions and summaries.

> **The one limitation:** the official API is in Public Preview and has
> **no source-delete endpoint yet** — Google lists "Supporting deleting
> notebooks and sources" on its roadmap. So the sync uploads the new
> snapshot, waits until Google reports it `ACTIVE`, and then logs an
> `ACTION REQUIRED` line naming the previous source to delete in the
> NotebookLM web UI. Until you delete it, the notebook holds two snapshots
> and answers can mix stale and current figures, so do it promptly (it
> takes seconds). When Google ships deletion, `delete_source()` in
> `scripts/notebooklm_sync.py` is the single place to wire it in.

## What a run does

`scripts/notebooklm_sync.sh` (cron on the Docker host, after
`backup.sh`) wraps `scripts/notebooklm_sync.py` with flock, logging to
`~/.farm-notebooklm/logs/` and a one-line `last-run.txt` — the same
conventions as `scripts/backup.sh`. Each run:

1. **Preflights Google.** Refreshes the OAuth access token from the host
   token file and calls `GetNotebook` + `ListSources`. A dead token fails
   here, before any export, with the remedy in the log — the notebook
   keeps yesterday's source untouched.
2. **Reconciles an interrupted upload.** If the previous run died after
   uploading but before finishing (state file holds a *pending* marker
   with the intended display name), the run finds that source by name:
   `ACTIVE` → adopted as current; still `PROCESSING` → waits for it
   instead of duplicating; `FAILED`/missing → marker cleared, fresh
   upload. The API has no idempotency keys, so this avoids blind retries
   creating duplicates.
3. **Skips unchanged data.** Runs `manage.py fingerprint` inside the
   `web` container (the same logical hash `backup.sh` uses) and compares
   it with the fingerprint of the last successful upload. Unchanged →
   log `skip`, no export, no upload. (Hashing the `.md` file would never
   match: the export header embeds a `Generated:` timestamp.) A full
   upload is still forced when the last success is
   `FARM_NOTEBOOKLM_FORCE_AFTER_DAYS` old (default 7), when `--force` is
   given, or when the fingerprint itself fails — a failure never causes a
   skip. The skip path still warns if stale auto-export sources linger.
4. **Exports and validates.** `manage.py export_markdown` runs inside
   the container; the document is copied out and checked (non-empty,
   valid UTF-8, under Google's 200 MiB / 500,000-word per-source limits,
   expected sections present). The current export is ~200 KB / ~35k
   words, so there is large headroom.
5. **Uploads the new source first**, as file upload
   (`Content-Type: text/markdown`, multipart `UploadSource`) with a dated
   display name such as `Farm database — auto-export 2026-12-18 02:45`.
   File upload rather than inline text: the inline limit is 1 MB, which
   the export will eventually cross.
6. **Polls until `ACTIVE`** (backoff, default budget 900 s). On
   `FAILED` the run exits non-zero, the old source remains current, and
   nothing in the state file moves. On timeout the pending marker stays
   for the next run's reconciliation (step 2).
7. **Records state only after `ACTIVE`** — current source, the replaced
   previous source, fingerprint, sizes — atomically in
   `~/.farm-notebooklm/state.json` (mode 600), then logs the manual-delete
   instruction and warns about any stale auto-export sources still in
   the notebook.

While a source is `PROCESSING` (typically minutes), answers in the
notebook are based on the previous snapshot — expected, and the log line
tells you when the new one landed.

## One-time setup

### Reuse the farm-backup Google project

The backup's Google project and consent screen can — and should — be
reused. What matters for token longevity is the consent screen being
**Published ("In production")**, not verified: a *Testing* app's refresh
tokens expire after 7 days (the incident documented in
[BACKUP_RESTORE.md](BACKUP_RESTORE.md)), while a published-but-unverified
app issues long-lived tokens, shows an "unverified app" warning you click
through once, and is capped at 100 authorized users — irrelevant for
single-operator use, and exactly how the Drive backup already runs.

In that same project:

1. **Enable the API:** Google Cloud Console → APIs & Services → Library →
   enable **Gemini Notebook API** (`notebook.googleapis.com`).
2. **Add the scope:** Google Auth Platform → Audience / Data Access → add
   `https://www.googleapis.com/auth/notebook` *alongside* the existing
   Drive scope (do not remove or alter the Drive scope — `rclone` keeps
   using it untouched). If the scope does not appear in the picker, enable
   the API first (step 1), then use "Manually add scopes".
   The console may prompt you to submit the app for verification
   (justification video etc.) — for personal use, skip it and stay
   published + unverified, as today. Confirm the publishing status still
   reads **In production** after saving.
3. **Create a new Desktop OAuth client** in the same project (Clients →
   Create client → Desktop app), separate from rclone's client. Reusing
   rclone's client would also work, but a separate client means each
   automation has its own token file and refresh-token pool: revoking or
   rotating one cannot break the other.
4. **Do not use the `gcloud` built-in client** (Application Default
   Credentials) for the permanent setup: that shared client is not
   authorized for the sensitive `auth/notebook` scope and gets blocked.
   Fresh ADC is fine for a one-off API poke, not for cron.

### The notebook and the account

- Use a **personal Google Account**. During Public Preview the API
  rejects Workspace accounts (`403 WORKSPACE_ACCOUNT_NOT_SUPPORTED`).
- Sign in at [notebook.google.com](https://notebook.google.com) once —
  accounts that never have get `404 Account not found for user`.
- Create the notebook in the UI (e.g. "Farm Database") and copy the
  `<uuid>` from its URL: the resource name is `notebooks/<uuid>`. Keep
  the notebook **private** — do not share it; it contains the full books.

### Mint the token

`scripts/notebooklm_auth.py` runs the OAuth loopback flow (PKCE,
stdlib-only) for the new desktop client and writes the token file:

```bash
# On the machine whose browser approves the consent (usually your laptop):
./scripts/notebooklm_auth.py --client-secret ~/Downloads/client_secret.json

# Copy the token to the Docker host:
scp ~/.config/farm/notebooklm-token.json <host>:~/.config/farm/
ssh <host> 'chmod 600 ~/.config/farm/notebooklm-token.json'
```

It requests only the `auth/notebook` scope and stores
`{client_id, client_secret, refresh_token, project_id}` with mode 600.
The token file never enters the repo, the Docker image, or the app
environment — it lives on the host next to (but separate from) the
rclone config. Nightly use keeps the refresh token exercised (tokens die
after ~6 months unused, on password change, or on revocation).

### Cron

On the host, as the deploy user:

```cron
PATH=/usr/local/bin:/usr/bin:/bin
MAILTO=you@example.com
FARM_NOTEBOOKLM_NOTEBOOK=notebooks/<uuid>
30 2 * * *  /home/<deploy-user>/farm-hisab/scripts/backup.sh
45 2 * * *  /home/<deploy-user>/farm-hisab/scripts/notebooklm_sync.sh
```

`FARM_NOTEBOOKLM_HEALTHCHECK_URL` (optional) makes the sync ping
healthchecks.io on success and `/fail` on failure, separately from the
backup's ping. A separate cron line (rather than hooking into
`backup.sh`) keeps the two jobs' failures independent: a NotebookLM
outage never fails the backup and vice versa.

## Day-to-day commands

```bash
cd ~/farm-hisab
./scripts/notebooklm_sync.sh                    # run now (skips if unchanged)
./scripts/notebooklm_sync.sh --force            # upload even if unchanged
./scripts/notebooklm_sync.sh --dry-run          # fingerprint + export + validate, send nothing
./scripts/notebooklm_sync.sh --list-sources     # show notebook sources; * = auto-export
cat ~/.farm-notebooklm/last-run.txt             # one-line status of the last run
tail -f ~/.farm-notebooklm/logs/notebooklm-$(date +%Y%m%dT)*.log
```

From a dev checkout without Docker, add `--local` (runs `manage.py` with
the current interpreter instead of `docker compose exec`).

## The manual-delete routine

After a successful upload the log ends with:

```
ACTION REQUIRED: delete the previous source in the NotebookLM UI: notebooks/<id>/sources/<id>
```

Open the notebook, delete that (previous, dated) source, done. The sync
also lists stale auto-export sources on every run (`WARNING: ... stale
auto-export source(s)`) and `--list-sources` shows them marked `*`.
Free-tier notebooks hold 50 sources, so a nightly upload with no cleanup
fills the notebook in ~50 days — the warnings exist so that never
surprises you. Manual (non-auto) sources are never touched: matching is
by the `Farm database — auto-export` display-name prefix only.

## Failure modes

| Symptom | Cause | Fix |
| --- | --- | --- |
| `invalid_grant` at preflight | Consent app left in *Testing* status (7-day token expiry), grant revoked, or password change | Publish the app (Audience → Publish app), then re-mint with `scripts/notebooklm_auth.py` and copy the new token to the host |
| `403 WORKSPACE_ACCOUNT_NOT_SUPPORTED` | Authorized with a Workspace account | Re-run `notebooklm_auth.py` signed in with the personal account |
| `404 ... Account not found for user` | Account never opened notebook.google.com | Sign in once in the browser, then re-run |
| `notebooklm-sync: no notebook configured` | `FARM_NOTEBOOKLM_NOTEBOOK` unset in the cron environment | Set it in the crontab (see above) — cron does not inherit your shell env |
| Log ends with `still PROCESSING after 900s` | Google still ingesting; pending marker retained | Nothing to fix: the next run reconciles by display name instead of re-uploading. Raise `FARM_NOTEBOOKLM_POLL_TIMEOUT_SECONDS` if processing routinely outlasts the budget |
| `source ... failed processing: code=3` | Export exceeded a source limit or was rejected | The old source remains current and authoritative. Check the export size/words in the log; shrink with `export_markdown --max-rows/--max-text` only as a last resort |
| `WARNING: ... stale auto-export source(s)` | Previous source not yet deleted in the UI | Delete the named source(s) in the NotebookLM UI; `--list-sources` shows the full picture |
| Uploads stop but `last-run.txt` says `ok` | Business data genuinely unchanged (skip path) | Expected. `--force` uploads regardless; a forced upload also happens after `FARM_NOTEBOOKLM_FORCE_AFTER_DAYS` (default 7) |

## Security notes

- The export excludes password hashes, sessions, audit rows, and
  deleted rows by definition (hard delete; the `export_markdown` defaults), but it
  does contain entity names, balances/payables, and free-text notes —
  treat the notebook like the Drive backup folder: private notebook,
  2FA on the Google account, no sharing links.
- The token file is a refresh token for the `auth/notebook` scope only,
  stored mode 600 on the host, outside the repo and the image. Rotating
  it is: revoke at myaccount.google.com/permissions → re-run
  `notebooklm_auth.py` → copy → one `--force` run to verify.
- A leaked NotebookLM token lets someone read/write that one notebook's
  sources; it grants nothing over Drive or the farm host.

## Notes

- The Gemini Notebook API is a free Public Preview; endpoints and quotas
  may change. The client is isolated in `scripts/notebooklm_sync.py`
  (stdlib `urllib` only, no new dependencies) to absorb that.
- Rate limits are generous for this job (20 uploads/minute/user); the
  sync uploads at most one source per run.
- When Google ships source deletion, implement it in `delete_source()`
  and call it after the replacement reaches `ACTIVE`; everything else
  (ordering, state, warnings) already assumes that sequence.
