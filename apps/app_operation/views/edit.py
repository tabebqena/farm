"""Operation editing view.

:class:`OperationUpdateView` allows editing a not-yet-finalized operation's
editable fields.
"""

from datetime import datetime

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, build_error_details, logger
from farm.shortcuts import get_object_or_404
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.proxies import PROXY_MAP


class OperationUpdateView(View):
    """Update non-financial fields of an operation."""

    def _setup(self, pk):
        """Load + guard the operation. Returns ``(operation, response)``."""
        logger.debug(
            f"Fetching operation for update | operation_pk={pk} | "
            f"user={self.request.user.username}"
        )
        operation = get_object_or_404(
            Operation,
            pk=pk,
            error_message="Operation not found or has been deleted."
        )
        operation = Operation.objects.cast(operation)
        logger.debug(
            f"Operation loaded | operation_id={operation.pk} | "
            f"operation_type={operation.operation_type} | is_reversed={operation.is_reversed}"
        )

        # Financial Protection: Do not allow editing reversed operations
        if operation.is_reversed:
            error_msg = "Cannot edit a reversed operation."
            logger.warning(f"{error_msg} | operation_id={operation.pk}")
            audit_logger.info(
                f"operation_update_attempt_on_reversed | Operation:{operation.pk} | "
                f"user={self.request.user.username} | reason=operation_already_reversed"
            )
            messages.error(self.request, error_msg)
            return None, redirect("operation_detail_view", pk=operation.pk)

        return operation, None

    def _context(self, operation):
        # Date bounds for the input: the earliest writable date across both
        # party entities (floor/lock); model validation re-checks on save.
        earliest = None
        for entity in (operation.source, operation.destination):
            candidate = entity.earliest_writable_date if entity else None
            if candidate is not None and (earliest is None or candidate > earliest):
                earliest = candidate
        return {
            "operation": operation,
            "config": PROXY_MAP.get(operation.operation_type),
            "is_update": True,
            "date_min": earliest,
            "date_max": None,
        }

    def get(self, request, *args, **kwargs):
        """Render the operation edit form."""
        operation, response = self._setup(kwargs["pk"])
        if response is not None:
            return response
        assert operation is not None

        return render(
            request,
            "app_operation/generic_edit_form.html",
            self._context(operation),
        )

    def post(self, request, *args, **kwargs):
        """Update the operation's non-financial fields from the form."""
        operation, response = self._setup(kwargs["pk"])
        if response is not None:
            return response
        assert operation is not None

        logger.debug(
            f"Processing operation update | operation_pk={operation.pk} | "
            f"user={request.user.username}"
        )
        try:
            with db_transaction.atomic():
                # Strictly only update non-financial fields
                old_description = operation.description
                old_date = operation.date

                new_description = request.POST.get("description", "")
                new_date = None
                date_str = request.POST.get("date")
                if date_str:
                    try:
                        new_date = datetime.strptime(date_str, "%Y-%m-%d").date()
                    except ValueError:
                        raise ValidationError(_("Invalid date format."))
                operation.update_metadata(description=new_description, date=new_date)

                logger.debug(
                    f"Operation updated | operation_id={operation.pk} | "
                    f"old_description={old_description} | "
                    f"new_description={operation.description} | "
                    f"old_date={old_date} | new_date={operation.date}"
                )
                audit_logger.info(
                    f"operation_updated | Operation:{operation.pk} | "
                    f"user={request.user.username} | "
                    f"operation_type={operation.operation_type} | "
                    f"description_changed={old_description != operation.description} | "
                    f"date_changed={old_date != operation.date}"
                )

            messages.success(request, _("Update saved successfully."))
            return redirect("operation_detail_view", pk=operation.pk)
        except Exception as e:
            error_details = build_error_details(
                e, extra={"operation_id": operation.pk}
            )
            logger.error(
                f"Operation update failed | exception_type={error_details['exception_type']} | "
                f"error_message={error_details['error_message']} | "
                f"operation_id={operation.pk}"
            )
            audit_logger.error(
                f"operation_update_failed | Operation:{operation.pk} | "
                f"user={request.user.username} | error={error_details}"
            )
            error_text = (
                " ".join(e.messages) if isinstance(e, ValidationError) else str(e)
            )
            messages.error(request, _("Update Error: %(error)s") % {"error": error_text})

        return render(
            request,
            "app_operation/generic_edit_form.html",
            self._context(operation),
        )
