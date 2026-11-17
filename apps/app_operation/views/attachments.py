"""Operation attachment upload / download views.

Documents and images (invoice scans, receipts, contracts, …) attach to an
operation (purchase, sale, expense, …), are displayed on the operation detail
page and can be downloaded.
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
from apps.app_operation.models.attachments import OperationAttachment
from apps.app_operation.models.operation import Operation
from farm.shortcuts import get_object_or_404


class OperationAttachmentUploadView(View):
    """Attach a new file to an operation."""

    def post(self, request, *args, **kwargs):
        """Validate and save the uploaded file against the operation."""
        operation = get_object_or_404(
            Operation,
            pk=kwargs["pk"],
            error_message="Operation not found or has been deleted.",
        )

        title = request.POST.get("title", "").strip()
        date_str = request.POST.get("date", "")
        uploaded = request.FILES.get("file")

        error = validate_uploaded_file(uploaded)
        if error:
            logger.warning(
                f"Operation attachment upload rejected | operation_id={operation.pk} | "
                f"user={request.user.username} | error={error}"
            )
            messages.error(request, error)
            return redirect("operation_detail_view", pk=operation.pk)

        file_date = parse_date(date_str) if date_str else date.today()
        if file_date is None:
            file_date = date.today()

        attachment = OperationAttachment(
            operation=operation,
            title=title,
            date=file_date,
            file=uploaded,
            officer=request.user if request.user.is_authenticated else None,
        )
        attachment.save()
        audit_logger.info(
            f"operation_attachment_uploaded | OperationAttachment:{attachment.pk} | "
            f"user={request.user.username} | operation={operation.pk} | "
            f"title={title or ''} | file={uploaded.name}"
        )
        messages.success(request, _("File attached successfully."))
        return redirect("operation_detail_view", pk=operation.pk)


class OperationAttachmentDownloadView(View):
    """Serve an operation attachment inline (images) or as a download."""

    def get(self, request, *args, **kwargs):
        """Return the file; ``?download=1`` forces an attachment."""
        attachment = get_object_or_404(
            OperationAttachment,
            pk=kwargs["pk"],
            error_message="File not found or has been deleted.",
        )
        as_attachment = request.GET.get("download") == "1"
        response = FileResponse(
            attachment.file.open("rb"),
            as_attachment=as_attachment,
            filename=attachment.file.name.split("/")[-1],
        )
        return response
