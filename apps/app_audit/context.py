"""Request-scoped DB audit runtime.

``BaseModel.save()`` calls :func:`record_save` for every tracked model write,
which appends a :class:`~apps.app_audit.models.DB_Event` row. Request metadata
comes from the lightweight request context set by the request-trace middleware
(request id, actor); management-command/shell writes outside a request still
record DB events with ``request_id=""`` and actor when supplied.

A surrounding :func:`derived` block tags writes as auto-created and records the
rule that produced them. Restore/snapshot code can use :func:`suppress_events`
to avoid generating audit rows while materialising historical state.
"""

import contextlib
import contextvars
import hashlib
import json
import logging
import uuid

from django.conf import settings
from django.urls import Resolver404, resolve

logger = logging.getLogger("farm")

_current_request = contextvars.ContextVar("audit_current_request", default=None)
_current_role = contextvars.ContextVar("audit_current_role", default=None)
_current_reason = contextvars.ContextVar("audit_current_reason", default=None)
_current_origin = contextvars.ContextVar("audit_current_origin", default="model")
_suppressed = contextvars.ContextVar("audit_suppressed", default=False)

_REDACTED_FIELDS = {"csrfmiddlewaretoken", "password", "password1", "password2"}


def is_enabled() -> bool:
    """Whether DB audit event tracking is switched on for this process."""
    return bool(getattr(settings, "FARM_TRACKING_ENABLED", True))


def new_request_id() -> str:
    return uuid.uuid4().hex


def current_request_context():
    return _current_request.get()


def current_request_id() -> str:
    ctx = _current_request.get()
    return ctx.get("request_id", "") if ctx else ""


def current_actor_id():
    ctx = _current_request.get()
    return ctx.get("actor_id") if ctx else None


def get_current_trace():
    """Compatibility helper: request context (formerly ActionTrace)."""
    return _current_request.get()


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def _resolve_view(request):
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


def start_request(request):
    """Build lightweight request context for *request* (no DB write)."""
    user = getattr(request, "user", None)
    actor_id = (
        user.pk
        if user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "pk", None)
        else None
    )
    action, view_kwargs = _resolve_view(request)
    return {
        "request_id": new_request_id(),
        "actor_id": actor_id,
        "method": request.method,
        "path": (request.path or "")[:512],
        "action": action,
        "view_kwargs": view_kwargs,
        "payload": sanitize_payload(request),
        "ip": _client_ip(request),
        "content_type": getattr(request, "content_type", "") or "",
    }


def start_trace(request):
    """Backward-compatible alias for :func:`start_request`."""
    if not is_enabled():
        return None
    return start_request(request)


def set_request(ctx):
    return _current_request.set(ctx)


def reset_request(token):
    _current_request.reset(token)


def set_trace(trace):
    """Compatibility alias for setting request context."""
    return _current_request.set(trace)


def reset_trace(token):
    _current_request.reset(token)


def set_request_id_for_tests(request_id):
    return _current_request.set({"request_id": request_id, "actor_id": None})


def set_root(*args, **kwargs):
    """No-op legacy hook (request traces live in the capped file log now)."""
    return None


def finish_trace(*args, **kwargs):
    """No-op legacy hook (request traces live in the capped file log now)."""
    return None


def set_draft(draft):
    return _current_request.set(draft)


def reset_draft(token):
    _current_request.reset(token)


@contextlib.contextmanager
def suppress_events():
    """Temporarily disable DB_Event inserts (snapshot/restore operations)."""
    token = _suppressed.set(True)
    try:
        yield
    finally:
        _suppressed.reset(token)


def events_suppressed() -> bool:
    return bool(_suppressed.get())


@contextlib.contextmanager
def derived(role, reason_code=None, origin="model"):
    """Mark every save performed inside this block as auto-created."""
    role_token = _current_role.set(role)
    reason_token = _current_reason.set(reason_code)
    origin_token = _current_origin.set(origin)
    try:
        yield
    finally:
        _current_role.reset(role_token)
        _current_reason.reset(reason_token)
        _current_origin.reset(origin_token)


def state_hash(state) -> str:
    canonical = json.dumps(state or {}, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _latest_revision():
    try:
        from .models import AuditRevision

        return AuditRevision.objects.order_by("-recorded_at", "-pk").first()
    except Exception:
        return None


def _current_actor_id():
    return current_actor_id()


def record_save(instance, kind, origin=None):
    """Append one DB_Event for a model save (create/update)."""
    if not is_enabled() or events_suppressed():
        return
    meta = getattr(instance, "_meta", None)
    if meta is None or meta.app_label in ("app_audit", "app_replay"):
        return
    concrete = (meta.concrete_model or instance.__class__)._meta

    from .models import DB_Event, DBEventAction
    from .reasons import reason_text
    from .serialization import serialize_instance

    if kind == DBEventAction.DELETE or kind == "hard_delete":
        record_hard_delete(instance, actor_id=_current_actor_id())
        return
    action = (
        DBEventAction.CREATE
        if kind == DBEventAction.CREATE
        else DBEventAction.UPDATE
    )
    role = _current_role.get()
    reason = _current_reason.get()
    new_state = serialize_instance(instance, truncate=False)
    DB_Event.objects.create(
        revision=_latest_revision(),
        request_id=current_request_id(),
        actor_id=_current_actor_id(),
        action=action,
        app_label=concrete.app_label,
        model=concrete.model_name,
        object_id=str(instance.pk),
        object_repr=str(instance)[:255],
        new_state=new_state,
        state_hash=state_hash(new_state),
        is_derived=role is not None,
        role=role or "",
        reason_code=reason or "",
        reason_text=reason_text(reason),
        origin=origin or _current_origin.get(),
    )


def record_hard_delete(
    instance, *, actor=None, actor_id=None, reason_text="", using=None
):
    """Append a delete DB_Event with the removed row's pre-delete state."""
    if events_suppressed():
        return
    meta = getattr(instance, "_meta", None)
    if meta is None or meta.app_label in ("app_audit", "app_replay"):
        return
    concrete = (meta.concrete_model or instance.__class__)._meta

    from .models import DB_Event, DBEventAction
    from .serialization import serialize_instance

    if actor is None and actor_id is None:
        actor_id = getattr(actor, "pk", None) or _current_actor_id()
    elif actor_id is None and actor is not None:
        actor_id = getattr(actor, "pk", None)
    old_state = serialize_instance(instance, truncate=False)
    manager = DB_Event.objects.using(using) if using else DB_Event.objects
    manager.create(
        revision=_latest_revision(),
        request_id=current_request_id(),
        actor_id=actor_id,
        action=DBEventAction.DELETE,
        app_label=concrete.app_label,
        model=concrete.model_name,
        object_id=str(instance.pk),
        object_repr=str(instance)[:255],
        new_state={},
        old_state=old_state,
        state_hash=state_hash(old_state),
        is_derived=False,
        role="",
        reason_code="",
        reason_text=reason_text or "",
        origin=_current_origin.get(),
    )
