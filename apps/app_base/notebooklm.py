"""Django-side NotebookLM upload helper.

The pure HTTP/OAuth client lives in :mod:`apps.app_base.notebooklm_client` so
the host sync script can import the same code without Django. This module
resolves web credentials from the environment and uploads an entity's scoped
Markdown export to the notebook stored on its ``notebook_uid`` field.
"""

from __future__ import annotations

from django.utils import timezone

from .notebooklm_client import (
    NotebookLMClient,
    TokenManager,
    UrllibTransport,
    notebook_resource,
    token_data_from_env,
)


def entity_display_name(entity, now=None) -> str:
    """A dated NotebookLM source title for one entity's export."""
    now = now or timezone.localtime()
    name = (entity.name or f"Entity #{entity.pk}").strip()
    return f"Farm database — {name} (#{entity.pk}) — {now.strftime('%Y-%m-%d %H:%M')}"


def upload_entity_markdown(entity, data: bytes, display_name: str) -> dict:
    """Upload *data* as a new source to the entity's registered notebook.

    Raises ``apps.app_base.notebooklm_client.SyncError`` subclasses on missing
    configuration, auth failure or API errors.
    """
    notebook = notebook_resource(entity.notebook_uid)
    token_data = token_data_from_env()
    transport = UrllibTransport()
    client = NotebookLMClient(
        TokenManager(token_data, transport),
        transport,
        project_id=token_data.get("project_id"),
    )
    return client.upload_file(notebook, display_name, data)
