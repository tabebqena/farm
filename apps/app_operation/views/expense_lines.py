"""Expense-line change views.

Adds, edits the amount of, or removes a line on an already-created Expense
operation. Each change goes through :class:`ExpenseLineAdjustment`, which
records the line-level change and its linked accounting ``Adjustment``; the
original operation amount and the line's base amount stay immutable.
"""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext_lazy as _
from django.views import View

from apps.app_adjustment.services import apply_line_changes
from apps.app_operation.forms import (
    ExpenseLineAddForm,
    ExpenseLineEditAmountForm,
    ExpenseLineRemoveForm,
)
from apps.app_operation.models import Operation
from apps.app_operation.models.expense_line import ExpenseLine
from apps.app_operation.models.operation_type import OperationType

TEMPLATE_NAME = "app_operation/expense_line_adjustment_form.html"


class _ExpenseLineChangeBaseView(View):
    """Shared operation loading/guards and render helper."""

    def _load_operation(self, pk):
        operation = get_object_or_404(Operation, pk=pk)
        operation = Operation.objects.cast(operation)
        if operation.operation_type != OperationType.EXPENSE:
            messages.warning(
                self.request,
                _("Expense line changes are only allowed on Expense operations."),
            )
            return None, redirect("operation_detail_view", pk=pk)
        if operation.is_reversed or operation.is_reversal:
            messages.warning(
                self.request,
                _("Cannot change the lines of a reversed or reversal operation."),
            )
            return None, redirect("operation_detail_view", pk=pk)
        return operation, None

    def _load_line(self, operation, line_pk):
        line = get_object_or_404(ExpenseLine, pk=line_pk, operation=operation)
        if line.effective_amount <= 0:
            messages.warning(
                self.request,
                _("This expense line has been removed."),
            )
            return None
        return line

    def _render(self, request, operation, form, mode, line=None):
        return render(
            request,
            TEMPLATE_NAME,
            {
                "operation": operation,
                "form": form,
                "mode": mode,
                "line": line,
            },
        )


class ExpenseLineAddView(_ExpenseLineChangeBaseView):
    """Add a new line to an existing expense."""

    def get(self, request, *args, **kwargs):
        operation, response = self._load_operation(kwargs["pk"])
        if response is not None:
            return response
        form = ExpenseLineAddForm(project=operation.source)
        return self._render(request, operation, form, "add")

    def post(self, request, *args, **kwargs):
        pk = kwargs["pk"]
        operation, response = self._load_operation(pk)
        if response is not None:
            return response
        form = ExpenseLineAddForm(request.POST, project=operation.source)
        if not form.is_valid():
            messages.error(request, _("Please correct the errors below."))
            return self._render(request, operation, form, "add")
        try:
            apply_line_changes(
                operation,
                [
                    {
                        "action": "add",
                        "description": form.cleaned_data["description"],
                        "category": form.cleaned_data["category"],
                        "amount": form.cleaned_data["amount"],
                    }
                ],
                officer=request.user,
                reason=form.cleaned_data.get("reason", ""),
                date=form.cleaned_data["date"],
            )
        except Exception as exc:
            messages.error(request, _("Error: {}").format(str(exc)))
            form.add_error(None, str(exc))
            return self._render(request, operation, form, "add")
        messages.success(request, _("Expense line added successfully."))
        return redirect("operation_detail_view", pk=pk)


class ExpenseLineEditView(_ExpenseLineChangeBaseView):
    """Change the effective amount of an existing expense line."""

    def get(self, request, *args, **kwargs):
        operation, response = self._load_operation(kwargs["pk"])
        if response is not None:
            return response
        line = self._load_line(operation, kwargs["line_pk"])
        if line is None:
            return redirect("operation_detail_view", pk=kwargs["pk"])
        form = ExpenseLineEditAmountForm(initial={"amount": line.effective_amount})
        return self._render(request, operation, form, "edit", line)

    def post(self, request, *args, **kwargs):
        pk = kwargs["pk"]
        operation, response = self._load_operation(pk)
        if response is not None:
            return response
        line = self._load_line(operation, kwargs["line_pk"])
        if line is None:
            return redirect("operation_detail_view", pk=pk)
        form = ExpenseLineEditAmountForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Please correct the errors below."))
            return self._render(request, operation, form, "edit", line)
        try:
            apply_line_changes(
                operation,
                [
                    {
                        "action": "edit",
                        "line": line,
                        "amount": form.cleaned_data["amount"],
                    }
                ],
                officer=request.user,
                reason=form.cleaned_data.get("reason", ""),
                date=form.cleaned_data["date"],
            )
        except Exception as exc:
            messages.error(request, _("Error: {}").format(str(exc)))
            form.add_error(None, str(exc))
            return self._render(request, operation, form, "edit", line)
        messages.success(request, _("Expense line amount updated successfully."))
        return redirect("operation_detail_view", pk=pk)


class ExpenseLineRemoveView(_ExpenseLineChangeBaseView):
    """Remove an expense line (kept as a row; effective amount becomes zero)."""

    def get(self, request, *args, **kwargs):
        operation, response = self._load_operation(kwargs["pk"])
        if response is not None:
            return response
        line = self._load_line(operation, kwargs["line_pk"])
        if line is None:
            return redirect("operation_detail_view", pk=kwargs["pk"])
        form = ExpenseLineRemoveForm()
        return self._render(request, operation, form, "remove", line)

    def post(self, request, *args, **kwargs):
        pk = kwargs["pk"]
        operation, response = self._load_operation(pk)
        if response is not None:
            return response
        line = self._load_line(operation, kwargs["line_pk"])
        if line is None:
            return redirect("operation_detail_view", pk=pk)
        form = ExpenseLineRemoveForm(request.POST)
        if not form.is_valid():
            messages.error(request, _("Please correct the errors below."))
            return self._render(request, operation, form, "remove", line)
        try:
            apply_line_changes(
                operation,
                [{"action": "remove", "line": line}],
                officer=request.user,
                reason=form.cleaned_data.get("reason", ""),
                date=form.cleaned_data["date"],
            )
        except Exception as exc:
            messages.error(request, _("Error: {}").format(str(exc)))
            form.add_error(None, str(exc))
            return self._render(request, operation, form, "remove", line)
        messages.success(request, _("Expense line removed successfully."))
        return redirect("operation_detail_view", pk=pk)
