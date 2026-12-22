# DB-level audit (`DB_Event`), revisions and request traces

The audit trail is append-only and stored at the **database level**.

- `DB_Event` — one row per business-model create / update / delete. It stores
  the full post-save state (`new_state`), the pre-delete state for deletes
  (`old_state`), a `state_hash`, the actor, the request id and the audit
  revision. Baseline snapshot rows carry `is_baseline = true`.
- `AuditRevision` — deployment metadata: `git_commit`, `version`,
  `applied_migrations`, per-table `sequence_high_water`, and the baseline flag.
- Request trace file log — size-capped, rotating JSONL
  (`FARM_REQUEST_TRACE_PATH`, `FARM_REQUEST_TRACE_MAX_BYTES`,
  `FARM_REQUEST_TRACE_BACKUPS`); it records **successful non-auth requests**
  and shares its `request_id` with the `DB_Event` rows written during the
  request. Login/logout/password paths are excluded.

The legacy `ActionTrace` / `SaveLog` tables are **frozen** and kept read-only
for manual inspection of pre-cutover history; nothing writes to them any more.

## Commands

```bash
# Record the current deployment (commit/version/migrations) — audit only.
python manage.py record_audit_revision --commit "$APP_GIT_COMMIT"

# Snapshot every current row into DB_Event as baseline create events.
python manage.py snapshot_audit_baseline --dry-run
python manage.py snapshot_audit_baseline          # requires empty DB_Event
python manage.py snapshot_audit_baseline --force  # replace the snapshot

# Replay DB_Event into an empty database (PK-preserving, validation bypass).
python manage.py replay_db_events --dry-run
python manage.py replay_db_events --apply
```

`docker/entrypoint.sh` runs `record_audit_revision` automatically after
`migrate` on every deployment.

`APP_GIT_COMMIT` is a deployment environment variable carrying the git commit
SHA of the running code. It is baked into the image at build time via the
Docker `ARG APP_GIT_COMMIT` / `ENV APP_GIT_COMMIT` pair and can be overridden
at deploy time. Set it when building:

```bash
export APP_GIT_COMMIT=$(git rev-parse HEAD)
docker compose build
docker compose up -d
```

If it is unset, `record_audit_revision` falls back to `git rev-parse HEAD`
(only available when a `.git` directory exists in the container) and
otherwise records an empty commit. Production images do not contain `.git`,
so set `APP_GIT_COMMIT` at build/deploy time for accurate audit metadata.

## Cutover procedure

1. Deploy the new code and migrate.
2. `python manage.py record_audit_revision --commit "$APP_GIT_COMMIT"`.
3. Review `python manage.py snapshot_audit_baseline --dry-run`.
4. `python manage.py snapshot_audit_baseline`.
5. Verify the reported event count against the tracked rows.

## Restore model

- The database before the cutover is treated as the **baseline**; previous
  history is not backfilled into `DB_Event` (the old tables keep it for
  inspection).
- `DB_Event` is the replay source of truth **from the cutover onward**:
  restore replays baseline create events, then later create/update/delete
  events, preserving primary keys, verifying delete targets by `state_hash`,
  and resetting sequences to the recorded high-water marks.

## Limits (by design)

- `DB_Event` never purged: it is the replay source of truth. Trim old
  deployments through database partitioning/archival backups rather than a
  purge command.
- Media files are outside the journal — restore them from media backups.
- Secret-shaped fields (`password`, `token`, ...) are stored masked, so
  replayed users/credentials need a password reset.
- Raw SQL writes bypass the ORM audit hook and are not journaled.
