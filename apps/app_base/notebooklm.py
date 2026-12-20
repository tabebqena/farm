"""Django-side NotebookLM upload helper.

The pure HTTP/OAuth client lives in :mod:`apps.app_base.notebooklm_client` so
the host sync script can import the same code without Django. This module
resolves web credentials from the environment and uploads an entity's scoped
Markdown export to the notebook stored on its ``notebook_uid`` field.
"""

from __future__ import annotations

import os
import time

from django.utils import timezone

from .notebooklm_client import (
    NotebookLMClient,
    PollTimeout,
    TokenManager,
    UrllibTransport,
    notebook_resource,
    poll_source,
    token_data_from_env,
)

DEFAULT_WEB_POLL_TIMEOUT_SECONDS = 60.0


def _format_range_time(value) -> str:
    from datetime import timezone as dt_timezone

    if value is None:
        return "—"
    if timezone.is_naive(value):
        value = timezone.make_aware(value, dt_timezone.utc)
    value = value.astimezone(dt_timezone.utc)
    return value.strftime("%Y-%m-%d %H:%M UTC")


def entity_display_name(
    entity,
    now=None,
    *,
    mode: str = "base",
    exported_from=None,
    exported_through=None,
) -> str:
    """A NotebookLM source title encoding base/delta mode and its range."""
    name = (entity.name or f"Entity #{entity.pk}").strip()
    if now is not None:
        stamp = now.strftime("%Y-%m-%d %H:%M")
        return f"Farm database — {name} (#{entity.pk}) — {stamp}"
    if mode == "delta":
        return (
            f"Farm database — {name} (#{entity.pk}) — DELTA — "
            f"{_format_range_time(exported_from)} → "
            f"{_format_range_time(exported_through)}"
        )
    return (
        f"Farm database — {name} (#{entity.pk}) — BASE — through "
        f"{_format_range_time(exported_through)}"
    )


def web_poll_timeout_seconds() -> float:
    raw = os.environ.get("FARM_NOTEBOOKLM_POLL_TIMEOUT_SECONDS", "")
    if not raw:
        return DEFAULT_WEB_POLL_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_WEB_POLL_TIMEOUT_SECONDS
    return max(0.0, value)


def upload_entity_markdown(
    entity,
    data: bytes,
    display_name: str,
    *,
    poll_timeout: float | None = None,
) -> dict:
    """Upload *data* as a new source and wait (bounded) for ``ACTIVE``.

    Raises ``apps.app_base.notebooklm_client.SyncError`` subclasses on missing
    configuration, auth failure, API errors or a ``FAILED`` source. A source
    still processing at the timeout is returned as-is so the caller can avoid
    marking the range until it is active.
    """
    notebook = notebook_resource(entity.notebook_uid)
    token_data = token_data_from_env()
    transport = UrllibTransport()
    client = NotebookLMClient(
        TokenManager(token_data, transport),
        transport,
        project_id=token_data.get("project_id"),
    )
    source = client.upload_file(notebook, display_name, data)
    if source.get("state") == "ACTIVE" or not source.get("name"):
        return source
    timeout = (
        web_poll_timeout_seconds() if poll_timeout is None else max(0.0, poll_timeout)
    )
    if timeout <= 0:
        return source
    try:
        return poll_source(
            client,
            source["name"],
            timeout,
            sleep=time.sleep,
            monotonic=time.monotonic,
            initial=1.0,
            maximum=10.0,
        )
    except PollTimeout:
        return source
