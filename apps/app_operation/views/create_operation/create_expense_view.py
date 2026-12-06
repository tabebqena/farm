"""Expense-operation create view.

:class:`ExpenseCreateView` creates an :class:`ExpenseOperation` from a formset
of line items (a description, a category and an amount per line); the
operation amount is the sum of the lines and at least one line is required.
"""

from decimal import Decimal

from django.utils.translation import gettext as _

from apps.app_operation.forms import (
    EXPENSE_LINES_PREFIX,
    ExpenseLineFormSet,
    normalize_expense_lines_data,
)
from apps.app_operation.models.expense_line import ExpenseLine
from apps.app_operation.models.proxies import ExpenseOperation

from .base import OperationCreateView


class ExpenseCreateView(OperationCreateView):
    """Create an expense operation with one or more line items."""

    proxy_cls = ExpenseOperation
    formset_error_message = _("Please check the expense lines for errors.")

    def _make_formset(self, data=None, instance=None, as_of=None):
        if data is not None:
            data = normalize_expense_lines_data(data)
        return ExpenseLineFormSet(
            data,
            queryset=ExpenseLine.objects.none(),
            project=self.project,
            prefix=EXPENSE_LINES_PREFIX,
        )

    def _compute_amount(self, formset, raw_amount):
        if formset is None:
            return Decimal(raw_amount or "0")
        return sum(
            (
                form.cleaned_data["amount"]
                for form in formset
                if form.cleaned_data and not form.cleaned_data.get("DELETE")
            ),
            Decimal("0.00"),
        )

    def _validate_formset(
        self,
        request,
        formset,
        *,
        date,
        description,
        selected_category_id,
    ):
        error_response = super()._validate_formset(
            request,
            formset,
            date=date,
            description=description,
            selected_category_id=selected_category_id,
        )
        if error_response:
            return error_response
        filled = [
            form
            for form in formset
            if form.cleaned_data and not form.cleaned_data.get("DELETE")
        ]
        if not filled:
            return self._render_with_errors(
                request,
                formset=formset,
                date=date,
                description=description,
                selected_category_id=selected_category_id,
                message=_("At least one expense line is required."),
            )
        return None

    def _build_context(self, **kwargs):
        context = super()._build_context(**kwargs)
        context["is_expense_lines"] = True
        return context
