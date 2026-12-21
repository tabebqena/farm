"""Shared behavioral contract for operation lines and line adjustments.

``InvoiceItem`` (product-backed lines) and ``ExpenseLine`` (category-backed
lines) remain separate concrete tables, but they share the batch-number
lifecycle, the common read contract used by generic callers, and — with their
adjustment documents (:class:`InvoiceItemAdjustment` /
:class:`ExpenseLineAdjustment`) — one shared finalize/reversal lifecycle.
"""

from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.app_base.batch import Origin
from apps.app_base.money import quantize_money
from apps.app_base.reversal import active_records_q


class BatchNumberMixin:
    """Persistent per-operation batch-number allocation shared by line models.

    Subclasses declare ``_batch_counter_kind`` (the existing
    :class:`~apps.app_base.models.NumberCounter.Kind` value). The scope key and
    counter kind stay unchanged so existing numbering is preserved.
    """

    _batch_counter_kind = None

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

        return counters.peek_number(
            counters.operation_scope_ct(),
            operation.pk,
            0,
            cls._batch_counter_kind,
            live_next=cls._live_next_batch_number(operation),
        )

    def _prepare_batch_number(self) -> None:
        from apps.app_base import counters

        if self.operation_id is None:
            return
        if self.batch_number is None:
            if self._state.adding:
                self.batch_number = counters.allocate_number(
                    counters.operation_scope_ct(),
                    self.operation_id,
                    0,
                    self._batch_counter_kind,
                    live_next=type(self)._live_next_batch_number(self.operation),
                )
        else:
            counters.sync_number(
                counters.operation_scope_ct(),
                self.operation_id,
                0,
                self._batch_counter_kind,
                self.batch_number,
            )


class OriginDefaultMixin:
    """Default ``origin`` to ``MANUAL`` before validation."""

    def full_clean(
        self, exclude=None, validate_unique=True, validate_constraints=True
    ):
        if not self.origin:
            self.origin = Origin.MANUAL
        return super().full_clean(
            exclude=exclude,
            validate_unique=validate_unique,
            validate_constraints=validate_constraints,
        )


class OperationLineMixin(BatchNumberMixin, OriginDefaultMixin):
    """Read contract shared by :class:`InvoiceItem` and :class:`ExpenseLine`.

    Both line kinds expose the same raw and adjustment-aware values:
    ``quantity``/``unit_price``/``total_price``, ``effective_quantity`` /
    ``effective_unit_price`` / ``effective_amount``, and
    ``has_adjustments`` / ``adjustment_rows()``.
    """

    is_product_line = False
    is_category_line = False
    _adjustment_relation = None

    @property
    def total_price(self):
        """Raw line total before adjustments (quantity × unit price)."""
        return self.quantity * self.unit_price

    @property
    def has_adjustments(self) -> bool:
        """Whether any active (non-reversed, non-mirror) line adjustment exists."""
        return getattr(self, self._adjustment_relation).filter(
            active_records_q()
        ).exists()

    def adjustment_rows(self):
        """All line-adjustment rows for this line (including reversed rows)."""
        return getattr(self, self._adjustment_relation).all()


class LineAdjustmentMixin(BatchNumberMixin, OriginDefaultMixin):
    """Shared finalize/reverse lifecycle for line-level adjustment documents.

    Concrete subclasses configure ``_line_fk_field``, the adjustment-type map
    and their user-facing messages, and implement ``_line_delta`` plus any
    kind-specific validation/reversal hooks.
    """

    _line_fk_field = None
    _adjustment_type_map = {}
    _already_finalized_message = _("This line adjustment has already been finalized.")
    _unfinalized_reverse_message = _(
        "Cannot reverse an un-finalized line adjustment."
    )
    _not_latest_message = _(
        "This is not the latest adjustment for this line. "
        "Reverse the later adjustments for this line first."
    )

    def _derive_adjustment_type(self, is_increase):
        from apps.app_adjustment.models import AdjustmentType

        types = self._adjustment_type_map.get(self.operation.operation_type)
        if types is None:
            raise ValidationError(_("This operation cannot be adjusted."))
        increase_type, decrease_type = types
        return increase_type if is_increase else decrease_type

    def finalize(self):
        """Create the linked accounting :class:`Adjustment` and link it back."""
        from apps.app_adjustment.models import Adjustment

        if self.adjustment_id is not None:
            raise ValidationError(self._already_finalized_message)
        total_delta = self._line_delta()
        if total_delta == 0:
            raise ValidationError(_("Net adjustment is zero — nothing to record."))

        adj_type = self._derive_adjustment_type(total_delta > 0)
        adj = Adjustment(
            operation=self.operation,
            type=adj_type,
            amount=quantize_money(abs(total_delta)),
            reason=self.reason,
            date=self.date,
            officer=self.officer,
        )
        adj.full_clean()
        adj.save()
        self.adjustment = adj
        self.save(update_fields=["adjustment"])
        self._after_finalize()

    def _after_finalize(self):
        """Hook for kind-specific side effects after finalization."""

    def _validate_no_later_active_for_line(self):
        """Only the newest active adjustment for a line may be reversed."""
        line_id = getattr(self, f"{self._line_fk_field}_id")
        later_exists = type(self).objects.filter(
            **{f"{self._line_fk_field}_id": line_id},
            pk__gt=self.pk,
            reversed_by__isnull=True,
            reversal_of__isnull=True,
        ).exists()
        if later_exists:
            raise ValidationError(self._not_latest_message)

    def _validate_reversal_quantity_guard(self):
        """Hook for product-kind quantity/moved-stock reversal guards."""

    def _validate_reversal_guards(self):
        self._validate_no_later_active_for_line()
        self._validate_reversal_quantity_guard()

    def _after_reverse(self):
        """Hook for kind-specific side effects after reversal."""

    def _reverse_adjustment(self):
        """Reversal mirrors have no accounting Adjustment of their own."""
        return None

    def reverse(self, officer, date=None, reason=""):
        """Reverse the linked accounting adjustment then this document."""
        if self.adjustment_id is None:
            raise ValidationError(self._unfinalized_reverse_message)
        if not self.is_reversal and not self.is_reversed:
            self._validate_reversal_guards()
        date = date or timezone.now().date()
        with db_transaction.atomic():
            self.adjustment.reverse(
                officer=officer,
                date=date,
                reason=reason or "",
                _from_line_adjustment=True,
            )
            result = super().reverse(officer=officer, date=date, reason=reason)
            self._after_reverse()
            return result
