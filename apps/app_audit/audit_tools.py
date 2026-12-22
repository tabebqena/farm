"""Shared helpers for audit metadata, baseline snapshots and DB_Event replay."""

import json
import os
import subprocess
from pathlib import Path

from django.apps import apps as django_apps
from django.conf import settings
from django.db import connection, connections
from django.db.migrations.recorder import MigrationRecorder

EXCLUDED_APPS = {"app_audit", "app_replay"}


def current_version() -> str:
    path = Path(settings.BASE_DIR) / "VERSION"
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line[:40]
    except OSError:
        pass
    return ""


def current_git_commit() -> str:
    for key in ("APP_GIT_COMMIT", "GIT_COMMIT", "SOURCE_COMMIT"):
        value = os.environ.get(key, "").strip()
        if value:
            return value[:80]
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(settings.BASE_DIR),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()[:80]
    except Exception:
        pass
    return ""


def applied_migrations() -> list[str]:
    recorder = MigrationRecorder(connection)
    applied = recorder.applied_migrations()
    return sorted(f"{app}.{name}" for (app, name) in applied.keys())


def tracked_models():
    """Return concrete, managed project models (with auto-created M2M tables)."""
    models = []
    for model in django_apps.get_models(include_auto_created=True):
        meta = model._meta
        if meta.proxy or not meta.managed:
            continue
        if not meta.app_label.startswith("app_"):
            continue
        if meta.app_label in EXCLUDED_APPS:
            continue
        models.append(model)
    return models


def tracked_model_order():
    """Order tracked models so FK parents precede children when possible."""
    models = tracked_models()
    by_name = {m._meta.label_lower: m for m in models}
    deps = {}
    for model in models:
        label = model._meta.label_lower
        needed = set()
        for field in model._meta.concrete_fields:
            if not getattr(field, "is_relation", False):
                continue
            related = getattr(field, "related_model", None)
            if related is None:
                continue
            rel_label = related._meta.label_lower
            if rel_label in by_name and rel_label != label:
                needed.add(rel_label)
        deps[label] = needed
    ordered = []
    remaining = dict(deps)
    while remaining:
        ready = sorted(
            label for label, needed in remaining.items()
            if not (needed & set(remaining))
        )
        if not ready:
            ready = sorted(remaining)
        for label in ready:
            ordered.append(by_name[label])
            remaining.pop(label, None)
    return ordered


def _max_id(alias, table):
    with connections[alias].cursor() as cursor:
        cursor.execute(
            f"SELECT MAX({connections[alias].ops.quote_name('id')}) "
            f"FROM {connections[alias].ops.quote_name(table)}"
        )
        row = cursor.fetchone()
        return int(row[0]) if row and row[0] is not None else 0


def sequence_high_water(models=None, using=None) -> dict:
    alias = using or "default"
    conn = connections[alias]
    models = list(models) if models is not None else tracked_models()
    result = {}
    with conn.cursor() as cursor:
        for model in models:
            meta = model._meta
            try:
                pk_field = meta.pk
            except Exception:
                continue
            if pk_field is None or pk_field.name != "id":
                continue
            table = meta.db_table
            max_id = _max_id(alias, table)
            high = max_id
            if conn.vendor == "sqlite":
                try:
                    cursor.execute(
                        "SELECT seq FROM sqlite_sequence WHERE name = %s", [table]
                    )
                    row = cursor.fetchone()
                    if row and row[0] is not None:
                        high = max(high, int(row[0]))
                except Exception:
                    pass
            elif conn.vendor == "postgresql":
                try:
                    cursor.execute(
                        "SELECT pg_sequence_last_value("
                        "pg_get_serial_sequence(%s, 'id'))",
                        [table],
                    )
                    row = cursor.fetchone()
                    if row and row[0] is not None:
                        high = max(high, int(row[0]))
                except Exception:
                    pass
            result[meta.label_lower] = high
    return result


def reset_sequence_high_water(high_water: dict, using=None) -> None:
    alias = using or "default"
    conn = connections[alias]
    by_label = {m._meta.label_lower: m for m in tracked_models()}
    with conn.cursor() as cursor:
        for label, value in (high_water or {}).items():
            model = by_label.get(label)
            if model is None:
                continue
            try:
                if model._meta.pk is None or model._meta.pk.name != "id":
                    continue
            except Exception:
                continue
            table = model._meta.db_table
            high = int(value or 0)
            if conn.vendor == "sqlite":
                try:
                    cursor.execute(
                        "SELECT seq FROM sqlite_sequence WHERE name = %s", [table]
                    )
                    row = cursor.fetchone()
                    if row:
                        cursor.execute(
                            "UPDATE sqlite_sequence SET seq = %s WHERE name = %s",
                            [high, table],
                        )
                    elif high:
                        cursor.execute(
                            "INSERT INTO sqlite_sequence(name, seq) VALUES (%s, %s)",
                            [table, high],
                        )
                except Exception:
                    pass
            elif conn.vendor == "postgresql":
                try:
                    cursor.execute(
                        "SELECT pg_get_serial_sequence(%s, 'id')", [table]
                    )
                    row = cursor.fetchone()
                    if row and row[0]:
                        cursor.execute(
                            "SELECT setval(%s, %s, true)",
                            [row[0], max(high, 1)],
                        )
                except Exception:
                    pass


def state_hash(state) -> str:
    from apps.app_audit.context import state_hash as _hash

    return _hash(state)
