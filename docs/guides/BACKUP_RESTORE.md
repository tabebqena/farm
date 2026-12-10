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
soft-deleted rows, audit trail — in minutes and with no ordering rules. At the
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
  `app_audit`, `admin` and `sessions`, including auth users/groups and M2M
  through tables), plus the applied migrations and the table/column layout.
  Soft-deleted rows are included.
- **media** — every file under `MEDIA_ROOT` as `(path, size, mtime_ns)`.

Deliberately ignored, because they change on an ordinary login day:
`app_audit_*` (`SaveLog`/`ActionTrace`), `django_session`, the admin log, and
`app_base_user.last_login` / `updated_at` — Django's `update_last_login` saves
`last_login` and `BaseModel.save()` re-stamps `updated_at` on the same write.
Everything else on the user row (password, `is_active`, names, groups) still
counts.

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
before the run).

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
| `web container is not running` | stack down or renamed service | `docker compose ps`, then run again |
| `rclone copy failed` | expired OAuth token, quota, network | `rclone lsd gdrive:FarmBackups`, `rclone config reconnect gdrive:` |
| `rclone check failed` | truncated/partial upload | delete the remote folder for that run, re-run; the local copy is still good |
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
