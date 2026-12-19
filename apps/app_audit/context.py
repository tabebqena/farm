"""Request-scoped provenance runtime.

``BaseModel.save()`` calls :func:`record_save` for every write. For a mutating
request the middleware stashes a pending :class:`ActionTrace` draft (the raw
input) on a contextvar; the draft is materialised as a real row by
:func:`record_save` the **first** time the request writes a tracked row — inside
the same transaction as that business write. A request that never writes
anything (failed validation, guard rejection, session-only wizard step) leaves
no trace at all. A surrounding :func:`derived` block tags a write as
*auto-created* and records the rule that produced it.

Everything here is a no-op when tracking is disabled (``FARM_TRACKING_ENABLED``)
or when there is no pending draft. Audit-write failures are deliberately **not**
swallowed: the audit row shares the transaction with the business row, so a
broken audit write fails the whole save instead of silently diverging.
"""

import contextlib
import contextvars
import logging

from django.conf import settings
from django.urls import Resolver404, resolve
from django.utils import timezone

logger = logging.getLogger("farm")

_current_trace = contextvars.ContextVar("audit_current_trace", default=None)
_current_role = contextvars.ContextVar("audit_current_role", default=None)
_current_reason = contextvars.ContextVar("audit_current_reason", default=None)
_current_origin = contextvars.ContextVar("audit_current_origin", default="model")
_pending_draft = contextvars.ContextVar("audit_pending_draft", default=None)

# POST keys that must never be persisted verbatim in the trace payload.
_REDACTED_FIELDS = {"csrfmiddlewaretoken", "password", "password1", "password2"}


def is_enabled() -> bool:
    """Whether provenance tracking is switched on for this process."""
    return bool(getattr(settings, "FARM_TRACKING_ENABLED", True))


def get_current_trace():
    """The :class:`ActionTrace` for the running request, or ``None``."""
    return _current_trace.get()


# --------------------------------------------------------------------------- #
# Trace lifecycle (driven by the middleware)
# --------------------------------------------------------------------------- #
def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def _resolve_view(request):
    """Resolve the request URL to ``(view_name, {kwarg: str})``.

    The middleware runs before URL resolution, so ``request.resolver_match`` is
    usually unset here; fall back to resolving the path directly. Returns
    ``("", {})`` when the path does not resolve.
    """
    resolver = getattr(request, "resolver_match", None)
    if resolver is None:
        try:
            resolver = resolve(request.path)
        except Resolver404:
            return "", {}
    kwargs = {
        str(key): str(value)
        for key, value in (getattr(resolver, "kwargs", None) or {}).items()
    }
    return getattr(resolver, "url_name", "") or "", kwargs


def sanitize_payload(request) -> dict:
    """Turn ``request.POST`` into a JSON-safe ``{field: [values]}`` map."""
    payload = {}
    try:
        items = request.POST.lists()
    except Exception:
        return payload
    for key, values in items:
        if key in _REDACTED_FIELDS:
            payload[key] = ["<redacted>"]
            continue
        safe = []
        for value in values:
            try:
                safe.append(str(value)[:2000])
            except Exception:
                safe.append("<unserializable>")
        payload[key] = safe
    if getattr(request, "FILES", None):
        payload["__files__"] = list(request.FILES.keys())
    return payload


def start_trace(request):
    """Build the pending :class:`ActionTrace` draft for *request* (no DB write).

    The draft is materialised by :func:`record_save` the first time the request
    writes a tracked row. Returns the draft dict, or ``None`` when tracking is
    off.
    """
    if not is_enabled():
        return None
    user = getattr(request, "user", None)
    actor = user if (user is not None and user.is_authenticated) else None
    action, view_kwargs = _resolve_view(request)
    group_key = ""
    try:
        group_key = request.session.get("audit_group_key", "") or ""
    except Exception:
        group_key = ""
    return {
        "actor": actor,
        "method": request.method,
        "path": (request.path or "")[:512],
        "action": action,
        "view_kwargs": view_kwargs,
        "payload": sanitize_payload(request),
        "group_key": group_key,
        "ip": _client_ip(request),
    }


def set_draft(draft):
    """Bind *draft* as the pending trace; returns a reset token."""
    return _pending_draft.set(draft)


def reset_draft(token):
    """Restore the previously pending draft."""
    _pending_draft.reset(token)


def set_trace(trace):
    """Bind *trace* as the active trace; returns a reset token."""
    return _current_trace.set(trace)


def reset_trace(token):
    """Restore the previously active trace."""
    _current_trace.reset(token)


def _flush_draft(draft):
    """Materialise *draft* as an :class:`ActionTrace` row and bind it.

    Runs inside the current transaction (the first business write's
    transaction), so the trace and the write commit — or roll back — together.
    Raises on failure on purpose: a request whose audit record cannot be
    persisted must not keep its business writes.
    """
    from .models import ActionTrace, TraceStatus

    trace = ActionTrace.objects.create(
        actor=draft["actor"],
        method=draft["method"],
        path=draft["path"],
        action=draft["action"],
        view_kwargs=draft["view_kwargs"],
        payload=draft["payload"],
        status=TraceStatus.IN_PROGRESS,
        group_key=draft["group_key"],
        ip=draft["ip"],
    )
    _pending_draft.set(None)
    _current_trace.set(trace)
    return trace


