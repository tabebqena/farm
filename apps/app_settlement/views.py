"""Views for recording and reversing bad-debt write-offs.

:class:`RecordSettlementView` records an :class:`ObligationSettlement` against
a sale, a worker advance or a loan; :class:`ReverseSettlementView` reverses it through
the shared reversal orchestration.
"""

from django.conf import settings
from django.contrib import messages
from django.db import transaction as db_transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.reversal import request_reversal, reversal_guard_error
from apps.app_operation.models import Operation

from .forms import SettlementForm
from .models import (
    ObligationSettlement,
    SettlementKind,
    settlement_kind_for_operation,
)


def _remaining_collectible(operation, kind):
    """Collectible remainder of *operation* for the given write-off *kind*."""
    if kind == SettlementKind.SALE_BAD_DEBT_WRITE_OFF:
        return operation.amount_remaining_to_settle
    return operation.amount_remaining_to_repay


class RecordSettlementView(View):
    """Record a bad-debt write-off on a Sale, Worker Advance or Loan."""

    def _setup(self, pk):
        """Load + guard the operation. Returns ``(operation, kind, remaining, response)``."""
        operation = get_object_or_404(Operation, pk=pk)
        operation = Operation.objects.cast(operation)

        kind = settlement_kind_for_operation(operation)
        if kind is None:
            messages.warning(
                self.request,
                _("This operation type does not support bad-debt write-offs."),
            )
            return None, None, None, redirect("operation_detail_view", pk=pk)

        if operation.is_reversed or operation.is_reversal:
            messages.warning(
                self.request,
                _("Cannot write off a reversed or reversal operation."),
            )
            return None, None, None, redirect("operation_detail_view", pk=pk)

        remaining = _remaining_collectible(operation, kind)
        if remaining <= 0:
            messages.warning(
                self.request,
                _("There is no collectible amount left to write off."),
            )
            return None, None, None, redirect("operation_detail_view", pk=pk)

        return operation, kind, remaining, None

    def _render(self, request, operation, kind, form, remaining):
        """Render the write-off form with the shared context."""
        return render(
            request,
            "app_settlement/record_settlement.html",
            {
                "operation": operation,
                "settlement_kind": kind,
                "form": form,
                "remaining": remaining,
                "currency": getattr(settings, "CURRENCY_SYMBOL", "$"),
            },
        )

    def get(self, request, *args, **kwargs):
        """Render the write-off form."""
        pk = kwargs["pk"]
        operation, kind, remaining, response = self._setup(pk)
        if response is not None:
            return response
        assert operation is not None

        form = SettlementForm(
            initial={"date": timezone.now().date(), "amount": remaining}
        )
        return self._render(request, operation, kind, form, remaining)

    def post(self, request, *args, **kwargs):
        """Create the write-off from a valid form submission."""
        pk = kwargs["pk"]
        operation, kind, remaining, response = self._setup(pk)
        if response is not None:
            return response
        assert operation is not None

        form = SettlementForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Please correct the errors below."))
            return self._render(request, operation, kind, form, remaining)

        try:
            with db_transaction.atomic():
                settlement = ObligationSettlement(
                    operation=operation,
                    kind=kind,
                    amount=form.cleaned_data["amount"],
                    reason=form.cleaned_data["reason"],
                    date=form.cleaned_data["date"],
                    officer=request.user,
                )
                settlement.full_clean()
                settlement.save()
        except Exception as e:
            logger.exception("Bad-debt write-off creation failed")
            messages.error(request, _("Error: {}").format(str(e)))
            form = SettlementForm(request.POST)
            return self._render(request, operation, kind, form, remaining)

        audit_logger.info(
            f"settlement_created | ObligationSettlement:{settlement.pk} | "
            f"user={request.user.username} | operation={operation.pk} | "
            f"kind={kind} | amount={float(settlement.amount)}"
        )
        messages.success(
            request,
            _("Bad-debt write-off of %(amount)s recorded for operation #%(pk)s.")
            % {"amount": settlement.amount, "pk": operation.pk},
        )
        return redirect("operation_detail_view", pk=pk)


class ReverseSettlementView(View):
    """Reverse a bad-debt write-off."""

    def get(self, request, *args, **kwargs):
        """Show the reversal confirmation (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Reverse the write-off (delegates to ``_handle``)."""
        return self._handle(request, *args, **kwargs)

    def _handle(self, request, *args, **kwargs):
        """Guard and perform (or confirm) a write-off reversal."""
        settlement_id = kwargs["settlement_id"]
        settlement = get_object_or_404(ObligationSettlement, pk=settlement_id)
        operation = settlement.operation

        error_msg = reversal_guard_error(settlement, "settlement")
        if error_msg:
            logger.warning(f"{error_msg} | settlement_id={settlement.pk}")
            messages.warning(request, error_msg)
            return redirect("operation_detail_view", pk=operation.pk)

        officer = request.user

        if request.method == "POST":
            response = request_reversal(
                request,
                settlement,
                record_type="settlement",
                reverse_call=lambda officer, reason: settlement.reverse(
                    officer=officer,
                    date=timezone.now().date(),
                    reason=reason,
                ),
                audit_success=lambda request, obj, reason, reversal: (
                    f"settlement_reversed | ObligationSettlement:{obj.pk} | "
                    f"user={request.user.username} | kind={obj.kind} | "
                    f"amount={float(obj.amount)} | reason={reason} | "
                    f"officer={request.user.username}"
                ),
                audit_failure=lambda request, obj, error, error_details: (
                    f"settlement_reversal_failed | ObligationSettlement:{obj.pk} | "
                    f"user={request.user.username} | error={error_details}"
                ),
                success_message=lambda request, obj, reason: _(
                    "Bad-debt write-off reversed successfully."
                ),
                error_message=lambda error: _("Reversal failed: {}").format(
                    str(error)
                ),
                redirect_to=lambda obj: redirect(
                    "operation_detail_view", pk=obj.operation_id
                ),
                error_details_extra=lambda obj: {"settlement_id": obj.pk},
            )
            if response is not None:
                return response

        context = {
            "settlement": settlement,
            "operation": operation,
        }
        return render(
            request, "app_settlement/reverse_settlement.html", context
        )
