#!/usr/bin/env bash
#
# Restore a farm backup (database, and media when present) into the running
# docker compose stack.
#
# Usage:
#   ./scripts/restore.sh <backup-dir | db.sqlite3[.gz]> [--check] [--yes] [--no-media]
#
#   --check     verify the backup only: checksums, integrity_check,
#               foreign_key_check and row counts. Touches nothing.
#   --yes       skip the confirmation prompt.
#   --no-media  restore the database only; leave the media volume alone.
#
# Environment:
#   FARM_APP_DIR        compose project directory  ($HOME/farm-hisab)
#   FARM_RESTORE_IMAGE  image used for the copy step (app image from the stack)
#   FARM_COMPOSE_CMD    compose command            (docker compose)
#
# The current database is copied to /data/db.sqlite3.pre-restore-<stamp>
# inside the volume before it is replaced, so a wrong restore is reversible.
# Starting the container re-runs `migrate` from docker/entrypoint.sh, which
# brings an older backup forward -- but if the backup is *newer* than the
# checked-out code, deploy that code first.
#
set -Eeuo pipefail

APP_DIR="${FARM_APP_DIR:-$HOME/farm-hisab}"
read -r -a COMPOSE <<<"${FARM_COMPOSE_CMD:-docker compose}"

CHECK_ONLY=0
ASSUME_YES=0
NO_MEDIA=0
SOURCE=""
for arg in "$@"; do
  case "$arg" in
    --check) CHECK_ONLY=1 ;;
    --yes) ASSUME_YES=1 ;;
    --no-media) NO_MEDIA=1 ;;
    -h | --help)
      awk 'NR > 1 { if ($0 !~ /^#/) exit; sub(/^# ?/, ""); print }' "$0"
      exit 0
      ;;
    -*)
      echo "unknown option: $arg (try --help)" >&2
      exit 2
      ;;
    *)
      if [ -n "$SOURCE" ]; then
        echo "only one backup may be given" >&2
        exit 2
      fi
      SOURCE="$arg"
      ;;
  esac
done

[ -n "$SOURCE" ] || {
  echo "usage: $0 <backup-dir | db.sqlite3[.gz]> [--check] [--yes] [--no-media]" >&2
  exit 2
}
[ -e "$SOURCE" ] || {
  echo "no such backup: $SOURCE" >&2
  exit 2
}

WORK="$(mktemp -d)"
cleanup() { rm -rf -- "$WORK"; }
trap cleanup EXIT

fail() {
  echo "restore: $*" >&2
  exit 1
}

# --------------------------------------------------------------------------- #
# Stage the artifacts in $WORK (db.sqlite3, optional media.tar.gz)
# --------------------------------------------------------------------------- #
SRC_DIR=""
if [ -d "$SOURCE" ]; then
  SRC_DIR="$SOURCE"
  if [ -f "$SRC_DIR/db.sqlite3.gz" ]; then
    gzip -dc "$SRC_DIR/db.sqlite3.gz" >"$WORK/db.sqlite3" || fail "cannot read db.sqlite3.gz"
  elif [ -f "$SRC_DIR/db.sqlite3" ]; then
    cp "$SRC_DIR/db.sqlite3" "$WORK/db.sqlite3"
  else
    fail "no db.sqlite3 or db.sqlite3.gz in $SRC_DIR"
  fi
  [ -f "$SRC_DIR/media.tar.gz" ] && cp "$SRC_DIR/media.tar.gz" "$WORK/media.tar.gz" || true
else
  case "$SOURCE" in
    *.gz) gzip -dc "$SOURCE" >"$WORK/db.sqlite3" || fail "cannot read $SOURCE" ;;
    *) cp "$SOURCE" "$WORK/db.sqlite3" ;;
  esac
  # A bare database file next to a media tarball still restores media.
  if [ -f "$(dirname "$SOURCE")/media.tar.gz" ]; then
    cp "$(dirname "$SOURCE")/media.tar.gz" "$WORK/media.tar.gz"
  fi
fi

[ -s "$WORK/db.sqlite3" ] || fail "the database copy is empty"
chmod u+rw "$WORK/db.sqlite3"

