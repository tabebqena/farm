"""Upload one entity's scoped Markdown export to its NotebookLM notebook."""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.entity_scope import EntityScopeError
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.management.commands.export_markdown import (
    build_markdown_export,
)
from apps.app_base.notebooklm import entity_display_name, upload_entity_markdown
from apps.app_base.notebooklm_client import SyncError, validate_export
from apps.app_entity.models import Entity
from farm.shortcuts import get_object_or_404


class EntityNotebookUploadView(View):
    """Build the entity-scoped Markdown export and upload it as a new source.

    The first upload (or an explicit ``full=1`` request) is a base export.
    Later uploads are change-time deltas from the saved watermark; the range
    is advanced only after the new NotebookLM source reaches ``ACTIVE``.
    """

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

        state = entity.get_notebook_export_state()
        full_upload = request.POST.get("full") in {"1", "true", "on"}
        since = None
        if (
            not full_upload
            and state is not None
            and state.exported_through is not None
        ):
            since = state.exported_through
        until = timezone.now()
        try:
            export = build_markdown_export(
                entity_id=entity.pk,
                since=since,
                until=until,
            )
            if export.is_delta and export.changed_rows == 0:
                messages.info(
                    request,
                    _(
                        "No new changes since the last NotebookLM export "
                        "(%(through)s UTC); nothing was uploaded."
                    )
                    % {"through": since.strftime("%Y-%m-%d %H:%M")},
                )
                return redirect("entity_detail", pk=entity.pk)
            data = export.document.encode("utf-8")
            info = validate_export(data)
            display_name = entity_display_name(
                entity,
                mode="delta" if export.is_delta else "base",
                exported_from=since,
                exported_through=until,
            )
            source = upload_entity_markdown(entity, data, display_name)
        except (EntityScopeError, SyncError, ValueError) as exc:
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

        source_active = source.get("state") == "ACTIVE"
        if source_active:
            entity.record_notebook_export_range(
                exported_from=since,
                exported_through=until,
                source_name=source.get("name") or "",
            )

        source_name = (
            source.get("name") or source.get("displayName") or display_name
        )
        mode = "delta" if export.is_delta else "base"
        logger.info(
            f"entity_notebook_uploaded | entity_id={entity.id} | "
            f"user={request.user.username} | mode={mode} | "
            f"changed_rows={export.changed_rows} | source={source_name} | "
            f"bytes={info['bytes']} | words={info['words']} | "
            f"range_marked={source_active}"
        )
        audit_logger.info(
            f"entity_notebook_uploaded | Entity:{entity.id} | "
            f"user={request.user.username} | mode={mode} | "
            f"changed_rows={export.changed_rows} | source={source_name} | "
            f"bytes={info['bytes']} | words={info['words']} | "
            f"range_marked={source_active}"
        )
        if source_active:
            messages.success(
                request,
                _(
                    "Uploaded %(mode)s export to NotebookLM as “%(title)s” and "
                    "saved the exported range through %(through)s UTC."
                )
                % {
                    "mode": mode.upper(),
                    "title": source.get("displayName") or display_name,
                    "through": until.strftime("%Y-%m-%d %H:%M"),
                },
            )
        else:
            messages.warning(
                request,
                _(
                    "Uploaded %(mode)s export to NotebookLM as “%(title)s”. "
                    "The source is still processing, so the saved export range "
                    "was not advanced; run the sync or upload again later."
                )
                % {
                    "mode": mode.upper(),
                    "title": source.get("displayName") or display_name,
                },
            )
        return redirect("entity_detail", pk=entity.pk)
