"""``manage.py fingerprint`` — content fingerprint of the business database.

``scripts/backup.sh`` uses this before every backup run: if the fingerprint
matches the one belonging to the newest verified backup, nothing business
related changed and the run is skipped (no snapshot, no upload). The fingerprint
is deliberately *logical* — a SHA-256 over the rows, not over the SQLite file,
whose bytes change on checkpoints and page reuse without any data change.

Business data plus the audit trail. Only ``sessions`` and the ``admin`` log
are ignored. ``app_audit`` (``SaveLog`` / ``ActionTrace``, including
``hard_delete`` rows) and the persistent ``NumberCounter`` rows are included:
they are the only surviving state of a create->hard-delete interval, and
excluding them would let a backup be skipped over a deletion. A login-only
day therefore changes the hash (login saves ``last_login`` and journals a
trace/save) and produces a backup — accepted deliberately. The
``app_base_user.last_login`` / ``updated_at`` columns themselves are still
ignored as fields, but the login's ``SaveLog``/``ActionTrace`` rows are not.

The applied migrations are part of the hash, so a schema-only deploy still
produces a fresh backup. The media tree contributes a second hash over every
file's path, size and ``mtime_ns``.

Usage::

    manage.py fingerprint                 # db=… and media=… lines
    manage.py fingerprint --no-media      # database hash only

Output is one ``key=value`` per line on stdout (``algo``, ``db``, ``media``);
everything that could be mistaken for data is kept off stdout.
"""

import hashlib
import os
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.migrations.recorder import MigrationRecorder

#: Bump when the hashing scheme changes; backup.sh stores it with the state and
#: refuses to compare fingerprints produced by a different algorithm.
FINGERPRINT_ALGO = "2"

#: Apps whose tables are not business data (audit + counters ARE hashed).
EXCLUDED_APPS = frozenset({"sessions", "admin"})

#: Derived operational bookkeeping models excluded from the business hash:
#: NotebookLM export watermarks change on every upload but are not farm data.
IGNORED_MODELS = frozenset({"app_entity.entitynotebookexport"})

#: Columns that change without a business edit, per ``app_label.model_name``.
IGNORED_FIELDS = {
    "app_base.user": frozenset({"last_login", "updated_at"}),
}

#: Hash input used when the media root does not exist, so an empty installation
#: has a stable value instead of an error.
MEDIA_MISSING = "#media|missing\n"


def media_fingerprint(root: str | Path) -> str:
    """Hash the media tree as ``(relative path, size, mtime_ns)``.

    Metadata is enough to notice any write: a changed file changes its size or
    its modification time, and adding or removing a file changes the listing.
    File *contents* are not read, which keeps a large media tree cheap.
    """
    hasher = hashlib.sha256()
    root = Path(root)
    if not root.is_dir():
        hasher.update(MEDIA_MISSING.encode("utf-8"))
        return hasher.hexdigest()

    hasher.update(b"#media|path,size,mtime_ns\n")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        for name in filenames:
            path = Path(dirpath, name)
            try:
                stat = path.stat()
            except OSError:
                continue
            relative = path.relative_to(root).as_posix()
            hasher.update(
                f"{relative}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode("utf-8")
            )
    return hasher.hexdigest()


def model_fields(model) -> list[str]:
    """Return the concrete column names to hash for *model*.

    ``IGNORED_FIELDS`` removes columns that churn without a business edit;
    everything else (including foreign keys, whose attname is ``field_id``) is
    included.
    """
    ignored = IGNORED_FIELDS.get(model._meta.label_lower, frozenset())
    return [
        field.attname
        for field in model._meta.concrete_fields
        if field.attname not in ignored
    ]


class Command(BaseCommand):
    help = (
        "Print a content fingerprint of the business database and media tree. "
        "Used by scripts/backup.sh to skip a backup when nothing changed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--database",
            default=DEFAULT_DB_ALIAS,
            help="The database alias to fingerprint (default: default).",
        )
        parser.add_argument(
            "--no-media",
            action="store_true",
            help="Only fingerprint the database, not the media tree.",
        )

    def handle(self, *args, **options):
        using = options["database"]
        database_hash = self.database_hash(using)
        if options["no_media"]:
            media_hash = "none"
        else:
            media_hash = media_fingerprint(settings.MEDIA_ROOT)

        self.stdout.write(f"algo={FINGERPRINT_ALGO}")
        self.stdout.write(f"db=sha256:{database_hash}")
        self.stdout.write(f"media=sha256:{media_hash}")

    def database_hash(self, using: str) -> str:
        """Hash every row of every business table plus the applied migrations.

        All reads run in one transaction so the hash reflects a single snapshot
        of a database that gunicorn may be writing to.
        """
        hasher = hashlib.sha256()
        with transaction.atomic(using=using):
            for model in apps.get_models(include_auto_created=True):
                meta = model._meta
                if meta.proxy or not meta.managed:
                    continue
                if meta.app_label in EXCLUDED_APPS:
                    continue
                if meta.label_lower in IGNORED_MODELS:
                    continue

                fields = model_fields(model)
                hasher.update(
                    f"#{meta.label_lower}|{meta.db_table}|{','.join(fields)}\n".encode(
                        "utf-8"
                    )
                )
                # ``_base_manager`` so every row is hashed regardless of the
                # default manager's queryset class.
                queryset = (
                    model._base_manager.using(using)
                    .order_by("pk")
                    .values_list(*fields)
                )
                for row in queryset.iterator(chunk_size=2000):
                    hasher.update(repr(row).encode("utf-8"))
                    hasher.update(b"\n")

            hasher.update(b"#django_migrations|app,name,applied\n")
            migrations = (
                MigrationRecorder.Migration.objects.using(using)
                .order_by("app", "name", "applied")
                .values_list("app", "name", "applied")
            )
            for row in migrations.iterator(chunk_size=2000):
                hasher.update(repr(row).encode("utf-8"))
                hasher.update(b"\n")
        return hasher.hexdigest()