# --------------------------------------------------------------------------- #
# Verify
# --------------------------------------------------------------------------- #
tombstone_warn() {
  # Pre-removal backups still carry deleted_at columns. Restoring one under
  # the current (hard-delete) code resurrects tombstones when the entrypoint
  # migrates, so warn loudly (per-table counts) — purge with the old code
  # first. Warning only: never blocks a restore.
  python3 - "$1" <<'PY' || true
import sqlite3, sys
try:
    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    found = []
    for table in tables:
        cols = [r[1] for r in con.execute(f"PRAGMA table_info('{table}')")]
        if "deleted_at" in cols:
            n = con.execute(
                f'SELECT COUNT(*) FROM "{table}" WHERE deleted_at IS NOT NULL'
            ).fetchone()[0]
            if n:
                found.append((table, n))
except sqlite3.Error:
    found = []
if found:
    print("!! WARNING: this backup predates the soft-delete removal and still "
          "has deleted_at tombstones:", file=sys.stderr)
    for table, n in found:
        print(f"!!   {table}: {n} soft-deleted row(s)", file=sys.stderr)
    print("!! Purge them with the old code (manage.py clean) before restoring "
          "under the current code, or they will resurrect on migrate.",
          file=sys.stderr)
PY
}

verify_db() {
  tombstone_warn "$1"
  python3 - "$1" <<'PY'
import sqlite3, sys
try:
    con = sqlite3.connect(sys.argv[1])
    integrity = [row[0] for row in con.execute("PRAGMA integrity_check")]
    broken = con.execute("PRAGMA foreign_key_check").fetchmany(1)
except sqlite3.Error as exc:
    print(f"not a readable SQLite database: {exc}", file=sys.stderr)
    sys.exit(1)
if integrity != ["ok"] or broken:
    print(f"integrity_check={integrity} foreign_key_check={broken}", file=sys.stderr)
    sys.exit(1)
PY
}

if [ -n "$SRC_DIR" ] && [ -f "$SRC_DIR/SHA256SUMS" ]; then
  echo ">> verifying checksums in $SRC_DIR"
  ( cd "$SRC_DIR" && sha256sum -c SHA256SUMS --quiet ) || fail "checksum mismatch"
fi

if [ "$CHECK_ONLY" = 1 ]; then
  command -v python3 >/dev/null 2>&1 || fail "python3 is required for --check"
  tombstone_warn "$WORK/db.sqlite3"
  echo ">> verifying $WORK/db.sqlite3"
  if ! python3 - "$WORK/db.sqlite3" <<'PY'
import sqlite3, sys
path = sys.argv[1]
try:
    con = sqlite3.connect(path)
    integrity = [row[0] for row in con.execute("PRAGMA integrity_check")]
except sqlite3.Error as exc:
    print(f"   cannot open database: {exc}")
    sys.exit(1)
print(f"   integrity_check: {integrity[0]}" + ("" if integrity == ["ok"] else f" {integrity[:5]}"))
broken = con.execute("PRAGMA foreign_key_check").fetchmany(5)
print(f"   foreign_key_check: {'ok' if not broken else broken}")
for table in (
    "app_base_user",
    "app_entity_entity",
    "app_operation_operation",
    "app_transaction_transaction",
    "app_inventory_product",
    "django_migrations",
):
    try:
        count = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.Error:
        count = "missing"
    print(f"   {table}: {count}")
if integrity != ["ok"] or broken:
    sys.exit(1)
PY
  then
    fail "the backup did not pass verification"
  fi

  MANIFEST="$SRC_DIR/manifest.json"
  if [ -n "$SRC_DIR" ] && [ -f "$MANIFEST" ]; then
    echo ">> manifest"
    python3 - "$MANIFEST" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
db = data.get("database", {})
print(f"   created_at: {data.get('created_at')}")
print(f"   version:    {data.get('version')}")
print(f"   database:   {db.get('bytes')} bytes, {db.get('tables')} tables")
print(f"   counts:     {db.get('counts')}")
print(f"   media:      {data.get('media')}")
PY
  fi
  echo ">> check passed (nothing was changed)"
  exit 0
fi

# --------------------------------------------------------------------------- #
# Restore
# --------------------------------------------------------------------------- #
command -v docker >/dev/null 2>&1 || fail "docker is required"
[ -f "$APP_DIR/docker-compose.yml" ] || fail "no docker-compose.yml in $APP_DIR"
cd "$APP_DIR"

if command -v python3 >/dev/null 2>&1; then
  verify_db "$WORK/db.sqlite3" || fail "database failed integrity_check; refusing to restore"
else
  echo "!! python3 not found: skipping the SQLite integrity check"
fi

CID="$("${COMPOSE[@]}" ps -a -q web 2>/dev/null | head -n1)"
[ -n "$CID" ] || fail "no 'web' container in $APP_DIR (start the stack once first)"

VOLUME="$(docker inspect -f \
  '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' \
  "$CID" 2>/dev/null || true)"