def set_root(obj, trace=None):
    """Point *trace* (default: the active trace) at the record the action created."""
    if trace is None:
        trace = _current_trace.get()
    if trace is None or obj is None:
        return
    meta = getattr(obj, "_meta", None)
    if meta is None:
        return
    concrete = getattr(meta, "concrete_model", None) or obj.__class__
    cmeta = concrete._meta
    trace.root_app = cmeta.app_label
    trace.root_model = cmeta.model_name
    trace.root_pk = str(obj.pk)


def finish_trace(trace=None, *, status=None, error="", root=None):
    """Persist the final state of the request's trace (called by the middleware).

    No-op when the request never flushed a trace (nothing was written), and it
    skips the update when the row has been rolled back together with the
    request's transaction (the existence check below).
    """
    if trace is None:
        trace = _current_trace.get()
    if trace is None:
        return
    from .models import ActionTrace, TraceStatus

    if root is not None:
        set_root(root, trace)
    if status is not None:
        trace.status = status
    elif trace.status == TraceStatus.IN_PROGRESS:
        trace.status = TraceStatus.SUCCESS
    if error and not trace.error:
        trace.error = str(error)[:5000]
    try:
        if trace.created_at is not None:
            elapsed = timezone.now() - trace.created_at
            trace.duration_ms = max(0, int(elapsed.total_seconds() * 1000))
    except Exception:
        pass
    try:
        if not ActionTrace.objects.filter(pk=trace.pk).exists():
            # The request's transaction rolled back; the trace is gone with it.
            return
        trace.save(
            update_fields=[
                "status",
                "error",
                "root_app",
                "root_model",
                "root_pk",
                "duration_ms",
            ]
        )
    except Exception:
        logger.exception("audit: failed to finish trace %s", getattr(trace, "pk", None))


# --------------------------------------------------------------------------- #
# Derived (auto-created) marking
# --------------------------------------------------------------------------- #
@contextlib.contextmanager
def derived(role, reason_code=None, origin="model"):
    """Mark every save performed inside this block as auto-created.

    *role* names what the row is (e.g. ``ISSUANCE_TXN``); *reason_code* points
    into :mod:`apps.app_audit.reasons` for the human explanation.
    """
    role_token = _current_role.set(role)
    reason_token = _current_reason.set(reason_code)
    origin_token = _current_origin.set(origin)
    try:
        yield
    finally:
        _current_role.reset(role_token)
        _current_reason.reset(reason_token)
        _current_origin.reset(origin_token)


# --------------------------------------------------------------------------- #
# The central save hook (called from BaseModel.save / delete)
# --------------------------------------------------------------------------- #
def record_save(instance, kind, origin=None):
    """Record one model save into the audit trail.

    On the first tracked write of a traced request this flushes the pending
    :class:`ActionTrace` draft — inside the same transaction as the business
    write — so the audit row and the business row commit (or roll back)
    together. A failed flush or :class:`SaveLog` insert raises on purpose: the
    audit record must never silently diverge from the data.

    Safe to call for every save: it is a no-op when tracking is off or when the
    instance belongs to this app.
    """
    if not is_enabled():
        return
    meta = getattr(instance, "_meta", None)
    if meta is None or meta.app_label == "app_audit":
        return
    # Proxy models have no table of their own: record them under their concrete
    # model so one record's history is not split across proxy names.
    concrete = (meta.concrete_model or instance.__class__)._meta

    from .models import SaveLog
    from .reasons import reason_text
    from .serialization import serialize_instance

    trace = _current_trace.get()
    if trace is None:
        draft = _pending_draft.get()
        if draft is not None:
            trace = _flush_draft(draft)
    role = _current_role.get()
    reason = _current_reason.get()
    SaveLog.objects.create(
        trace=trace,
        actor=getattr(trace, "actor", None) if trace is not None else None,
        app_label=concrete.app_label,
        model=concrete.model_name,
        object_id=str(instance.pk),
        object_repr=str(instance)[:255],
        kind=kind,
        new_shape=serialize_instance(instance),
        is_derived=role is not None,
        role=role or "",
        reason_code=reason or "",
        reason_text=reason_text(reason),
        origin=origin or _current_origin.get(),
    )


def record_hard_delete(instance, *, actor=None, reason_text="", using=None):
    """Record one physically deleted row in the audit trail (always writes).

    Unlike :func:`record_save` this is **unconditional** — hard-delete rows are
    the sole persistent record of an irreversible deletion, so they are written
    even when tracking is disabled — and fail-loud: callers run it inside the
    delete transaction, so a failure rolls the delete back. The row's
    pre-delete shape is stored under the concrete model label (proxy models
    join the same history as their creates/updates). Reuses the request's
    active trace / pending draft (one ``ActionTrace`` per request); shell
    deletes get ``trace=None, actor=None`` unless an actor is passed.
    """
    meta = getattr(instance, "_meta", None)
    if meta is None or meta.app_label == "app_audit":
        return
    concrete = (meta.concrete_model or instance.__class__)._meta

    from .models import SaveKind, SaveLog
    from .serialization import serialize_instance

    trace = _current_trace.get()
    if trace is None:
        draft = _pending_draft.get()
        if draft is not None:
            trace = _flush_draft(draft)
    if actor is None and trace is not None:
        actor = getattr(trace, "actor", None)
    manager = SaveLog.objects.using(using) if using else SaveLog.objects
    manager.create(
        trace=trace,
        actor=actor,
        app_label=concrete.app_label,
        model=concrete.model_name,
        object_id=str(instance.pk),
        object_repr=str(instance)[:255],
        kind=SaveKind.HARD_DELETE,
        new_shape=serialize_instance(instance),
        is_derived=False,
        role="",
        reason_code="",
        reason_text=reason_text or "",
        origin=_current_origin.get(),
    )
