"""Expense-line model.

:class:`ExpenseLine` is one itemized row of an expense operation: a
description, a financial category and an amount. Expense operations are created
with one or more lines; the operation amount is the sum of its lines.
"""

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.app_base.batch import Origin
from apps.app_base.mixins import AmountCleanMixin, ImmutableMixin
from apps.app_base.models import BaseModel
from apps.app_base.money import MONEY_PLACES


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
    amount = models.DecimalField(max_digits=22, decimal_places=MONEY_PLACES)

    #: Batch number within the operation: lines created in one action share
    #: the number (1, 2, 3, ...).
    batch_number = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
        help_text=_(
            "Sequential batch number within the operation (1, 2, 3, ...). "
            "Lines created in one action share the number; one created on "
            "its own is a batch of one."
        ),
    )
    #: AUTO = written with the operation, MANUAL = a later action.
    origin = models.CharField(
        _("origin"),
        max_length=8,
        choices=Origin.choices,
        blank=True,
        editable=False,
        help_text=_("AUTO when written with the operation, MANUAL for later actions."),
    )

    @classmethod
    def next_batch_number(cls, operation) -> int:
        """Next free batch number for *operation* (1, 2, 3, ...).

        Counts every row (soft-deleted included) so a deleted line's batch
        number is never reused, and the sequence is replay-stable.
        """
        highest = (
            cls.all_objects.filter(operation=operation)
            .order_by("-batch_number")
            .values_list("batch_number", flat=True)
            .first()
        )
        return (highest or 0) + 1

    def full_clean(
        self, exclude=None, validate_unique=True, validate_constraints=True
    ):
        """Default the origin/batch before validating."""
        if not self.origin:
            self.origin = Origin.MANUAL
        if self.batch_number is None and self.operation_id is not None:
            self.batch_number = type(self).next_batch_number(self.operation)
        super().full_clean(
            exclude=exclude,
            validate_unique=validate_unique,
            validate_constraints=validate_constraints,
        )

    class Meta:
        verbose_name = _("Expense Line")
        verbose_name_plural = _("Expense Lines")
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
