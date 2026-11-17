"""Expense-line model.

:class:`ExpenseLine` is one itemized row of an expense operation: a
description, a financial category and an amount. Expense operations are created
with one or more lines; the operation amount is the sum of its lines.
"""

from django.db import models

from apps.app_base.mixins import AmountCleanMixin, ImmutableMixin
from apps.app_base.models import BaseModel


class ExpenseLine(ImmutableMixin, AmountCleanMixin, BaseModel):
    """A single line of an expense operation."""

    # `operation` and `amount` are immutable: the operation amount equals the
    # sum of its lines and is itself immutable, so neither can change later.
    _immutable_fields = {"operation": {}, "amount": {}}
    _amount_name = "amount"

    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="expense_lines",
    )
    description = models.CharField(max_length=200)
    category = models.ForeignKey(
        "app_entity.FinancialCategory",
        on_delete=models.PROTECT,
        related_name="expense_lines",
    )
    amount = models.DecimalField(max_digits=20, decimal_places=2)

    class Meta:
        verbose_name = "Expense Line"
        verbose_name_plural = "Expense Lines"
        ordering = ["id"]

    def clean(self):
        """Run the amount positivity check only when an amount is present.

        ``None`` amounts surface as the field's own required/null error (e.g.
        when a form submitted a non-numeric value) — the mixin's ``amount <= 0``
        comparison must not run against ``None``.
        """
        if self.amount is None:
            return None
        return super().clean()
