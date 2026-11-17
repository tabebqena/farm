"""Operation hard-delete view.

:class:`OperationHardDeleteView` lets the creating officer permanently remove
their own operation within the configured grace window (see
``settings.OPERATION_DELETE_GRACE_HOURS`` and
:meth:`apps.app_operation.models.operation.Operation.hard_delete`).
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_operation.models.operation import Operation
from farm.shortcuts import get_object_or_404


class OperationHardDeleteView(View):
    """Hard-delete an operation inside the grace window (undo a fresh mistake)."""

    def post(self, request, *args, **kwargs):
        """Attempt the hard delete and redirect accordingly."""
        operation = get_object_or_404(
            Operation,
            pk=kwargs["pk"],
            error_message="Operation not found or has been deleted.",
        )
        operation = Operation.objects.cast(operation)

        reason = request.POST.get("reason", "").strip()
        target = operation.period_entity
        redirect_url = (
            "entity_detail" if target is not None else "entity_list"
        )
        redirect_kwargs = {"pk": target.pk} if target is not None else {}

        try:
            operation.hard_delete(officer=request.user, reason=reason)
        except ValidationError as exc:
            error_text = (
                " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            )
            logger.warning(
                f"Operation hard delete rejected | operation_id={operation.pk} | "
                f"user={request.user.username} | error={error_text}"
            )
            audit_logger.info(
                f"operation_hard_delete_rejected | Operation:{operation.pk} | "
                f"user={request.user.username} | error={error_text}"
            )
            messages.error(request, error_text)
            return redirect("operation_detail_view", pk=operation.pk)

        logger.info(
            f"Operation hard deleted | operation_id={operation.pk} | "
            f"user={request.user.username}"
        )
        messages.success(request, _("Operation deleted."))
        return redirect(redirect_url, **redirect_kwargs)
