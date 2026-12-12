"""Entity file upload / download views.

Files (images, pdf, txt, …) attach to a person or project, carry a title and a
date, are displayed on the entity detail page and can be downloaded.
"""

from datetime import date

from django.contrib import messages
from django.http import FileResponse
from django.shortcuts import redirect
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.uploads import validate_uploaded_file
from apps.app_entity.models import EntityFile
from farm.shortcuts import get_object_or_404


class EntityFileUploadView(View):
    """Attach a new file to an entity."""

    def post(self, request, *args, **kwargs):
        """Validate and save the uploaded file against the entity."""
        from apps.app_entity.models import Entity

        entity = get_object_or_404(
            Entity,
            pk=kwargs["pk"],
            error_message=_("Entity not found or has been deleted."),
        )

        title = request.POST.get("title", "").strip()
        date_str = request.POST.get("date", "")
        uploaded = request.FILES.get("file")

        error = validate_uploaded_file(uploaded)
        if not title:
            error = _("A title is required.")
        if error:
            logger.warning(
                f"Entity file upload rejected | entity_pk={entity.pk} | "
                f"user={request.user.username} | error={error}"
            )
            messages.error(request, error)
            return redirect("entity_detail", pk=entity.pk)

        file_date = parse_date(date_str) if date_str else date.today()
        if file_date is None:
            file_date = date.today()

        entity_file = EntityFile(
            entity=entity,
            title=title,
            date=file_date,
            file=uploaded,
            officer=request.user if request.user.is_authenticated else None,
        )
        entity_file.save()
        audit_logger.info(
            f"entity_file_uploaded | EntityFile:{entity_file.pk} | "
            f"user={request.user.username} | entity={entity.pk} | "
            f"title={title} | file={uploaded.name}"
        )
        messages.success(request, _("File uploaded successfully."))
        return redirect("entity_detail", pk=entity.pk)


class EntityFileDownloadView(View):
    """Serve an entity file inline (images) or as a download."""

    def get(self, request, *args, **kwargs):
        """Return the file; ``?download=1`` forces an attachment."""
        entity_file = get_object_or_404(
            EntityFile,
            pk=kwargs["pk"],
            error_message=_("File not found or has been deleted."),
        )
        as_attachment = request.GET.get("download") == "1"
        response = FileResponse(
            entity_file.file.open("rb"),
            as_attachment=as_attachment,
            filename=entity_file.file.name.split("/")[-1],
        )
        return response
