# Backup & restore

Production runs as a Docker Compose stack (`scripts/deploy.sh`). The stack keeps
its state in one named volume, `farm_data`, mounted at `/data`:

| Path | What it is |
| --- | --- |
| `/data/db.sqlite3` | the whole application database |
| `/data/media/` | uploaded files (`EntityFile`, `OperationAttachment`, feasibility studies) |

This guide covers the scheduled backup to Google Drive, how to restore, and how
to prove the backup works.

## Whole database, not `dumpdata`

The backup is a **file-level SQLite snapshot**, not `manage.py dumpdata`.

`dumpdata` is an export tool: restoring one means the database must be migrated
to the exactly matching code version first, `loaddata` must run in foreign-key
order, and every row passes `BaseModel.save()` → `full_clean()`, so validation
added after the data was written can reject historical rows. Excluding
`auth`, `contenttypes`, `django_migrations` or the audit tables breaks logins,
permissions or the migration state.

A file snapshot restores everything at once — users, permissions, migrations,
audit trail (incl. hard-delete rows) — in minutes and with no ordering rules. At the
current size (~2 MB) a full copy is also cheaper than selecting tables.

Use `dumpdata` only when you deliberately want a portable/staged export (for
example SQLite → PostgreSQL), and dump **all** models when you do.

## What a run does

`scripts/backup.sh` (host, normally from cron):

