"""Expense-operation proxy.

:class:`ExpenseOperation` records an expense against a project / vendor; the
amount is adjustable and a linked payment transaction is created.

Expense operations are created with one or more :class:`ExpenseLine` rows (a
description, category and amount each); the operation amount is the sum of its
lines.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_operation.models.operation import AdjustableTransactionMixin, Operation
from apps.app_transaction.transaction_type import TransactionType


class ExpenseOperation(AdjustableTransactionMixin, Operation):
    """Concrete operation proxy for an expense.

    Records an adjustable expense charged by a project / vendor; the project fund
    is the payer, so it is partially payable and each payment is balance-checked.
    """

    _issuance_transaction_type = TransactionType.EXPENSE_ISSUANCE
    _payment_transaction_type = TransactionType.EXPENSE_PAYMENT

    url_str = "expense"
    label = _("Expense Issuance")
    _source_role = "url"
    _dest_role = "world"
    can_pay = True
    # Balance check required: the project fund is the real payer. Issuance can succeed
    # with insufficient balance; each individual payment is guarded at settlement time.
    check_balance_on_payment = True
    is_partially_payable = True
    # Expense lines carry their own categories — the operation itself has none.
    has_category = False
    has_invoice = False
    _is_one_shot_operation = False
    has_repayment = False
    max_payment_transaction_count = -1

    is_adjustable = True

    class Meta:
        proxy = True
        verbose_name = _("Expense")

    @property
    def payment_source_fund(self):
        """The project fund paying the expense."""
        return self.source  # clean_source ensures this is a project (pays)

    @property
    def payment_target_fund(self):
        """The destination fund receiving the expense payment."""
        return self.destination  # clean_destination ensures this is world

    @property
    def project(self):
        """The project incurring the expense (the source entity)."""
        return self.source

    def clean_source(self):
        """Require the expense source to be a Project entity."""
        if not self.source.is_project:
            raise ValidationError(_("Expense source must be a Project entity."))

    def clean_destination(self):
        """Require the expense destination to be the World entity."""
        if not self.destination.is_world:
            raise ValidationError(_("Expense destination must be the World entity."))

    @classmethod
    def create(cls, *, operation_type, source, destination, amount, date,
               description, officer, amount_paid=None, raw_post=None,
               project=None, **kwargs):
        """Create the expense and its mandatory line items in one atomic block.

        Extends the base pipeline: after the operation (and its issuance
        transaction / optional payment) is created, the submitted
        :class:`~apps.app_operation.forms.ExpenseLineFormSet` is rebound and
        saved, and the line total is verified against the operation amount.
        """
        from django.db import transaction as db_transaction

        with db_transaction.atomic():
            op = super().create(
                operation_type=operation_type,
                source=source,
                destination=destination,
                amount=amount,
                date=date,
                description=description,
                officer=officer,
                amount_paid=amount_paid,
                raw_post=raw_post,
                project=project,
                **kwargs,
            )
            if raw_post is not None:
                cls._save_lines(op, raw_post, project)
            return op

    @classmethod
    def _save_lines(cls, op, raw_post, project):
        """Validate the submitted lines and save them against *op*.

        Raises ``ValidationError`` when the formset is invalid, contains no
        line, or its total does not match the operation amount (everything
        rolls back thanks to the surrounding atomic block).
        """
        from apps.app_operation.forms import (
            EXPENSE_LINES_PREFIX,
            ExpenseLineFormSet,
            normalize_expense_lines_data,
        )

        formset = ExpenseLineFormSet(
            normalize_expense_lines_data(raw_post),
            project=project,
            prefix=EXPENSE_LINES_PREFIX,
        )
        if not formset.is_valid():
            raise ValidationError(_("Please check the expense lines for errors."))
        lines = [
            form
            for form in formset
            if form.cleaned_data and not form.cleaned_data.get("DELETE")
        ]
        if not lines:
            raise ValidationError(_("At least one expense line is required."))
        total = sum(
            (form.cleaned_data["amount"] for form in lines), Decimal("0.00")
        )
        if total != op.amount:
            raise ValidationError(
                _(
                    "Expense lines total (%(total)s) does not match the "
                    "operation amount (%(amount)s)."
                )
                % {"total": total, "amount": op.amount}
            )
        # One shared batch for the whole creation event, origin AUTO.
        from apps.app_base.batch import Origin
        from apps.app_operation.models.expense_line import ExpenseLine

        line_batch = ExpenseLine.next_batch_number(op)
        for form in lines:
            line = form.save(commit=False)
            # Line ids from the submitted form must never re-attach an existing
            # line (which the immutability guard would reject anyway) — always
            # force a fresh row.
            line.pk = None
            line.operation = op
            line.batch_number = line_batch
            line.origin = Origin.AUTO
            line.save()
