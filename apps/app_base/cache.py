"""Shared query-result caching for the expensive ledger computations.

Phase 1 caches *computed values* — report statements and entity money
aggregates (balances / payables / receivables / profit-and-loss) — never
querysets or model instances. The same computation therefore reaches the
database once; later calls are served from the cache until invalidation.

Invalidation is generation-based: every key embeds the current namespace
generation. All ledger-cached data MUST use the shared ``"ledger"``
namespace (distinguished by key parts such as ``("entity", ... )`` or
``("report", ...)``) — that is the generation committed ledger writes
bump, and per-kind namespaces would never be invalidated by it. Saving a ledger-affecting
model bumps the generation via :func:`django.db.transaction.on_commit`
(see :meth:`apps.app_base.models.BaseModel.save`), and hard deletes —
which bypass ``save()`` through Django's deletion ``Collector`` — bump
it through the ``post_delete`` receiver at the bottom of this module.
Only committed writes invalidate; orphaned entries expire through the
TTL backstop (``FARM_CACHE_TIMEOUT`` seconds, ``settings``).

Cached values must be plain picklable data (``dict``/``list`` of
``Decimal``/``date``/``str``/``bool``). Lazy translations must be
resolved to ``str`` by the caller before caching (see
``apps.app_report.reporting._plain``), and values containing model
instances must not be cached at all (see the note on
``reporting.sold_animal_profitability``).

Every cache failure is swallowed (logged, treated as a miss): caching is
an optimization and must never break a page load or a ledger write.
"""

import hashlib

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_delete

from .logging_utils import logger

LEDGER_NAMESPACE = "ledger"

#: Concrete model labels (``app_label.model_name``) whose writes change
#: the cached money figures. Both ``save()`` (via ``BaseModel``) and hard
#: deletes invalidate on their behalf. The list errs wide: over-eager
#: invalidation only costs cache hits, missed invalidation costs
#: correctness.
LEDGER_MODEL_LABELS = frozenset(
    {
        "app_adjustment.adjustment",
        "app_adjustment.expenselineadjustment",
        "app_adjustment.invoiceitemadjustment",
        "app_adjustment.invoiceitemadjustmentline",
        "app_entity.entity",
        "app_inventory.inventorymovementline",
        "app_inventory.invoiceitem",
        "app_inventory.product",
        "app_inventory.productcapitalvaluation",
        "app_inventory.producttemplate",
        "app_operation.expenseline",
        "app_operation.operation",
        "app_transaction.transaction",
    }
)


def default_timeout():
    """TTL backstop (seconds) for entries stored through this module."""
    return int(getattr(settings, "FARM_CACHE_TIMEOUT", 300))


def _generation_key(namespace):
    return f"farm:{namespace}:generation"


def ledger_generation(namespace=LEDGER_NAMESPACE):
    """Current generation for *namespace* (0 when unset or unreadable)."""
    try:
        value = cache.get(_generation_key(namespace))
    except Exception as exc:  # cache is an optimization, never fatal
        logger.warning("Cache generation read failed | error=%s", exc)
        return 0
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0


def bump_generation(namespace=LEDGER_NAMESPACE):
    """Increment *namespace*'s generation, orphaning all of its entries."""
    try:
        try:
            cache.incr(_generation_key(namespace))
        except ValueError:
            # No generation stored yet (first write ever): start at 1.
            cache.set(_generation_key(namespace), 1, timeout=None)
    except Exception as exc:  # a failed bump degrades to TTL expiry
        logger.warning("Cache generation bump failed | error=%s", exc)


def bump_ledger_generation():
    """Invalidate every ledger-namespaced entry (the post-commit target)."""
    bump_generation(LEDGER_NAMESPACE)


def make_key(namespace, *parts):
    """Build a generation-stamped cache key from its identifying *parts*."""
    raw = "|".join(
        [namespace, f"v{ledger_generation(namespace)}", *(str(p) for p in parts)]
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"farm:{namespace}:{digest}"


def get_or_set(namespace, parts, producer, timeout=None):
    """Return the cached value for ``(namespace, parts)`` or compute it.

    ``producer`` is a zero-argument callable run at most once (across
    processes sharing the backend) until the namespace generation bumps
    or the entry expires. ``None`` results are returned but never stored
    (they are usually cheap guard-clause exits). Cache failures are
    logged and treated as misses.
    """
    key = make_key(namespace, *parts)
    try:
        cached = cache.get(key)
    except Exception as exc:
        logger.warning("Cache read failed | key=%s error=%s", key, exc)
        cached = None
    if cached is not None:
        return cached
    value = producer()
    if value is not None:
        try:
            cache.set(
                key,
                value,
                timeout=default_timeout() if timeout is None else timeout,
            )
        except Exception as exc:
            logger.warning("Cache write failed | key=%s error=%s", key, exc)
    return value


def _invalidate_on_delete(sender, instance, **kwargs):
    """Bump the ledger generation after a hard delete of a ledger model.

    Hard deletes (the operation grace-window undo) physically remove
    rows through Django's deletion ``Collector`` without calling
    ``save()``; this receiver is the invalidation path for them. The
    bump itself is deferred to commit for the same reason as in
    ``BaseModel.save()``.
    """
    concrete = instance._meta.concrete_model or type(instance)
    if concrete._meta.label_lower in LEDGER_MODEL_LABELS:
        transaction.on_commit(bump_ledger_generation)


post_delete.connect(
    _invalidate_on_delete,
    dispatch_uid="farm_app_base_cache_invalidate_delete",
)
