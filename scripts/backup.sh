#!/usr/bin/env bash
#
# Back up the farm database and media, then upload the result to Google Drive.
#
# Designed for cron on the docker host:
#
#   PATH=/usr/local/bin:/usr/bin:/bin
#   MAILTO=you@example.com
#   30 2 * * * /home/<deploy-user>/farm-hisab/scripts/backup.sh
#
# Each run creates one dated folder under FARM_BACKUP_DIR, copies it to the
# rclone remote, verifies the upload and then prunes old folders on both sides
# (14 daily + 8 weekly + 12 monthly by default). The database is snapshotted
# inside the running container with SQLite's online backup API -- never by
# copying the file, which can capture a torn database while gunicorn writes.
#
# A run with no business change since the newest verified backup is skipped:
# `manage.py fingerprint` (algo 2) hashes the business tables plus the audit
# trail and persistent counters (ignoring only sessions/admin), and the media
# metadata, and the result is compared with
# $FARM_BACKUP_DIR/.fingerprint. No snapshot, no upload -- just a log line and
# a `skip` status in last-run.txt. A full backup is still forced every
# FARM_BACKUP_FORCE_AFTER_DAYS days, and any fingerprint problem falls back to
# a normal backup.
#
# With --debounced (meant for a */30 cron line, around the clock) a run only
# backs up once the data has been quiet for a whole poll interval: a changed
# fingerprint is recorded in $FARM_BACKUP_DIR/.pending and the run exits, and
# the next check backs up only if the fingerprint is then identical -- i.e.
# the editing session is over. Changes pending for at least
# FARM_BACKUP_MAX_PENDING_HOURS hours force a backup anyway, so a backup
# lands at most that long after the first un-backed-up change; the nightly
# run above remains as the safety net either way.
#
# Usage:
#   ./scripts/backup.sh [--dry-run] [--prune-only] [--local-only] [--force]
#                       [--debounced]
#
#   --dry-run     report the decision; create the local copy only when changed,
#                 never upload and never delete
#   --prune-only  only apply the retention policy (nothing is backed up)
#   --local-only  never talk to rclone (no upload, no remote prune)
#   --force       run a full backup even when the fingerprint says unchanged
#   --debounced   back up only after a quiet poll interval (see above)
#
# Environment:
#   FARM_APP_DIR           compose project directory   ($HOME/farm-hisab)
#   FARM_BACKUP_DIR        local backup root           ($HOME/farm-backups)
#   FARM_BACKUP_REMOTE     rclone destination          (gdrive:FarmBackups)
#   FARM_BACKUP_KEEP_DAILY daily folders kept          (14)
#   FARM_BACKUP_KEEP_WEEKLY weekly folders kept        (8)
#   FARM_BACKUP_KEEP_MONTHLY monthly folders kept      (12)
#   FARM_BACKUP_SKIP_UNCHANGED  skip unchanged runs    (1; 0 disables)
#   FARM_BACKUP_FORCE_AFTER_DAYS force a full run after N days (3)
#   FARM_BACKUP_MAX_PENDING_HOURS --debounced: back up anyway after N hours
#                                 of continuously pending changes (1)
#   FARM_HEALTHCHECK_URL   optional healthchecks.io ping URL
#   FARM_COMPOSE_CMD       compose command             (docker compose)
#
set -Eeuo pipefail

APP_DIR="${FARM_APP_DIR:-$HOME/farm-hisab}"
BACKUP_DIR="${FARM_BACKUP_DIR:-$HOME/farm-backups}"
REMOTE="${FARM_BACKUP_REMOTE:-gdrive:FarmBackups}"
KEEP_DAILY="${FARM_BACKUP_KEEP_DAILY:-14}"
KEEP_WEEKLY="${FARM_BACKUP_KEEP_WEEKLY:-8}"
KEEP_MONTHLY="${FARM_BACKUP_KEEP_MONTHLY:-12}"
# Never delete the newest runs, whatever the retention rules say.
KEEP_ALWAYS=3
MIN_FREE_MB="${FARM_BACKUP_MIN_FREE_MB:-200}"
SKIP_UNCHANGED="${FARM_BACKUP_SKIP_UNCHANGED:-1}"
FORCE_AFTER_DAYS="${FARM_BACKUP_FORCE_AFTER_DAYS:-3}"
# --debounced: force a backup when changes have been pending this many hours.
MAX_PENDING_HOURS="${FARM_BACKUP_MAX_PENDING_HOURS:-1}"
case "$MAX_PENDING_HOURS" in
  '' | *[!0-9]* | 0) MAX_PENDING_HOURS=1 ;;