1. Runs `python manage.py fingerprint` **inside** the `web` container and
   compares the result with the newest verified backup. If no business data and
   no media changed, the run logs `skip`, refreshes `last-run.txt` and stops
   here — no folder, no upload. See
   [Unchanged days are skipped](#unchanged-days-are-skipped).
2. Runs `scripts/snapshot.py` **inside** the `web` container, which copies the
   database with SQLite's online backup API — one consistent view while gunicorn
   keeps writing. It then runs `PRAGMA integrity_check` and
   `PRAGMA foreign_key_check` on the copy and builds `media.tar.gz`.
   Never `cp` a live SQLite file: it can capture a torn database.
3. Copies the folder out of the container to `~/farm-backups/farm-<stamp>/`,
   gzips the database, records git revision/image id in `run.env` and writes
   `SHA256SUMS`.
4. Uploads the folder with `rclone copy` and verifies it with `rclone check`,
   then records the fingerprint that produced it. `copy` is used on purpose: a
   failed upload never deletes the remote copy.
5. Applies the retention policy locally and remotely, then writes `last-run.txt`.

Before snapshotting, a run that will actually upload first preflights the
remote with `rclone lsf`: a dead OAuth token fails the run there — with the
publish/reconnect remedy in the message — instead of after the local copy,
at upload time. A `--dry-run`, `--local-only` and unchanged-skip run never
preflights.

A finished folder looks like this:

```
farm-20261207T023000/
  db.sqlite3.gz     consistent, integrity-checked database
  media.tar.gz      media root (the backup directory itself is skipped)
  manifest.json     row counts, app version, sizes
  run.env           git revision, branch, dirty-file count, image id, host
  SHA256SUMS
```

## Unchanged days are skipped

A nightly run with no business change does not create a folder and does not
upload. It writes `no business change since farm-…` to the log and
`skip <timestamp> unchanged since farm-…` to `last-run.txt`, runs retention,
pings the healthcheck and exits 0.

`manage.py fingerprint` produces two SHA-256 values:

- **database** — every row of every business table (all installed apps except
  `admin` and `sessions`, including auth users/groups, M2M through tables, the
  `app_audit_*` trail and the persistent counters), plus the applied migrations
  and the table/column layout. Fingerprint algo is **2**.
- **media** — every file under `MEDIA_ROOT` as `(path, size, mtime_ns)`.

Ignored: `django_session`, the admin log, and the `app_base_user.last_login` /
`updated_at` columns. The audit trail is hashed deliberately: `hard_delete`
SaveLog rows and persistent counters are the only surviving state of a
create→delete interval, so excluding them would let a backup be skipped over a
deletion. The accepted cost is that a login-only day (login journals a
trace/save) produces a backup.

> **Pre-removal backups (cutoff):** backups taken before the soft-delete
> removal still have `deleted_at` columns. `restore.sh --check` and a full
> restore both warn with per-table tombstone counts; purge tombstones with the
> old code before restoring such a backup under current code, or they will
> resurrect on migrate. Pre-removal backups age out of retention within weeks.
> Audit note: `DB_Event` is the replay source of truth from the cutover onward;
> it is never purged. Counters are rebuilt from live rows, so after a
> hard-deleted product the restored counter can legitimately be lower than the
> source's (business tables are compared, counters are not). See
> [`AUDIT.md`](AUDIT.md) for the snapshot/replay commands and cutover steps.

Safety rules:

- the comparison target is `~/farm-backups/.fingerprint`, written **only after**
  a verified upload; a run whose upload failed leaves the state untouched, so
  the next run cannot skip over it;
- the state's folder must still be the newest local folder;
- a full backup is forced when the newest one is `FARM_BACKUP_FORCE_AFTER_DAYS`
  days old (default **3**), even if nothing changed;
- `FARM_BACKUP_SKIP_UNCHANGED=0` disables skipping; `--force` runs a full
  backup once;
- if the fingerprint command fails (for example the app or image is broken) the
  run logs a warning and takes a normal backup — a failure never causes a skip.

## Backups follow editing sessions (`--debounced`)

The nightly run backs up at a fixed time, hours after the work was done. With
`--debounced` on a 30-minute cron line, the backup instead follows the editing
session: it runs once editing has stopped for a whole poll interval.

```cron
*/30 * * * * /home/<deploy-user>/farm-hisab/scripts/backup.sh --debounced
30 2 * * *   /home/<deploy-user>/farm-hisab/scripts/backup.sh
```

Each debounced check fingerprints the data and then decides:

1. **Matches the verified backup** (`.fingerprint`) — nothing changed since
   the last good backup; any stale pending marker is cleared and the check
   exits. (The 3-day forced backup is *not* repeated here; the nightly run
   above still owns it.)
2. **Changed** — the fingerprint is written to `~/farm-backups/.pending`
   (with `first_seen`, when the change was first seen) and the check exits.
   If the next check sees yet another fingerprint, the marker is updated but
   `first_seen` is kept.
3. **Unchanged since the previous check** — the session is over; the run
   continues into the normal snapshot → upload → verify path, and the
   pending marker is deleted once `.fingerprint` is written.

So a backup lands roughly 30–60 minutes after the last edit. Two limits keep
this from ever going wrong:

- **Max wait**: changes pending for at least `FARM_BACKUP_MAX_PENDING_HOURS`
  hours (default **1**) force a backup anyway, so a continuous editing
  session still gets backed up at least hourly — and the 02:30 run remains
  the backstop.
- **Failures keep the marker**: a failed upload (dead token, network) leaves
  `.pending` in place, so the next 30-minute check retries instead of
  forgetting the change. The preflight still catches a dead remote before
  any snapshot is taken.

Waiting checks are deliberately quiet: they write only their log file — no
`last-run.txt` update, no retention prune, no healthcheck ping. Those belong
to real runs, so `last-run.txt` keeps describing the last actual backup (or
nightly skip). Manual `./scripts/backup.sh` runs are unaffected and stay
immediate; `--force` also bypasses debouncing for a one-off full backup.

## One-time setup on the host

Requirements: `docker` (the cron user must be in the `docker` group), `rclone`,
`gzip`, `sha256sum`, `git`.

```bash
sudo apt install -y rclone            # or: curl https://rclone.org/install.sh | sudo bash
mkdir -p ~/farm-backups
```

### Google Drive remote

A personal `@gmail.com` account needs OAuth user credentials. A Google **service
account will not work** here: it has no storage quota of its own, and uploads to
a personal Drive fail with `storageQuotaExceeded`. Service accounts are only an
option for Workspace **Shared Drives**.

Headless OAuth, two equivalent routes:

```bash
# A) generate the token on your laptop (same rclone major version), paste it on the host
rclone authorize "drive"

# B) or forward the callback port and run the browser flow against the host
ssh -L 53682:localhost:53682 farm@ssh.mazr3a.garden
# then, on the host:
rclone config          # n) new remote, name: gdrive, type: drive, scope: drive
```

#### Publish the OAuth app — do not leave it in "Testing"

This step is **required**, not optional. A Google OAuth app whose consent
screen publishing status is `Testing` issues refresh tokens that **expire
after 7 days**, however often they are refreshed in between. The nightly
backup then starts failing with
`oauth2: "invalid_grant" "Token has been expired or revoked."` exactly one
week after the token was authorized — seen live on 2026-12-15/16 here: token
authorized 2026-12-07, last good upload 2026-12-14, `invalid_grant` from
2026-12-15 on. `scripts/backup.sh` now preflights the remote and fails with
these instructions instead of finding out at upload time.

1. Go to [Google Cloud Console](https://console.cloud.google.com/) →
   **APIs & Services → OAuth consent screen** (in the current console:
   **Audience**) for the project that owns the `client_id` in the remote
   config — the project number is the part before the `-` in the client ID.
2. Click **Publish app** and confirm. The app stays *unverified*; that only
   means a scary "unverified app" warning at sign-in time (click through
   it). Verification is not required for personal use under 100 users, and
   publishing is what stops the 7-day expiry.
   - If **Publish app** is greyed out, Google now additionally wants a
     homepage URL and a privacy policy URL: fill them in under
     **Branding**, add the domain under **Authorized domains**, save, then
     publish from **Audience**.
3. **Then** (re)authorize, so the fresh token is issued under Production
   status. Publishing alone does not revive a dead grant, and reconnecting
   *before* publishing just restarts the 7-day clock:

   ```bash
   rclone config reconnect gdrive:   # reuses the stored client_id/secret/scope
   rclone lsd gdrive:FarmBackups
   ```

Then check it:

```bash
rclone lsd gdrive:FarmBackups      # creates nothing; lists or errors clearly
rclone about gdrive                # quota headroom
```

Keep the Google account behind 2FA. The backups are stored **unencrypted** by
design (no crypt remote): the folder holds names, invoices and salary data, so
account security is the only thing protecting it. Do not share the folder.

### Cron

As the deploy user (not root):

```bash
crontab -e
```

```cron
PATH=/usr/local/bin:/usr/bin:/bin
MAILTO=you@example.com
30 2 * * * /home/<deploy-user>/farm-hisab/scripts/backup.sh
```

Replace `<deploy-user>` with the account that owns the checkout and is in the
`docker` group — check with `whoami` / `echo $HOME`. A wrong path here is
completely silent: cron simply runs a file that does not exist, so no backup,
no log and no mail appear. Confirm with `ls -l "$HOME/farm-hisab/scripts/backup.sh"`
before walking away.

The script is silent on success and prints the failure plus the last log lines on
error, so cron mails only when something breaks. `MAILTO` needs a working MTA on
the host; if there is none, set `FARM_HEALTHCHECK_URL` to a
[healthchecks.io](https://healthchecks.io) ping URL in the crontab instead — that
also catches the cases cron cannot report itself (host down, cron dead, disk full
before the run). With **neither** set, a failed run's only traces are
`~/farm-backups/last-run.txt` (`failed …`) and its log file, and nobody is
told — check `last-run.txt` by hand on a schedule, or set one of them.

The cron line never changes when you deploy: `deploy.sh` pulls
`scripts/backup.sh` into `~/farm-hisab` on every update, and the backup data
lives outside the repository.

## Retention

Default: **14 daily + 8 weekly + 12 monthly**, applied to the local folder and
the Drive copy. A run is kept when it is:

- younger than 14 days, or
- a Sunday younger than 8 weeks, or
- the 1st of a month younger than 12 months.

The newest 3 runs are always kept, and folders whose names are not
`farm-<YYYYMMDDTHHMMSS>` are never touched. Tune with
`FARM_BACKUP_KEEP_DAILY`, `FARM_BACKUP_KEEP_WEEKLY`, `FARM_BACKUP_KEEP_MONTHLY`.

A skipped day creates no folder, so retention keeps running on the existing
ones. The 3-day forced backup (`FARM_BACKUP_FORCE_AFTER_DAYS`) guarantees a
fresh copy inside the daily window even on an idle farm.

## Day-to-day commands

```bash
cd ~/farm-hisab

./scripts/backup.sh                  # run now (same as cron; skips if unchanged)
./scripts/backup.sh --force          # full backup even if nothing changed
./scripts/backup.sh --dry-run        # report the decision; no upload, no deletes
./scripts/backup.sh --prune-only --dry-run   # preview what retention would delete
./scripts/backup.sh --local-only     # no rclone at all (Drive auth broken, offline)

./scripts/restore.sh --check ~/farm-backups/farm-20261207T023000
./scripts/restore.sh ~/farm-backups/farm-20261207T023000
```

`--check` validates checksums, `integrity_check`, `foreign_key_check` and prints
the row counts — it changes nothing, so it is safe on the live host at any time.

## Restore

Read `--check` output first, then:

```bash
./scripts/restore.sh --check ~/farm-backups/farm-<stamp>   # 1. verify
./scripts/restore.sh ~/farm-backups/farm-<stamp>           # 2. restore (asks for y)
```

The script stops `web`, copies the current database aside to
`/data/db.sqlite3.pre-restore-<stamp>` inside the volume, restores the database,
removes stale `-wal`/`-shm` files, restores media (unless `--no-media`), fixes
ownership to `app:app`, starts the stack and waits for the healthcheck.

What happens next:

- `docker/entrypoint.sh` runs `migrate --noinput` on start, so an **older**
  backup is brought forward automatically.
- If the backup is **newer** than the checked-out code (compare `run.env`
  `git_rev` with `git -C ~/farm-hisab rev-parse --short HEAD`), deploy that code
  first: `./scripts/deploy.sh`.
- Log in and spot-check a report (income statement + one operation).

Rollback of a wrong restore: stop `web`, copy the
`/data/db.sqlite3.pre-restore-<stamp>` file back over `/data/db.sqlite3`, start
`web` again.

Restoring from Drive when the host is gone:

```bash
rclone copy gdrive:FarmBackups/farm-<stamp> ~/farm-backups/farm-<stamp>
./scripts/restore.sh ~/farm-backups/farm-<stamp>
```

## Prove it works

A backup nobody restores is a guess. Once a quarter (or before any risky
migration):

```bash
latest="$(ls -d ~/farm-backups/farm-* | tail -n1)"
./scripts/restore.sh --check "$latest"

# The schedule itself: if this prints the file, cron has not run for over a day.
find ~/farm-backups/last-run.txt -mtime +1 -print

# The Drive remote itself (a dead OAuth token fails here, in seconds,
# rather than at some future night's upload step):
rclone lsd gdrive:FarmBackups

# Skip behaviour: right after a good backup this must print "done (skipped)".
./scripts/backup.sh
```

Expected: `integrity_check: ok`, `foreign_key_check: ok`, and operation/transaction
counts in the same range as the live site. Once a year, do a full restore of the
newest Drive copy into a scratch checkout and log into it.

## Failure modes

| Symptom | Cause | Fix |
| --- | --- | --- |
| No new folder for days, no mail | cron not running / wrong `PATH` | `systemctl status cron`, run the script by hand |
| `last-run.txt` says `skip` for weeks | idle farm — no business writes, nothing to upload | expected; `./scripts/backup.sh --force` for a fresh copy now |
| `warning: fingerprint failed` in the log | app/image cannot start, missing table | the backup still runs; fix the app and the skip resumes |
| `--debounced` checks keep logging `changes detected; waiting…` and no backup appears | edits keep landing every interval (long session), or the upload keeps failing with the marker retained | expected during continuous editing — a backup is forced after `FARM_BACKUP_MAX_PENDING_HOURS` (default 1h) regardless; if log lines alternate with `ERROR: …invalid_grant` etc., fix that failure (token) and the retry succeeds |
| `web container is not running` | stack down or renamed service | `docker compose ps`, then run again |
| `rclone copy failed` | expired OAuth token, quota, network | `rclone lsd gdrive:FarmBackups`, `rclone config reconnect gdrive:` |
| Uploads worked for exactly a week, then `invalid_grant` ("Token has been expired or revoked") | OAuth app left in `Testing` publishing status: its refresh tokens expire after 7 days | publish the app to Production first (see [Publish the OAuth app](#publish-the-oauth-app--do-not-leave-it-in-testing)), **then** `rclone config reconnect gdrive:` and re-run; publishing alone does not revive the dead token, reconnecting before publishing only buys another 7 days |
| `Google Drive token expired or revoked … (oauth2 invalid_grant)` (startup, before any snapshot) | same dead-token case, caught by the pre-upload preflight in `backup.sh` | same fix as above; no local folder was created by that run |
| `rclone check failed` | truncated/partial upload | delete the remote folder for that run, re-run; the local copy is still good |
| A run's local folder exists but was never uploaded (token died mid-week) | the snapshot succeeded, only the upload failed | after the reconnect, backfill it instead of losing that day: `rclone copy ~/farm-backups/farm-<stamp> gdrive:FarmBackups/farm-<stamp> --checksum` then `rclone check --one-way ~/farm-backups/farm-<stamp> gdrive:FarmBackups/farm-<stamp>` |
| `integrity_check failed` | corrupted source database | do not upload; inspect the live DB, restore the previous backup if needed |
| `only N MB free` | disk full | prune older folders or grow the disk |

## Notes

- **Never run `docker compose down -v`.** `-v` deletes `farm_data`, which is the
  database, the media and any `pre-restore` copies.
- Backups are on the host disk and in Drive. That covers a dead host, but both
  copies can be lost to the same event (a prune bug, a compromised Google
  account, ransomware that reaches the upload). Pulling the newest monthly folder
  onto a laptop or external drive once a month closes that gap cheaply.
- If the database is ever moved to PostgreSQL (`DJANGO_DATABASE_URL`), the
  snapshot step must switch to `pg_dump -Fc`; `scripts/snapshot.py` fails loudly
  rather than producing a broken SQLite copy.
- Logs live in `~/farm-backups/logs/backup-<stamp>.log` (kept 30 days);
  `~/farm-backups/last-run.txt` is the one-line status of the last attempt.
- `~/farm-backups/.fingerprint` is the state behind the skip decision: the
  hashes of the newest verified backup. Deleting it is harmless — the next run
  simply takes a full backup and writes a new one.
