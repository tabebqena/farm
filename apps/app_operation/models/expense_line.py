"""Expense-line model.

:class:`ExpenseLine` is one itemized row of an expense operation: a
description, a financial category and an amount. Expense operations are created
with one or more lines; the operation amount is the sum of its lines.
"""

from decimal import Decimal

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
    def _live_next_batch_number(cls, operation) -> int:
        from django.db.models import Max

        highest = cls.objects.filter(operation=operation).aggregate(
            value=Max("batch_number")
        )["value"]
        return (highest or 0) + 1

    @classmethod
    def next_batch_number(cls, operation) -> int:
        """Peek the next free batch number for *operation* (never consumes)."""
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        return counters.peek_number(
            counters.operation_scope_ct(),
            operation.pk,
            0,
            NumberCounter.Kind.EXPENSE_LINE_BATCH,
            live_next=cls._live_next_batch_number(operation),
        )

    def _prepare_batch_number(self) -> None:
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        if self.operation_id is None:
            return
        if self.batch_number is None:
            if self._state.adding:
                self.batch_number = counters.allocate_number(
                    counters.operation_scope_ct(),
                    self.operation_id,
                    0,
                    NumberCounter.Kind.EXPENSE_LINE_BATCH,
                    live_next=type(self)._live_next_batch_number(self.operation),
                )
        else:
            counters.sync_number(
                counters.operation_scope_ct(),
                self.operation_id,
                0,
                NumberCounter.Kind.EXPENSE_LINE_BATCH,
                self.batch_number,
            )

    def full_clean(
        self, exclude=None, validate_unique=True, validate_constraints=True
    ):
        """Default the origin before validating (batch allocates at save)."""
        if not self.origin:
            self.origin = Origin.MANUAL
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

    @property
    def effective_amount(self):
        """The line amount after active line adjustments.

        The newest active (non-reversed, non-mirror) :class:`ExpenseLineAdjustment`
        supplies ``new_amount``. With no active row the line falls back to its
        immutable base ``amount``, except for a line that was *added* through a
        line adjustment: its base amount was never part of the original
        operation, so a reversed ADD leaves it at zero. Prefetch the relation
        with ``to_attr="line_adjustment_history"`` (newest first) to avoid one
        query per line.
        """
        from apps.app_adjustment.models import ExpenseLineAdjustmentKind

        rows = getattr(self, "line_adjustment_history", None)
        if rows is None:
            rows = list(
                self.line_adjustments.select_related(
                    "reversed_by", "reversal_of"
                ).order_by("-pk")
            )
        active = [row for row in rows if not row.is_reversed and not row.is_reversal]
        if active:
            return active[0].new_amount
        if any(row.kind == ExpenseLineAdjustmentKind.ADDED for row in rows):
            return Decimal("0.0000")
        return self.amount