[ -n "$VOLUME" ] || fail "could not find the /data volume on container $CID"

IMAGE="${FARM_RESTORE_IMAGE:-$(docker inspect -f '{{.Config.Image}}' "$CID")}"
[ -n "$IMAGE" ] || fail "could not determine the image of $CID"

echo ">> backup:  $SOURCE"
echo ">> volume:  $VOLUME"
echo ">> image:   $IMAGE"
if [ -n "$SRC_DIR" ] && [ -f "$SRC_DIR/manifest.json" ]; then
  grep -E '"created_at"|"version"' "$SRC_DIR/manifest.json" | sed 's/^/   /'
fi
if [ "$ASSUME_YES" = 0 ]; then
  printf 'This replaces the live database%s. Continue? [y/N] ' \
    "$([ "$NO_MEDIA" = 1 ] && echo "" || echo " and media")"
  read -r answer
  case "$answer" in
    y | Y | yes | YES) ;;
    *) fail "aborted" ;;
  esac
fi

echo ">> stopping web"
"${COMPOSE[@]}" stop web >/dev/null

echo ">> restoring into the volume"
docker run --rm -i --user 0:0 \
  -v "$VOLUME:/data" \
  -v "$WORK:/restore:ro" \
  -e RESTORE_NO_MEDIA="$NO_MEDIA" \
  --entrypoint python "$IMAGE" - <<'PY'
import os, pathlib, pwd, shutil, tarfile, time

src = pathlib.Path("/restore")
dst = pathlib.Path("/data")
stamp = time.strftime("%Y%m%dT%H%M%S")

db = dst / "db.sqlite3"
if db.exists():
    aside = dst / f"db.sqlite3.pre-restore-{stamp}"
    shutil.copy2(db, aside)
    print(f"   current database saved as {aside}")

for suffix in ("-wal", "-shm"):
    (dst / f"db.sqlite3{suffix}").unlink(missing_ok=True)
shutil.copy2(src / "db.sqlite3", db)
print(f"   database restored from {src / 'db.sqlite3'}")

archive = src / "media.tar.gz"
if os.environ.get("RESTORE_NO_MEDIA") == "1":
    print("   media: skipped")
elif archive.is_file():
    (dst / "media").mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tf:
        tf.extractall(dst, filter="data")
    print(f"   media restored from {archive}")
else:
    print("   media: no media.tar.gz next to this backup, left untouched")

user = pwd.getpwnam("app")
shutil.chown(db, user.pw_name)
media = dst / "media"
if media.is_dir():
    for root, dirs, files in os.walk(media):
        shutil.chown(root, user.pw_name)
        for name in files:
            shutil.chown(os.path.join(root, name), user.pw_name)
print("   ownership set to app:app")
PY

echo ">> starting web (entrypoint re-applies migrations)"
"${COMPOSE[@]}" up -d web >/dev/null

CID="$("${COMPOSE[@]}" ps -q web)"
echo ">> waiting for the healthcheck"
for _ in $(seq 1 60); do
  if [ -z "$CID" ]; then
    status="not running"
    break
  fi
  status="$(docker inspect -f \
    '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
    "$CID" 2>/dev/null || echo unknown)"
  case "$status" in
    healthy) break ;;
    unhealthy | exited | dead) break ;;
  esac
  sleep 3
done
echo "   status: ${status:-unknown}"
if [ "${status:-unknown}" != "healthy" ]; then
  echo "!! the container is not healthy yet; inspect it with:"
  echo "   cd $APP_DIR && ${COMPOSE[*]} logs --tail 50 web"
fi

echo ">> row counts"
"${COMPOSE[@]}" exec -T web python - <<'PY' || echo "   (web did not answer; check the logs)"
import os, sqlite3
from urllib.parse import unquote, urlparse

url = os.environ.get("DJANGO_DATABASE_URL", "")
path = "/app/db.sqlite3"
if url.startswith("sqlite"):
    parsed = unquote(urlparse(url).path)
    path = parsed[1:] if parsed.startswith("//") else "/app/" + parsed.lstrip("/")
con = sqlite3.connect(path)
for table in (
    "app_base_user",
    "app_entity_entity",
    "app_operation_operation",
    "app_transaction_transaction",
    "app_inventory_product",
    "django_migrations",
):
    try:
        count = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.Error:
        count = "missing"
    print(f"   {table}: {count}")
PY

echo ">> done: https://hisab.mazr3a.garden/ (log in and spot-check a report)"
echo ">> rollback: copy the previous database back from the path printed above"
echo ">>           (inside the volume: /data/db.sqlite3.pre-restore-<stamp>)"
