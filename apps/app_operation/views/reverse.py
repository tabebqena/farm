"""Operation reversal view.

:class:`OperationReverseView` reverses an operation through the shared reversal
service, guarding against invalid reversal states.
"""

from datetime import datetime

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.dates import BUSINESS_TZ, business_today
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.reversal import request_reversal, reversal_guard_error
from farm.shortcuts import get_object_or_404
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.proxies import PROXY_MAP


def _reversal_datetime_for_day(day):
    """Combine a selected business day with the current time of day.

    Today keeps the exact current timestamp; other days reuse the current
    Cairo wall-clock time so a selected date never silently becomes midnight
    before an earlier same-day original time.
    """
    now = timezone.now()
    if day == business_today():
        return now
    local_now = now.astimezone(BUSINESS_TZ)
    return datetime.combine(day, local_now.time(), tzinfo=BUSINESS_TZ)


class OperationReverseView(View):
    """Reverse a financial operation (critical audit operation)."""

    def get(self, request, *args, **kwargs):
        """Show the operation reversal confirmation (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Reverse the operation (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def _handle(self, request, *args, **kwargs):
        """Guard and perform (or confirm) an operation reversal."""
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
        logger.debug(
            f"Operation loaded | operation_id={operation.pk} | "
            f"operation_type={operation.operation_type} | "
            f"is_reversed={operation.is_reversed} | is_reversal={operation.is_reversal}"
        )

        # Safety checks for reversibility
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
            logger.error(
                f"{error_msg} | operation_type={operation.operation_type}"
            )
            audit_logger.info(
                f"reversal_attempt_unsupported_type | Operation:{operation.pk} | "
                f"user={request.user.username} | operation_type={operation.operation_type}"
            )
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        officer = request.user
        reversal_date_value = ""
        reversal_datetime = None
        invalid_reversal_date = False

        if request.method == "POST":
            reversal_date_value = request.POST.get("reversal_date", "").strip()
            if reversal_date_value:
                selected_day = parse_date(reversal_date_value)
                if selected_day is None:
                    messages.error(request, _("Enter a valid reversal date."))
                    invalid_reversal_date = True
                else:
                    reversal_datetime = _reversal_datetime_for_day(selected_day)

            if not invalid_reversal_date:
                logger.debug(
                    f"Processing operation reversal | operation_id={operation.pk} | "
                    f"operation_type={operation.operation_type} | officer={officer.username}"
                )
                response = request_reversal(
                    request,
                    operation,
                    record_type="operation",
                    reverse_call=lambda officer, reason: operation.reverse(
                        reason=reason,
                        officer=officer,
                        date=reversal_datetime,
                    ),
                    audit_success=lambda request, obj, reason, reversal: (
                        f"operation_reversed | Operation:{obj.pk} | "
                        f"user={request.user.username} | operation_type={obj.operation_type} | "
                        f"label={obj.label} | reason={reason} | officer={request.user.username}"
                    ),
                    audit_failure=lambda request, obj, error, error_details: (
                        f"operation_reversal_failed | Operation:{obj.pk} | "
                        f"user={request.user.username} | error={error_details}"
                    ),
                    success_message=lambda request, obj, reason: (
                        f"Successfully reversed {obj.label} #{obj.pk}"
                    ),
                    error_message=lambda error: f"Reversal failed: {str(error)}",
                    redirect_to=lambda obj: redirect("operation_detail_view", pk=obj.pk),
                    missing_reason_audit=lambda request, obj: (
                        f"reversal_attempt_no_reason | Operation:{obj.pk} | "
                        f"user={request.user.username} | reason=missing_reversal_reason"
                    ),
                    error_details_extra=lambda obj: {
                        "operation_id": obj.pk,
                        "operation_type": obj.operation_type,
                    },
                )
                if response is not None:
                    return response

        context = {
            "operation": operation,
            "config": {"label": operation.label},
            "today": timezone.now(),
            "reversal_date_value": reversal_date_value,
        }
        return render(request, "app_operation/reverse_form.html", context)
