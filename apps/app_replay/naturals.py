"""Natural-key extraction for export/replay.

A natural key is what makes a row identifiable across two databases: names,
codes and dates instead of auto-increment ids. Bundles map source ids to target
ids by re-resolving these keys, so a replay into a non-empty database does not
collide.

Keys are tuples of JSON-safe scalars. A relation inside a key is resolved
through the related model's own policy (so ``stakeholder.parent`` becomes the
parent entity's key); when no policy exists it degrades to
``("<model label>", pk)``, which is stable *within* one database but not across
them — callers that need cross-database stability must give the related model a
policy.
"""

import datetime
import decimal

from .policy import Policy, policy_for


def _scalar(value):
    """Coerce one key component into a JSON-safe scalar."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    return str(value)


def _from_instance(value):
    """Key component for a value that may be a related model instance."""
    meta = getattr(value, "_meta", None)
    if meta is None:
        return _scalar(value)
    label = meta.label_lower
    policy = policy_for(label)
    if policy and policy.natural:
        return {"model": label, "key": key_from_instance(value, policy)}
    return {"model": label, "pk": value.pk}


def key_from_instance(obj, policy: Policy | None = None) -> list | None:
    """Return the natural key of *obj* as a JSON-safe list, or ``None``."""
    if obj is None:
        return None
    if policy is None:
        policy = policy_for(obj._meta.label_lower)
    if policy is None or not policy.natural:
        return None
    key = []
    for name in policy.natural:
        try:
            if name.endswith("_id"):
                key.append(_scalar(getattr(obj, name)))
            else:
                key.append(_from_instance(getattr(obj, name)))
        except Exception:
            key.append(None)
    return key


def key_from_shape(label: str, shape: dict, policy: Policy | None = None) -> list | None:
    """Return the natural key encoded in a serialized ``new_shape`` map.

    ``new_shape`` stores relations as ``{"model": ..., "pk": ...}``; those are
    reduced to the raw pk, which is enough for the seeded models (all of whose
    natural-key fields are scalar).
    """
    if policy is None:
        policy = policy_for(label)
    if policy is None or not policy.natural:
        return None
    key = []
    for name in policy.natural:
        value = shape.get(name)
        if isinstance(value, dict) and "pk" in value:
            key.append(value.get("pk"))
        else:
            key.append(_scalar(value))
    if all(part is None for part in key):
        # A key of only nulls identifies nothing (an old or partial shape).
        return None
    return key


def key_text(label: str, key: list | None) -> str:
    """Human-readable form of a natural key, for error reports."""
    if key is None:
        return f"{label}:<no natural key>"
    return f"{label}:" + "|".join("" if part is None else str(part) for part in key)
