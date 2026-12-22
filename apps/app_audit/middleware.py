"""Request trace handling: lightweight request context + capped file log.

The old database ``ActionTrace`` table is frozen for legacy inspection. New
requests are logged as JSON lines into a size-capped rotating file, while a
lightweight request context (request id + actor) is bound for the DB audit
runtime so every :class:`~apps.app_audit.models.DB_Event` written during the
request carries the same correlation id.
"""

import json
import os
import threading
import time
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from . import context as provenance

_WRITE_LOCK = threading.Lock()
_AUTH_PREFIXES = ("/auth/", "/login", "/logout", "/admin/login")


def is_auth_path(path: str) -> bool:
    path = path or ""
    lowered = path.lower()
    if any(lowered.startswith(prefix) for prefix in _AUTH_PREFIXES):
        return True
    return any(token in lowered for token in ("/login", "/logout", "/password"))


def request_trace_path() -> Path:
    configured = getattr(settings, "FARM_REQUEST_TRACE_PATH", None)
    if configured:
        return Path(configured)
    base = Path(getattr(settings, "LOGS_DIR", Path(settings.BASE_DIR) / "logs"))
    return base / "request_traces.jsonl"


def _rotate_if_needed(path: Path, incoming_size: int, max_bytes: int, backups: int):
    if not path.exists():
        return
    max_bytes = max(1, int(max_bytes))
    if path.stat().st_size + incoming_size <= max_bytes:
        return
    if backups <= 0:
        path.unlink(missing_ok=True)
        return
    for index in range(backups - 1, 0, -1):
        src = path.with_name(f"{path.name}.{index}")
        dst = path.with_name(f"{path.name}.{index + 1}")
        if src.exists():
            try:
                src.replace(dst)
            except OSError:
                pass
    try:
        path.replace(path.with_name(f"{path.name}.1"))
    except OSError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def append_request_trace(record: dict) -> None:
    """Append one JSON line under a size cap, keeping rotated backups."""
    if not getattr(settings, "FARM_REQUEST_TRACE_ENABLED", True):
        return
    path = request_trace_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, sort_keys=True, default=str) + "\n").encode("utf-8")
    max_bytes = int(
        getattr(settings, "FARM_REQUEST_TRACE_MAX_BYTES", 10 * 1024 * 1024)
    )
    backups = int(getattr(settings, "FARM_REQUEST_TRACE_BACKUPS", 5))
    try:
        with _WRITE_LOCK:
            _rotate_if_needed(path, len(line), max_bytes, backups)
            with open(path, "ab") as handle:
                handle.write(line)
    except Exception:
        # Request tracing is an audit aid and must never break a request.
        return


class RequestTraceFileMiddleware:
    """Bind a request id for DB events and log successful non-auth requests."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        ctx = provenance.start_request(request)
        token = provenance.set_request(ctx)
        started = time.monotonic()
        try:
            response = self.get_response(request)
            status = getattr(response, "status_code", 500)
            if (
                200 <= status < 400
                and not is_auth_path(getattr(request, "path", ""))
            ):
                actor_id = ctx.get("actor_id")
                actor_name = ""
                try:
                    user = getattr(request, "user", None)
                    if user is not None and getattr(user, "is_authenticated", False):
                        actor_name = getattr(user, "username", "") or ""
                except Exception:
                    actor_name = ""
                append_request_trace(
                    {
                        "request_id": ctx["request_id"],
                        "created_at": timezone.now().isoformat(),
                        "actor_id": actor_id,
                        "actor": actor_name,
                        "method": ctx["method"],
                        "path": ctx["path"],
                        "action": ctx["action"],
                        "view_kwargs": ctx["view_kwargs"],
                        "status": status,
                        "duration_ms": max(
                            0, int((time.monotonic() - started) * 1000)
                        ),
                        "ip": ctx.get("ip"),
                        "content_type": ctx.get("content_type", ""),
                        "payload": ctx.get("payload", {}),
                    }
                )
            return response
        finally:
            provenance.reset_request(token)


# Backward-compatible name for imports/tests; no DB trace table writes occur.
ActionTraceMiddleware = RequestTraceFileMiddleware


__all__ = [
    "RequestTraceFileMiddleware",
    "ActionTraceMiddleware",
    "append_request_trace",
    "is_auth_path",
    "request_trace_path",
]
