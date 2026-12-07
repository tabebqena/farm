#!/usr/bin/env python3
"""Create a consistent snapshot of the farm SQLite database and media.

Runs *inside* the app container and uses only the standard library, so it keeps
working when the Django app itself cannot start -- the usual moment a backup
matters. The database is copied with :meth:`sqlite3.Connection.backup`, which
reads one consistent view of a database that gunicorn workers have open.
Copying the file with ``cp`` can capture a torn database.

Output (one directory per run)::

    db.sqlite3      consistent copy, integrity checked
    media.tar.gz    media root contents (the backup directory is skipped)
    manifest.json    core row counts, version, sizes

Usage (normally through ``scripts/backup.sh``)::

    python - --out /data/backups/farm-20261207T023000 < scripts/snapshot.py

Environment:
    DJANGO_DATABASE_URL   ``sqlite:///relative`` or ``sqlite:////absolute``,
                          resolved exactly like ``farm/settings.py`` does;
                          defaults to ``./db.sqlite3``.
    DJANGO_MEDIA_ROOT     media root; defaults to ``./media``.
    DJANGO_BASE_DIR       base directory for relative database paths
                          (default: the working directory, ``/app`` in the
                          container, matching ``BASE_DIR`` in settings).

Exit codes: 0 ok, 2 usage, 3 database missing, 4 verification failure, 1 other.
"""

import argparse
import json
import os
import sqlite3
import sys
import tarfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

#: Tables reported in the manifest as a quick "does this backup look real"
#: signal. Missing tables are skipped so older backups still work.
CORE_TABLES = (
    "app_base_user",
    "app_entity_entity",
    "app_operation_operation",
    "app_transaction_transaction",
    "app_inventory_product",
    "django_migrations",
)


class SnapshotError(Exception):
    """A snapshot step failed; the message is shown to the operator."""

    def __init__(self, message: str, exit_code: int = 4) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def database_path(url: str | None, base_dir: Path | None = None) -> Path:
    """Resolve ``DJANGO_DATABASE_URL`` to a filesystem path.

    Mirrors ``farm.settings.parse_database_url``: no URL means
    ``<base>/db.sqlite3``, a single leading slash is relative to *base_dir*
    and a double leading slash is absolute.
    """
    base = base_dir or Path.cwd()
    if not url:
        return base / "db.sqlite3"
    if ":memory:" in url:
        raise SnapshotError("the configured database is in-memory", exit_code=3)

    parsed = urlparse(url)
    scheme = parsed.scheme.split("+", 1)[0].lower()
    if scheme not in {"sqlite", "sqlite3"}:
        raise SnapshotError(
            f"DJANGO_DATABASE_URL uses {scheme!r}; this snapshot handles SQLite "
            "only (use pg_dump for PostgreSQL)"
        )

    path = unquote(parsed.path)
    if path.startswith("//"):
        return Path(path[1:])
    return base / path.lstrip("/")


def snapshot_database(source_path: Path, dest_path: Path) -> dict:
    """Copy *source_path* to *dest_path*, then verify the copy."""
    if not source_path.is_file():
        raise SnapshotError(f"database file not found: {source_path}", exit_code=3)

    dest_path.unlink(missing_ok=True)
    try:
        with closing(
            sqlite3.connect(str(source_path), timeout=30)
        ) as source, closing(sqlite3.connect(str(dest_path))) as dest:
            source.backup(dest)
    except sqlite3.Error as exc:
        raise SnapshotError(f"sqlite backup failed: {exc}") from exc

    with closing(sqlite3.connect(str(dest_path))) as check:
        integrity = [row[0] for row in check.execute("PRAGMA integrity_check")]
        if integrity != ["ok"]:
            raise SnapshotError(
                "integrity_check failed on the copy: " + "; ".join(integrity[:5])
            )

        broken = check.execute("PRAGMA foreign_key_check").fetchmany(5)
        if broken:
            raise SnapshotError(
                f"foreign_key_check reported broken rows: {broken[:3]}"
            )

        counts = {}
        for table in CORE_TABLES:
            try:
                counts[table] = check.execute(
                    f'SELECT COUNT(*) FROM "{table}"'
                ).fetchone()[0]
            except sqlite3.Error:
                counts[table] = None  # absent in this (older) schema
        tables = check.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        ).fetchone()[0]

    return {
        "source": str(source_path),
        "bytes": dest_path.stat().st_size,
        "tables": tables,
        "counts": counts,
    }


