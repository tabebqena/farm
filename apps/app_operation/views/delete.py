"""Operation hard-delete view.

:class:`OperationHardDeleteView` lets the creating officer permanently remove
their own operation within the configured grace window (see
``settings.OPERATION_DELETE_GRACE_HOURS`` and
:meth:`apps.app_operation.models.operation.Operation.hard_delete`).

``GET`` renders a confirm page listing every row the shared delete plan will
remove (enforcing the same staff/creator/window eligibility as ``POST``);
``POST`` re-runs the full plan and deletes only if it still passes.
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_operation.models.operation import Operation
from farm.shortcuts import get_object_or_404


class OperationHardDeleteView(View):
    """Hard-delete an operation inside the grace window (undo a fresh mistake)."""

    def _get_operation(self, kwargs):
        operation = get_object_or_404(
            Operation,
            pk=kwargs["pk"],
            error_message="Operation not found or has been deleted.",
        )
        return Operation.objects.cast(operation)

    def get(self, request, *args, **kwargs):
        """Confirm page: eligibility first, then the full deletion preview."""
        operation = self._get_operation(kwargs)
        eligibility = operation._hard_delete_eligibility_error(request.user)
        if eligibility:
            # Non-eligible users never see the preview/confirm page.
            return render(
                request,
                "app_operation/operation_hard_delete_confirm.html",
                {
                    "operation": operation,
                    "preview": None,
                    "eligibility_error": eligibility,
                    "blockers": [],
                    "can_delete": False,
                },
            )
        preview = operation.hard_delete_preview(officer=request.user)
        return render(
            request,
            "app_operation/operation_hard_delete_confirm.html",
            {
                "operation": operation,
                "preview": preview,
                "eligibility_error": None,
                "blockers": preview["blockers"],
                "can_delete": not preview["blockers"],
            },
        )

    def post(self, request, *args, **kwargs):
        """Attempt the hard delete and redirect accordingly."""
        operation = get_object_or_404(
            Operation,
            pk=kwargs["pk"],
            error_message="Operation not found or has been deleted.",
        )
        operation = Operation.objects.cast(operation)

        reason = request.POST.get("reason", "").strip()
        target = operation.url_entity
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
