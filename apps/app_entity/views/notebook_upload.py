"""Upload one entity's scoped Markdown export to its NotebookLM notebook."""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.entity_scope import EntityScopeError
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.management.commands.export_markdown import (
    build_markdown_document,
)
from apps.app_base.notebooklm import entity_display_name, upload_entity_markdown
from apps.app_base.notebooklm_client import SyncError, validate_export
from apps.app_entity.models import Entity
from farm.shortcuts import get_object_or_404


class EntityNotebookUploadView(View):
    """Build the entity-scoped Markdown export and upload it as a new source."""

    def post(self, request, *args, **kwargs):
        entity = get_object_or_404(
            Entity,
            pk=kwargs["pk"],
            error_message=_("Entity not found or has been deleted."),
        )
        if not entity.notebook_uid:
            messages.error(
                request,
                _(
                    "This entity has no NotebookLM notebook UID configured. "
                    "Add one in the entity edit form first."
                ),
            )
            return redirect("entity_detail", pk=entity.pk)

        try:
            document = build_markdown_document(entity_id=entity.pk)
            data = document.encode("utf-8")
            info = validate_export(data)
            display_name = entity_display_name(entity)
            source = upload_entity_markdown(entity, data, display_name)
        except (EntityScopeError, SyncError) as exc:
            logger.error(
                f"entity_notebook_upload_failed | entity_id={entity.id} | "
                f"user={request.user.username} | error={exc}"
            )
            audit_logger.error(
                f"entity_notebook_upload_failed | Entity:{entity.id} | "
                f"user={request.user.username} | error={exc}"
            )
            messages.error(
                request,
                _("NotebookLM upload failed: %(error)s") % {"error": str(exc)},
            )
            return redirect("entity_detail", pk=entity.pk)

        source_name = source.get("name") or source.get("displayName") or display_name
        logger.info(
            f"entity_notebook_uploaded | entity_id={entity.id} | "
            f"user={request.user.username} | source={source_name} | "
            f"bytes={info['bytes']} | words={info['words']}"
        )
        audit_logger.info(
            f"entity_notebook_uploaded | Entity:{entity.id} | "
            f"user={request.user.username} | source={source_name} | "
            f"bytes={info['bytes']} | words={info['words']}"
        )
        messages.success(
            request,
            _(
                "Uploaded to NotebookLM as “%(title)s”. Processing may take a "
                "few minutes; delete any previous dated source in the "
                "NotebookLM UI (the API cannot delete sources yet)."
            )
            % {"title": source.get("displayName") or display_name},
        )
        return redirect("entity_detail", pk=entity.pk)
