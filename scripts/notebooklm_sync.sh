#!/usr/bin/env bash
#
# Upload one entity's scoped Markdown export to the Gemini Notebook
# (NotebookLM) notebook registered on that entity's notebook_uid.
# Host-side companion to scripts/backup.sh; all Google API logic lives in
# scripts/notebooklm_sync.py.
#
# Requires ENTITY_ID (or --entity-id <id>). The target notebook comes from the
# Entity row's notebook_uid — there is no notebook environment variable.
# Designed for a nightly cron line next to the backup, one line per entity,
# e.g.:
#
#   PATH=/home/<deploy-user>/.local/bin:/usr/local/bin:/usr/bin:/bin
#   MAILTO=you@example.com
#   30 2 * * *  /home/<deploy-user>/farm-hisab/scripts/backup.sh
#   45 2 * * *  ENTITY_ID=7 /home/<deploy-user>/farm-hisab/scripts/notebooklm_sync.sh
#
# Each run is serialized per entity (flock), logs under $FARM_NOTEBOOKLM_DIR/logs
# (30 days kept), writes a one-line last-run.txt, stays silent on success in
# cron (failures print the log tail to stderr so cron mails), and supports an
# optional healthchecks.io ping via FARM_NOTEBOOKLM_HEALTHCHECK_URL (handled
# inside notebooklm_sync.py; /fail suffix on failure).
#
# The previous notebook source is NOT deleted by this script: the official
# API has no delete endpoint yet, so a successful run logs an "ACTION
# REQUIRED: delete the previous source in the NotebookLM UI" line and warns
# while stale auto-export sources accumulate. See
# docs/guides/NOTEBOOKLM_SYNC.md.
#
# Usage:
#   ENTITY_ID=7 ./scripts/notebooklm_sync.sh [--dry-run] [--force]
#                      [--list-sources] [--entity-id 7] [--local]
#
# Environment:
#   ENTITY_ID                  required farm Entity id (its notebook_uid is used)
#   FARM_APP_DIR               compose project directory (default: repo root)
#   FARM_NOTEBOOKLM_DIR        state/log directory (default
#                              $HOME/.farm-notebooklm)
#   FARM_NOTEBOOKLM_STATE_FILE state JSON override (default per-entity
#                              $FARM_NOTEBOOKLM_DIR/state-<ENTITY_ID>.json)
#   FARM_NOTEBOOKLM_CLIENT_ID / _CLIENT_SECRET / _REFRESH_TOKEN
#                              OAuth credentials; read from the checkout .env
#                              automatically (same keys as the web container)
#   FARM_NOTEBOOKLM_PROJECT_ID optional GCP quota project id
#   FARM_NOTEBOOKLM_HEALTHCHECK_URL  optional healthchecks.io ping URL
#   FARM_COMPOSE_CMD           compose command (docker compose)
#   FARM_NOTEBOOKLM_PYTHON     python interpreter for notebooklm_sync.py
#
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${FARM_APP_DIR:-$(dirname "$SCRIPT_DIR")}"
SYNC_DIR="${FARM_NOTEBOOKLM_DIR:-$HOME/.farm-notebooklm}"
export FARM_APP_DIR="$APP_DIR"
export FARM_NOTEBOOKLM_DIR="$SYNC_DIR"

# Resolve the entity id for per-entity lock/log names (Python validates it).
ENTITY_KEY="${ENTITY_ID:-}"
prev=""
for arg in "$@"; do
  if [ "$prev" = "--entity-id" ]; then
    ENTITY_KEY="$arg"
    prev=""
    continue
  fi
  case "$arg" in
    -h | --help)
      awk 'NR > 1 { if ($0 !~ /^#/) exit; sub(/^# ?/, ""); print }' "$0"
      exit 0
      ;;
    --entity-id)
      prev="--entity-id"
      ;;
    --entity-id=*)
      ENTITY_KEY="${arg#--entity-id=}"
      ;;
  esac
done
case "$ENTITY_KEY" in
  '' | *[!0-9]*) LOCK_KEY="default" ;;
  *) LOCK_KEY="$ENTITY_KEY" ;;
esac

umask 077
mkdir -p "$SYNC_DIR/logs"
STAMP="$(date +%Y%m%dT%H%M%S)"
LOG="$SYNC_DIR/logs/notebooklm-$LOCK_KEY-$STAMP.log"
: >"$LOG"

# One run at a time per entity: a slow source-processing poll must never
# overlap the next cron tick (and would race pending reconciliation).
command -v flock >/dev/null 2>&1 || {
  echo "notebooklm-sync: required command not found: flock" >&2
  exit 1
}
exec 9>"$SYNC_DIR/.sync-$LOCK_KEY.lock"
if ! flock -n 9; then
  printf '%s another run is still in progress; exiting\n' "$(date -Is)" >>"$LOG"
  exit 0
fi

set +e
"${FARM_NOTEBOOKLM_PYTHON:-python3}" "$SCRIPT_DIR/notebooklm_sync.py" "$@" >>"$LOG" 2>&1
rc=$?
set -e

# Logs older than 30 days go the way of the backup logs.
find "$SYNC_DIR/logs" -type f -name 'notebooklm-*.log' -mtime +30 -delete 2>/dev/null || true

if [ "$rc" -ne 0 ]; then
  printf 'failed %s (exit %s) entity=%s\n' "$(date -Is)" "$rc" "$LOCK_KEY" >"$SYNC_DIR/last-run.txt" || true
  printf 'notebooklm sync FAILED on %s (exit %s, entity %s)\n' "$(hostname)" "$rc" "$LOCK_KEY" >&2
  printf 'log: %s\n' "$LOG" >&2
  printf 'last 30 log lines:\n' >&2
  tail -n 30 "$LOG" >&2 || true
  exit "$rc"
fi

printf 'ok %s entity=%s\n' "$(date -Is)" "$LOCK_KEY" >"$SYNC_DIR/last-run.txt" || true
if [ -t 1 ]; then
  tail -n 30 "$LOG"
fi
exit 0