def archive_media(media_root: Path, dest_path: Path, skip: Path | None) -> dict:
    """Write *media_root* into a gzipped tar, skipping the *skip* subtree."""
    if not media_root.is_dir():
        return {"source": str(media_root), "files": 0, "bytes": 0, "missing": True}

    skip_resolved = skip.resolve() if skip is not None else None

    def excluded(path: Path) -> bool:
        if skip_resolved is None:
            return False
        resolved = path.resolve()
        return resolved == skip_resolved or skip_resolved in resolved.parents

    base_name = media_root.name or "media"
    files = 0
    total = 0
    dest_path.unlink(missing_ok=True)
    with tarfile.open(dest_path, "w:gz", compresslevel=6) as archive:
        for dirpath, dirnames, filenames in os.walk(media_root):
            dirnames.sort()
            filenames.sort()
            current = Path(dirpath)
            if excluded(current):
                dirnames[:] = []
                continue
            dirnames[:] = [name for name in dirnames if not excluded(current / name)]
            arcname = Path(base_name) / current.relative_to(media_root)
            archive.add(current, arcname=str(arcname), recursive=False)
            for name in filenames:
                file_path = current / name
                if excluded(file_path):
                    continue
                archive.add(file_path, arcname=str(arcname / name), recursive=False)
                files += 1
                total += file_path.stat().st_size

    return {
        "source": str(media_root),
        "files": files,
        "bytes": total,
        "archive_bytes": dest_path.stat().st_size,
    }


def read_version(path: Path) -> str:
    """Return the first non-comment line of *path*, or ``"unknown"``."""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        pass
    return "unknown"


def write_manifest(dest_path: Path, database: dict, media: dict, version: str) -> dict:
    """Write the human- and machine-readable manifest next to the artifacts."""
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "host": os.uname().nodename,
        "version": version,
        "database": database,
        "media": media,
    }
    dest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def build(
    out_dir: Path,
    db_path: Path,
    media_root: Path | None,
    version_path: Path,
) -> dict:
    """Create the artifacts in *out_dir* and return the manifest."""
    if out_dir.exists():
        raise SnapshotError(f"output directory already exists: {out_dir}")
    out_dir.mkdir(parents=True)

    database = snapshot_database(db_path, out_dir / "db.sqlite3")
    if media_root is None:
        media = {"skipped": True}
    else:
        media = archive_media(media_root, out_dir / "media.tar.gz", skip=out_dir)
    return write_manifest(
        out_dir / "manifest.json",
        database,
        media,
        version=read_version(version_path),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="snapshot.py",
        description="Snapshot the farm SQLite database and media (stdlib only).",
    )
    parser.add_argument(
        "--out", required=True, type=Path, help="directory to create for this run"
    )
    parser.add_argument("--db", type=Path, help="override the database path")
    parser.add_argument("--media", type=Path, help="override the media root")
    parser.add_argument("--no-media", action="store_true", help="skip media")
    args = parser.parse_args(argv)

    try:
        base_dir = Path(os.environ.get("DJANGO_BASE_DIR") or Path.cwd())
        db_path = args.db or database_path(
            os.environ.get("DJANGO_DATABASE_URL"), base_dir=base_dir
        )
        media_root = None
        if not args.no_media:
            media_root = args.media or Path(
                os.environ.get("DJANGO_MEDIA_ROOT") or (base_dir / "media")
            )
        manifest = build(
            out_dir=args.out,
            db_path=db_path,
            media_root=media_root,
            version_path=base_dir / "VERSION",
        )
    except SnapshotError as exc:
        print(f"snapshot: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"snapshot: {exc}", file=sys.stderr)
        return 1

    database = manifest["database"]
    media = manifest["media"]
    print(
        "snapshot: {out} db={db_bytes}B tables={tables} media_files={files} "
        "media_bytes={media_bytes}B".format(
            out=args.out,
            db_bytes=database["bytes"],
            tables=database["tables"],
            files=media.get("files", 0),
            media_bytes=media.get("bytes", 0),
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
