"""Replay-side timestamp overrides for :class:`~apps.app_base.models.BaseModel`.

The replay engine re-submits captured actions through the real HTTP stack, so
every ``save()`` would normally re-stamp ``created_at`` / ``updated_at``
with the replay time. The runner installs an
ordered list of the source's save entries around each request;
:class:`BaseModel.save` consumes the first matching entry and applies its
original timestamps instead, so the replayed database keeps the source's
timestamps column for column.

Saves that no entry matches (extra saves the source journal never recorded)
fall back to the normal ``timezone.now()`` stamping. The queue is thread-local
and empty unless the replay runner installed entries.
"""

import datetime
import threading

_thread_local = threading.local()


def push_save_timestamps(entries):
    """Install *entries* as the queue of pending save timestamps.

    Each entry is a dict with ``model`` (``app_label.model``), ``kind``
    (``create`` / ``update``) and the original ``created_at`` /
    ``updated_at`` values as ISO-8601 strings (``None`` allowed). Any legacy
    ``deleted_at`` key in an old entry is ignored by the applier.
    """
    _thread_local.queue = list(entries)


def clear_save_timestamps():
    """Drop any remaining entries (the replayed request has finished)."""
    _thread_local.queue = []


def pop_save_timestamps(model_label, kind):
    """Consume and return the next entry for *model_label*.

    Matches ``(model, kind)`` exactly first; when nothing matches exactly, the
    first entry of the same model is taken — a row created before the journal
    existed is logged as ``update`` on the source side but is a ``create`` on
    the target, the same drift :func:`~apps.app_replay.replay._pair_saves`
    tolerates. Returns ``None`` when the queue is empty or nothing matches.
    """
    queue = getattr(_thread_local, "queue", None)
    if not queue:
        return None
    for index, entry in enumerate(queue):
        if entry.get("model") == model_label and entry.get("kind") == kind:
            return queue.pop(index)
    for index, entry in enumerate(queue):
        if entry.get("model") == model_label:
            return queue.pop(index)
    return None


def parse_iso(value):
    """Parse an ISO-8601 string into an aware ``datetime``, or ``None``."""
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
