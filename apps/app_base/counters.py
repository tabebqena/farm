"""Persistent per-scope batch/tag counters.

Batch numbers (per document/operation, see the seven ``next_batch_number``
generators) and product tags must never be reused after a row is hard-deleted,
so the allocation state lives in the :class:`NumberCounter` table instead of
being recomputed as ``max(live rows) + 1``. Rollbacks roll the increment back
with the creation; gaps are possible only from explicit-number jumps.

Allocation discipline (plan D14):

- :func:`allocate_number` is the *consuming* path and is only called from
  model save (inside the caller's transaction). It is a single atomic
  ``INSERT ... ON CONFLICT ... DO UPDATE ... RETURNING`` statement with a
  busy-retry loop — never SELECT-then-UPDATE inside a deferred transaction
  (production is multi-worker gunicorn on a ``journal_mode=delete`` SQLite
  file, where a read->write upgrade can raise ``SQLITE_BUSY``).
- :func:`peek_number` is read-only and is what forms, wizards and
  ``next_batch_number()`` call: validation and GET never write counters.
- :func:`sync_number` bumps a counter to at least ``used_number + 1`` after
  an explicit-number save (replayed rows, shared-batch rows).

``scope_id_2`` is a non-null sentinel (``0`` = no second dimension) so the
``UniqueConstraint`` actually enforces on SQLite, where NULLs are distinct.

Product-tag convention: ``scope_content_type`` is the ``Entity`` content
type, ``scope_id`` is the entity pk and ``scope_id_2`` is the template pk, so
Entity cleanup filters on ``scope_id`` and ProductTemplate cleanup on
``scope_id_2``.
"""

import time

from django.contrib.contenttypes.models import ContentType
from django.db import OperationalError, connection, transaction as db_transaction

from .models import NumberCounter


def _content_type_id(model_or_instance) -> int:
    """Concrete content-type id for a model class or instance (never a proxy)."""
    cls = model_or_instance if isinstance(model_or_instance, type) else type(model_or_instance)
    return ContentType.objects.get_for_model(cls, for_concrete_model=True).pk


def _run_upsert(ct_id, scope_id, scope_id_2, kind, insert_next, bump, using=None):
    """Run one atomic upsert and return the resulting ``next_value``.

    ``bump=True`` allocates (conflict path increments by one);
    ``bump=False`` syncs (conflict path keeps ``max(existing, insert_next)``).
    Each attempt runs in its own savepoint so a busy/locked failure does not
    poison the caller's outer transaction.
    """
    table = NumberCounter._meta.db_table
    if bump:
        conflict = f"DO UPDATE SET next_value = {table}.next_value + 1"
    else:
        conflict = f"DO UPDATE SET next_value = MAX({table}.next_value, EXCLUDED.next_value)"
    sql = (
        f"INSERT INTO {table} "
        "(scope_content_type_id, scope_id, scope_id_2, kind, next_value) "
        "VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT(scope_content_type_id, scope_id, scope_id_2, kind) "
        f"{conflict} RETURNING next_value"
    )
    params = [ct_id, int(scope_id), int(scope_id_2 or 0), kind, int(insert_next)]
    last_exc = None
    for attempt in range(6):
        try:
            with db_transaction.atomic(using=using):
                conn = connection if using is None else _connection(using)
                with conn.cursor() as cursor:
                    cursor.execute(sql, params)
                    row = cursor.fetchone()
            return int(row[0])
        except OperationalError as exc:
            last_exc = exc
            message = str(exc).lower()
            if ("locked" not in message and "busy" not in message) or attempt == 5:
                raise
            time.sleep(0.05 * (attempt + 1))
    raise last_exc  # pragma: no cover - unreachable (loop raises or returns)


def _connection(using):
    from django.db import connections

    return connections[using]


def allocate_number(ct_id, scope_id, scope_id_2, kind, *, live_next=1, using=None) -> int:
    """Consume and return the next number for a scope.

    ``live_next`` is the first free number derived from live rows
    (``max + 1``); it only seeds a brand-new counter row. On conflict the
    stored counter wins, so numbers are never reused after hard delete.
    """
    resulting_next = _run_upsert(
        ct_id, scope_id, scope_id_2, kind, int(live_next) + 1, bump=True, using=using
    )
    return resulting_next - 1


def peek_number(ct_id, scope_id, scope_id_2, kind, *, live_next=1, using=None) -> int:
    """Return the next free number without consuming it (read-only)."""
    counter = (
        NumberCounter.objects.using(using)
        .filter(
            scope_content_type_id=ct_id,
            scope_id=int(scope_id),
            scope_id_2=int(scope_id_2 or 0),
            kind=kind,
        )
        .values_list("next_value", flat=True)
        .first()
    )
    return max(int(counter or 1), int(live_next))


def sync_number(ct_id, scope_id, scope_id_2, kind, used_number, *, using=None) -> None:
    """Ensure the scope counter is at least ``used_number + 1`` (no-op if ahead)."""
    if used_number is None:
        return
    _run_upsert(
        ct_id, scope_id, scope_id_2, kind, int(used_number) + 1, bump=False, using=using
    )


def operation_scope_ct() -> int:
    """Content-type id of the concrete ``Operation`` model (operation scopes)."""
    from apps.app_operation.models.operation import Operation

    return _content_type_id(Operation)


def entity_scope_ct() -> int:
    """Content-type id of the concrete ``Entity`` model (product-tag scopes)."""
    from apps.app_entity.models import Entity

    return _content_type_id(Entity)


def concrete_ct_id(model_or_instance) -> int:
    return _content_type_id(model_or_instance)