esac
# Fingerprint of the newest verified backup; written after a successful run.
STATE_FILE="$BACKUP_DIR/.fingerprint"
# --debounced only: fingerprint of changes seen but not yet backed up, plus
# the epoch they were first seen. Written by waiting checks, cleared only
# after a verified backup covers the changes.
PENDING_FILE="$BACKUP_DIR/.pending"

read -r -a COMPOSE <<<"${FARM_COMPOSE_CMD:-docker compose}"

DRY_RUN=0
PRUNE_ONLY=0
LOCAL_ONLY=0
FORCE=0
DEBOUNCED=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --prune-only) PRUNE_ONLY=1 ;;
    --local-only) LOCAL_ONLY=1 ;;
    --force) FORCE=1 ;;
    --debounced) DEBOUNCED=1 ;;
    -h | --help)
      awk 'NR > 1 { if ($0 !~ /^#/) exit; sub(/^# ?/, ""); print }' "$0"
      exit 0
      ;;
    *)
      echo "unknown option: $arg (try --help)" >&2
      exit 2
      ;;
  esac
done

umask 077
mkdir -p "$BACKUP_DIR/logs"
STAMP="$(date +%Y%m%dT%H%M%S)"
NAME="farm-$STAMP"
LOG="$BACKUP_DIR/logs/backup-$STAMP.log"
: >"$LOG"

log() {
  local line
  line="$(date -Is) $*"
  printf '%s\n' "$line" >>"$LOG"
  # Interactive runs should say what happened; cron gets silence on success.
  if [ -t 1 ]; then printf '%s\n' "$line"; fi
  if command -v logger >/dev/null 2>&1; then
    logger -t farm-backup -- "$*" 2>/dev/null || true
  fi
}

ping_health() {
  local suffix="$1"
  [ -n "${FARM_HEALTHCHECK_URL:-}" ] || return 0
  command -v curl >/dev/null 2>&1 || return 0
  curl -fsS -m 10 --retry 2 -o /dev/null \
    "${FARM_HEALTHCHECK_URL%/}${suffix}" 2>/dev/null ||
    log "warning: healthcheck ping failed"
}

fail() {
  log "ERROR: $*"
  # Do not leave a half-finished snapshot inside the data volume.
  if [ -n "${CTR_OUT:-}" ] && [ -n "${CID:-}" ] && command -v docker >/dev/null 2>&1; then
    docker exec "$CID" rm -rf "$CTR_OUT" >>"$LOG" 2>&1 || true
  fi
  printf 'farm backup FAILED on %s: %s\n' "$(hostname)" "$*" >&2
  printf 'log: %s\n' "$LOG" >&2
  printf 'last 30 log lines:\n' >&2
  tail -n 30 "$LOG" >&2 || true
  printf 'failed %s %s\n' "$(date -Is)" "$NAME" >"$BACKUP_DIR/last-run.txt" || true
  ping_health "/fail"
  exit 1
}

on_error() {
  local rc=$?
  trap - ERR
  fail "unexpected error at ${BASH_SOURCE[0]}:${BASH_LINENO[0]} (exit $rc)"
}
trap on_error ERR

require() {
  command -v "$1" >/dev/null 2>&1 || fail "required command not found: $1"
}

# One run at a time: a slow upload must never overlap the next cron tick.
require flock
exec 9>"$BACKUP_DIR/.backup.lock"
if ! flock -n 9; then
  log "another run is still in progress; exiting"
  exit 0
fi

