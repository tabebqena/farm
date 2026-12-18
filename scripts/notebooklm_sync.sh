#!/usr/bin/env bash
#
# Upload the farm Markdown export to the Gemini Notebook (NotebookLM) notebook
# via the official API. Host-side companion to scripts/backup.sh; the heavy
# lifting (and all Google API logic) lives in scripts/notebooklm_sync.py.
#
# Designed for a nightly cron line next to the backup, e.g.:
#
#   PATH=/home/<deploy-user>/.local/bin:/usr/local/bin:/usr/bin:/bin
#   MAILTO=you@example.com
#   FARM_NOTEBOOKLM_NOTEBOOK=notebooks/<uuid>
#   30 2 * * * /home/<deploy-user>/farm-hisab/scripts/backup.sh
#   45 2 * * * /home/<deploy-user>/farm-hisab/scripts/notebooklm_sync.sh
#
# Like backup.sh, one run at a time (flock), logs under
# $FARM_NOTEBOOKLM_DIR/logs (30 days kept), a one-line last-run.txt, silence
# on success in cron (failures print the log tail to stderr so cron mails),
# and an optional healthchecks.io ping via FARM_NOTEBOOKLM_HEALTHCHECK_URL
# (handled inside notebooklm_sync.py; /fail suffix on failure).
#
# The previous notebook source is NOT deleted by this script: the official
# API has no delete endpoint yet, so a successful run logs an "ACTION
# REQUIRED: delete the previous source in the NotebookLM UI" line and warns
# while stale auto-export sources accumulate. See
# docs/guides/NOTEBOOKLM_SYNC.md.
#
# Usage:
#   ./scripts/notebooklm_sync.sh [--dry-run] [--force] [--list-sources]
#                                [--notebook notebooks/<uuid>] [--local]
#
# Environment:
#   FARM_APP_DIR              compose project directory (default: the repo
#                             root containing this script)
#   FARM_NOTEBOOKLM_DIR       state/log directory (default
#                             $HOME/.farm-notebooklm)
#   FARM_NOTEBOOKLM_STATE_FILE  state JSON (default $FARM_NOTEBOOKLM_DIR/state.json)
#   FARM_NOTEBOOKLM_NOTEBOOK  required notebook resource name
#   FARM_NOTEBOOKLM_TOKEN_FILE  OAuth token JSON (default
#                             $HOME/.config/farm/notebooklm-token.json)
#   FARM_NOTEBOOKLM_HEALTHCHECK_URL  optional healthchecks.io ping URL
#   FARM_COMPOSE_CMD          compose command (docker compose)
#
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${FARM_APP_DIR:-$(dirname "$SCRIPT_DIR")}"
SYNC_DIR="${FARM_NOTEBOOKLM_DIR:-$HOME/.farm-notebooklm}"
STATE_FILE="${FARM_NOTEBOOKLM_STATE_FILE:-$SYNC_DIR/state.json}"
export FARM_APP_DIR="$APP_DIR"
export FARM_NOTEBOOKLM_STATE_FILE="$STATE_FILE"

for arg in "$@"; do
  case "$arg" in
    -h | --help)
      awk 'NR > 1 { if ($0 !~ /^#/) exit; sub(/^# ?/, ""); print }' "$0"
      exit 0
      ;;
  esac
done

umask 077
mkdir -p "$SYNC_DIR/logs"
STAMP="$(date +%Y%m%dT%H%M%S)"
LOG="$SYNC_DIR/logs/notebooklm-$STAMP.log"
: >"$LOG"

# One run at a time: a slow source-processing poll must never overlap the
# next cron tick (and would race the pending-marker reconciliation).
command -v flock >/dev/null 2>&1 || {
  echo "notebooklm-sync: required command not found: flock" >&2
  exit 1
}
exec 9>"$SYNC_DIR/.sync.lock"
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
  printf 'failed %s (exit %s)\n' "$(date -Is)" "$rc" >"$SYNC_DIR/last-run.txt" || true
  printf 'notebooklm sync FAILED on %s (exit %s)\n' "$(hostname)" "$rc" >&2
  printf 'log: %s\n' "$LOG" >&2
  printf 'last 30 log lines:\n' >&2
  tail -n 30 "$LOG" >&2 || true
  exit "$rc"
fi

printf 'ok %s\n' "$(date -Is)" >"$SYNC_DIR/last-run.txt" || true
if [ -t 1 ]; then
  tail -n 30 "$LOG"
fi
exit 0
