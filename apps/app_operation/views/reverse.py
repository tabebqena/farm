"""Operation reversal view.

:class:`OperationReverseView` reverses an operation through the shared reversal
service. Reversals always use the original operation's date; there is no
separate reversal form or user-selected date.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.reversal import reversal_guard_error
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.proxies import PROXY_MAP
from farm.shortcuts import get_object_or_404


class OperationReverseView(View):
    """Reverse a financial operation (critical audit operation)."""

    def get(self, request, *args, **kwargs):
        """Direct GET returns to the operation detail; there is no form page."""
        return redirect("operation_detail_view", pk=kwargs["pk"])

    def post(self, request, *args, **kwargs):
        """Reverse the operation directly from the Reverse button."""
        pk = kwargs["pk"]
        logger.debug(
            f"Fetching operation for reversal | operation_pk={pk} | "
            f"user={request.user.username}"
        )
        operation = get_object_or_404(
            Operation,
            pk=pk,
            error_message="Operation not found or has been deleted."
        )
        operation = Operation.objects.cast(operation)

        error_msg = reversal_guard_error(operation, "operation")
        if error_msg:
            if operation.is_reversed:
                action = "reversal_attempt_already_reversed"
                details = {"reason": "already_reversed"}
            else:
                action = "reversal_attempt_on_reversal"
                details = {"reason": "is_itself_reversal"}
            logger.warning(f"{error_msg} | operation_id={operation.pk}")
            audit_logger.info(
                f"{action} | Operation:{operation.pk} | "
                f"user={request.user.username} | {details}"
            )
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        config = PROXY_MAP.get(operation.operation_type)
        if not config:
            error_msg = "Unsupported operation type."
            logger.error(f"{error_msg} | operation_type={operation.operation_type}")
            audit_logger.info(
                f"reversal_attempt_unsupported_type | Operation:{operation.pk} | "
                f"user={request.user.username} | operation_type={operation.operation_type}"
            )
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        officer = request.user
        # The one-click button sends no reason; keep a standard audit reason.
        reason = (
            request.POST.get("reversal_reason", "").strip()
            or str(_("Reversed from operation detail"))
        )
        logger.debug(
            f"Processing operation reversal | operation_id={operation.pk} | "
            f"operation_type={operation.operation_type} | officer={officer.username}"
        )
        try:
            reversal = operation.reverse(
                reason=reason,
                officer=officer,
            )
            audit_logger.info(
                f"operation_reversed | Operation:{operation.pk} | "
                f"user={request.user.username} | operation_type={operation.operation_type} | "
                f"label={operation.label} | reason={reason} | "
                f"officer={request.user.username}"
            )
            messages.success(
                request, f"Successfully reversed {operation.label} #{operation.pk}"
            )
            return redirect("operation_detail_view", pk=operation.pk)
        except Exception as e:
            logger.exception("Operation reversal failed")
            audit_logger.error(
                f"operation_reversal_failed | Operation:{operation.pk} | "
                f"user={request.user.username} | error={e}"
            )
            messages.error(request, f"Reversal failed: {str(e)}")
            return redirect("operation_detail_view", pk=operation.pk)