# --------------------------------------------------------------------------- #
# Retention
# --------------------------------------------------------------------------- #
# A folder is kept when it is younger than KEEP_DAILY days, or it is a Sunday
# younger than KEEP_WEEKLY weeks, or it is the 1st of a month younger than
# KEEP_MONTHLY months. Names that do not parse as farm backups are always kept.
keep_entry() {
  local name="$1" now="$2" stamp day epoch age dow dom
  stamp="${name#farm-}"
  if ! [[ "$stamp" =~ ^[0-9]{8}T[0-9]{6}$ ]]; then return 0; fi
  day="${stamp:0:8}"
  if ! epoch="$(date -d "${day:0:4}-${day:4:2}-${day:6:2}" +%s 2>/dev/null)"; then
    return 0
  fi
  age=$(((now - epoch) / 86400))
  dow="$(date -d "@$epoch" +%u)"
  dom="$(date -d "@$epoch" +%d)"
  if ((age < KEEP_DAILY)); then return 0; fi
  if ((10#$dow == 7 && age < KEEP_WEEKLY * 7)); then return 0; fi
  if ((10#$dom == 1 && age < KEEP_MONTHLY * 31)); then return 0; fi
  return 1
}

list_local() {
  find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name 'farm-*' -printf '%f\n' \
    2>/dev/null | sort -r || true
}

list_remote() {
  if ((LOCAL_ONLY)); then return 0; fi
  rclone lsf --dirs-only "$REMOTE/" 2>>"$LOG" | sed 's:/$::' | grep -E '^farm-' | sort -r || true
}

prune() {
  local now="$1" all name kept_newest=0
  declare -A on_remote=()
  while IFS= read -r name; do
    [ -n "$name" ] && on_remote["$name"]=1
  done < <(list_remote)

  all="$(
    {
      list_local
      if [ "${#on_remote[@]}" -gt 0 ]; then
        for name in "${!on_remote[@]}"; do printf '%s\n' "$name"; done
      fi
    } | sort -ru
  )"
  [ -n "$all" ] || return 0

  while IFS= read -r name; do
    [ -n "$name" ] || continue
    if ((kept_newest < KEEP_ALWAYS)); then
      kept_newest=$((kept_newest + 1))
      continue
    fi
    if keep_entry "$name" "$now"; then continue; fi

    if [ -d "$BACKUP_DIR/$name" ]; then
      if ((DRY_RUN)); then
        log "would prune local $name"
      else
        rm -rf -- "${BACKUP_DIR:?}/$name"
        log "pruned local $name"
      fi
    fi
    if ((!LOCAL_ONLY)) && [ -n "${on_remote[$name]:-}" ]; then
      if ((DRY_RUN)); then
        log "would prune remote $name"
      else
        if rclone purge "$REMOTE/$name" >>"$LOG" 2>&1; then
          log "pruned remote $name"
        else
          log "warning: could not prune remote $name"
        fi
      fi
    fi
  done <<<"$all"
}

# --------------------------------------------------------------------------- #
# Unchanged-run detection
# --------------------------------------------------------------------------- #
# The state file describes the newest verified backup:
#   algo=1 / database=sha256:... / media=sha256:... / name=farm-... / uploaded=0|1 / at=...
# It is written only after the upload was verified, so a skip never hides an
# un-uploaded or failed run.
state_get() {
  [ -f "$STATE_FILE" ] || return 0
  sed -n "s/^$1=//p" "$STATE_FILE" | head -n1
}

# Whole days since the backup folder was created; a malformed name is "old".
name_age_days() {
  local name="$1" stamp epoch now
  stamp="${name#farm-}"
  if ! [[ "$stamp" =~ ^[0-9]{8}T[0-9]{6}$ ]]; then
    echo 99999
    return 0
  fi
  epoch="$(date -d "${stamp:0:4}-${stamp:4:2}-${stamp:6:2}" +%s 2>/dev/null)" ||
    { echo 99999; return 0; }
  now="$(date +%s)"
  echo $(((now - epoch) / 86400))
}

write_state() {
  local algo="$1" database="$2" media="$3" name="$4" uploaded="$5"
  local tmp="$STATE_FILE.tmp"
  {
    printf 'algo=%s\n' "$algo"
    printf 'database=%s\n' "$database"
    printf 'media=%s\n' "$media"
    printf 'name=%s\n' "$name"
    printf 'uploaded=%s\n' "$uploaded"
    printf 'at=%s\n' "$(date -Is)"
  } >"$tmp" || return 1
  mv -f "$tmp" "$STATE_FILE"
}

# --------------------------------------------------------------------------- #
# Debounced runs (--debounced)
# --------------------------------------------------------------------------- #
# The pending file describes changes that have been seen but not yet backed
# up: algo= / database= / media= (the fingerprint at the last check), plus
# first_seen=<epoch> (when these changes were first seen; preserved across
# updates so MAX_PENDING_HOURS can force a backup during a long session).
# It is cleared only after a backup covering it was verified (write_state),
# so a failed upload is retried at the next check instead of being forgotten.
pending_get() {
  [ -f "$PENDING_FILE" ] || return 0
  sed -n "s/^$1=//p" "$PENDING_FILE" | head -n1
}

write_pending() {
  local algo="$1" database="$2" media="$3" first_seen="$4"
  local tmp="$PENDING_FILE.tmp"
  {
    printf 'algo=%s\n' "$algo"
    printf 'database=%s\n' "$database"
    printf 'media=%s\n' "$media"
    printf 'first_seen=%s\n' "$first_seen"
    printf 'at=%s\n' "$(date -Is)"
  } >"$tmp" || return 1
  mv -f "$tmp" "$PENDING_FILE"
}

clear_pending() {
  rm -f "$PENDING_FILE" 2>/dev/null || true
}

# --------------------------------------------------------------------------- #
# Checks
# --------------------------------------------------------------------------- #
check_space() {
  local avail_kb
  avail_kb="$(df -Pk "$BACKUP_DIR" | awk 'NR==2 {print $4}')"
  if [ -n "$avail_kb" ] && ((avail_kb < MIN_FREE_MB * 1024)); then
    fail "only $((avail_kb / 1024)) MB free in $BACKUP_DIR (need ${MIN_FREE_MB} MB)"
  fi
}

# Fail before snapshotting when the remote is unreachable or its OAuth token
# is dead, instead of after the local copy when the upload finally fails. A
# Google OAuth app left in "Testing" publishing status issues refresh tokens
# that expire after 7 days (observed live 2026-12-15/16: authorized 2026-12-07,
# last good upload 2026-12-14, `invalid_grant` from 2026-12-15 on). The remedy
# is to publish the app to Production first -- a reconnect done while still in
# Testing only buys another 7 days -- and then reconnect to get a fresh token.
check_remote() {
  local err
  if err="$(rclone lsf "$REMOTE/" 2>&1 >/dev/null)"; then
    return 0
  fi
  printf '%s\n' "$err" >>"$LOG"
  if grep -qiE 'invalid_grant|token has been expired|token.*revoked' <<<"$err"; then
    fail "Google Drive token expired or revoked for $REMOTE (oauth2 invalid_grant): in Google Cloud Console publish the OAuth app to Production (APIs & Services > OAuth consent screen > Audience > Publish app; Testing-mode refresh tokens expire after 7 days), then reconnect with: rclone config reconnect ${REMOTE%%:*}: and re-run this script"
  fi
  fail "rclone cannot access $REMOTE (see log); test it with: rclone lsd $REMOTE"
}

# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
if ((PRUNE_ONLY)); then
  if ((!LOCAL_ONLY)); then require rclone; fi
  if ((!LOCAL_ONLY && !DRY_RUN)); then check_remote; fi
  log "pruning only (dry-run=$DRY_RUN, local-only=$LOCAL_ONLY)"
  prune "$(date +%s)"
  log "done"
  exit 0
fi

require docker
require gzip
require sha256sum
if ((!LOCAL_ONLY)); then require rclone; fi

[ -f "$APP_DIR/docker-compose.yml" ] || fail "no docker-compose.yml in $APP_DIR"
check_space
cd "$APP_DIR"

log "starting backup $NAME (app=$APP_DIR, remote=$REMOTE, dry-run=$DRY_RUN, debounced=$DEBOUNCED)"

CID="$("${COMPOSE[@]}" ps -q web 2>>"$LOG" || true)"
[ -n "$CID" ] || fail "the 'web' container is not running in $APP_DIR"

# 0. Fingerprint the business data and skip when nothing changed.
# The hash is taken *before* the snapshot on purpose: if a write lands between
# the two, the stored state lags the backup, which can only cause an extra
# backup next run -- never a skipped one.
FP_ALGO=""
FP_DB=""
FP_MEDIA=""
if ((SKIP_UNCHANGED || DEBOUNCED)); then
  if ! FP="$("${COMPOSE[@]}" exec -T web python manage.py fingerprint 2>>"$LOG")"; then
    log "warning: fingerprint failed; taking a full backup"
    FP=""
  fi
  FP_ALGO="$(sed -n 's/^algo=//p' <<<"$FP" | head -n1)"
  FP_DB="$(sed -n 's/^db=//p' <<<"$FP" | head -n1)"
  FP_MEDIA="$(sed -n 's/^media=//p' <<<"$FP" | head -n1)"
  log "fingerprint algo=${FP_ALGO:-?} db=${FP_DB:0:19} media=${FP_MEDIA:0:19}"
fi

STATE_NAME="$(state_get name)"
NEWEST_LOCAL="$(list_local | head -n1)"

# 0a. Debounced runs: back up only once the data has been quiet for a whole
# poll interval. The fingerprint must differ from the verified backup to get
# here at all (matching it means there is nothing to wait for); a fingerprint
# still changing since the previous check (re)writes the pending marker and
# exits, while an identical one falls through to the snapshot path. Waiting
# exits deliberately do not prune, touch last-run.txt, or ping the
# healthcheck -- those belong to real runs, nightly included. Changes
# pending for at least MAX_PENDING_HOURS fall through regardless, so a
# continuous editing session still gets a backup at most that often; the
# marker is cleared only after the backup verifies, so failures retry at
# the next poll instead of losing the pending change.
if ((DEBOUNCED && !FORCE)); then
  if [ -z "$FP_DB" ] || [ -z "$FP_MEDIA" ]; then
    log "warning: fingerprint failed; taking a full backup"
  elif [ -f "$STATE_FILE" ] &&
    [ "$(state_get algo)" = "$FP_ALGO" ] &&
    [ "$(state_get database)" = "$FP_DB" ] &&
    [ "$(state_get media)" = "$FP_MEDIA" ] &&
    { [ "$(state_get uploaded)" = "1" ] || ((LOCAL_ONLY)); }; then
    if ((!DRY_RUN)); then clear_pending; fi
    log "fingerprint matches verified backup ${STATE_NAME:-?}; no changes to wait for"
    exit 0
  elif [ -f "$PENDING_FILE" ] &&
    [ "$(pending_get algo)" = "$FP_ALGO" ] &&
    [ "$(pending_get database)" = "$FP_DB" ] &&
    [ "$(pending_get media)" = "$FP_MEDIA" ]; then
    log "no changes since the previous check; taking the backup now"
  else
    NOW_EPOCH="$(date +%s)"
    FIRST_SEEN="$(pending_get first_seen)"
    case "$FIRST_SEEN" in
      '' | *[!0-9]*) FIRST_SEEN="$NOW_EPOCH" ;;
    esac
    if [ -f "$PENDING_FILE" ] &&
      ((NOW_EPOCH - FIRST_SEEN >= MAX_PENDING_HOURS * 3600)); then
      log "changes pending for at least ${MAX_PENDING_HOURS}h; taking the backup anyway"
    elif ((DRY_RUN)); then
      log "dry-run: changes detected; would record the pending fingerprint and wait for a quiet interval"
      exit 0
    else
      write_pending "$FP_ALGO" "$FP_DB" "$FP_MEDIA" "$FIRST_SEEN" ||
        fail "could not write $PENDING_FILE"
      log "changes detected; waiting for a quiet interval before backing up"
      exit 0
    fi
  fi
fi

if ((!FORCE)) &&
  [ -n "$FP_DB" ] &&
  [ -n "$FP_MEDIA" ] &&
  [ -f "$STATE_FILE" ] &&
  [ "$(state_get algo)" = "$FP_ALGO" ] &&
  [ "$(state_get database)" = "$FP_DB" ] &&
  [ "$(state_get media)" = "$FP_MEDIA" ] &&
  [ -n "$STATE_NAME" ] &&
  [ "$STATE_NAME" = "$NEWEST_LOCAL" ] &&
  [ -d "$BACKUP_DIR/$STATE_NAME" ] &&
  { [ "$(state_get uploaded)" = "1" ] || ((LOCAL_ONLY)); } &&
  [ "$(name_age_days "$STATE_NAME")" -lt "$FORCE_AFTER_DAYS" ]; then
  log "no business change since $STATE_NAME; skipping snapshot and upload"
  prune "$(date +%s)"
  find "$BACKUP_DIR/logs" -type f -name 'backup-*.log' -mtime +30 -delete 2>/dev/null || true
  printf 'skip %s unchanged since %s\n' "$(date -Is)" "$STATE_NAME" >"$BACKUP_DIR/last-run.txt"
  log "done (skipped)"
  ping_health ""
  exit 0
fi

# 0b. Make sure the upload target works before taking a snapshot we cannot
# send anywhere. Skipped runs (above) never reach this: nothing to upload.
if ((!LOCAL_ONLY && !DRY_RUN)); then check_remote; fi

# 1. Snapshot inside the container: consistent SQLite copy + media archive.
CTR_OUT="/data/backups/$NAME"
log "snapshot -> $CTR_OUT"
if ! "${COMPOSE[@]}" exec -T web python - --out "$CTR_OUT" \
  <"$APP_DIR/scripts/snapshot.py" >>"$LOG" 2>&1; then
  fail "snapshot failed inside the container (see log)"
fi

# 2. Copy out of the container and clean up after ourselves.
DEST="$BACKUP_DIR/$NAME"
docker cp "$CID:$CTR_OUT" "$DEST" >>"$LOG" 2>&1 ||
  fail "docker cp from the container failed"
# docker cp keeps the container's modes (755); the database is private data.
chmod -R go-rwx "$DEST" || fail "could not tighten permissions on $DEST"
"${COMPOSE[@]}" exec -T web rm -rf "$CTR_OUT" >>"$LOG" 2>&1 ||
  log "warning: could not remove $CTR_OUT from the container"

gzip -9 "$DEST/db.sqlite3" || fail "gzip failed"
[ -f "$DEST/db.sqlite3.gz" ] || fail "no database copy in $DEST"

# 3. Host-side provenance next to the container manifest.
{
  printf 'git_rev=%s\n' "$(git -C "$APP_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
  printf 'git_branch=%s\n' "$(git -C "$APP_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
  printf 'git_dirty_files=%s\n' "$(git -C "$APP_DIR" status --porcelain 2>/dev/null | wc -l)"
  printf 'image_id=%s\n' "$(docker inspect -f '{{.Image}}' "$CID" 2>/dev/null | cut -c1-19 || echo unknown)"
  printf 'backup_host=%s\n' "$(hostname)"
  printf 'created_local=%s\n' "$(date -Is)"
} >"$DEST/run.env"

( cd "$DEST" && sha256sum -- * >SHA256SUMS ) || fail "could not checksum the backup"
SIZE="$(du -sh "$DEST" | awk '{print $1}')"
log "local backup ready: $DEST ($SIZE)"

# 4. Upload and verify.
if ((LOCAL_ONLY)); then
  log "local-only: skipping upload"
elif ((DRY_RUN)); then
  log "dry-run: skipping upload"
else
  log "uploading to $REMOTE/$NAME"
  rclone copy "$DEST" "$REMOTE/$NAME" \
    --checksum --transfers 1 --retries 3 --low-level-retries 5 \
    --stats-one-line --log-level INFO --log-file "$LOG" ||
    fail "rclone copy failed (the local backup at $DEST is intact; upload it later with: rclone copy \"$DEST\" \"$REMOTE/$NAME\")"
  rclone check --one-way "$DEST" "$REMOTE/$NAME" --log-file "$LOG" --log-level ERROR ||
    fail "rclone check failed: the uploaded copy does not match (local copy at $DEST is still good)"
  log "upload verified"
fi

# 5. Remember the fingerprint of this backup so an unchanged run can skip.
if ((!DRY_RUN)); then
  if [ -n "$FP_DB" ] && [ -n "$FP_MEDIA" ]; then
    if ((LOCAL_ONLY)); then STATE_UPLOADED=0; else STATE_UPLOADED=1; fi
    if write_state "$FP_ALGO" "$FP_DB" "$FP_MEDIA" "$NAME" "$STATE_UPLOADED"; then
      # The verified state covers this fingerprint now; a pending marker a
      # --debounced check recorded for it is obsolete.
      clear_pending
    else
      log "warning: could not write $STATE_FILE"
    fi
  elif ((SKIP_UNCHANGED || DEBOUNCED)); then
    log "warning: no fingerprint for this run; the next run will not skip"
  fi
fi

# 6. Retention, then a one-line status for the next operator.
prune "$(date +%s)"

find "$BACKUP_DIR/logs" -type f -name 'backup-*.log' -mtime +30 -delete 2>/dev/null || true
printf 'ok %s %s %s\n' "$(date -Is)" "$NAME" "$SIZE" >"$BACKUP_DIR/last-run.txt"
log "done"
ping_health ""
exit 0
