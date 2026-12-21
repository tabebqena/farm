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
            is_active=True
        ).exists()

    def adjustment_rows(self):
        """All line-adjustment rows for this line (including reversed rows)."""
        return getattr(self, self._adjustment_relation).all()


class LineAdjustmentMixin(BatchNumberMixin, OriginDefaultMixin):
    """Shared lifecycle for line-level adjustment audit documents.

    Audit rows link to the operation only; the single active accounting
    ``Adjustment`` header is refreshed by the adjustment service. Concrete
    subclasses add their kind-specific validation and reversal guards.
    """

    _line_fk_field = None
    _already_finalized_message = _("This line adjustment has already been finalized.")
    _unfinalized_reverse_message = _(
        "Cannot reverse an un-finalized line adjustment."
    )

    def _line_delta(self):
        raise NotImplementedError()

    def _validate_reversal_quantity_guard(self):
        """Hook for product-kind quantity/moved-stock reversal guards."""

    def _validate_reversal_guards(self):
        self._validate_reversal_quantity_guard()

    def _after_finalize(self):
        """Hook for kind-specific side effects after row creation."""

    def _after_reverse(self):
        """Hook for kind-specific side effects after reversal."""

    def finalize(self):
        """Refresh the operation's single active header for a direct active row.

        Service-created rows already refresh the header once per batch; this
        keeps direct model usage (tests/admin/scripts) consistent.
        """
        if getattr(self, "is_active", True):
            from apps.app_adjustment.services import _refresh_header

            _refresh_header(
                self.operation,
                officer=self.officer,
                date=self.date,
                reason=self.reason,
            )
        self._after_finalize()

    def save(self, *args, **kwargs):
        """Auto-supersede an existing active row when saving a new active one."""
        if (
            self._state.adding
            and getattr(self, "is_active", False)
            and self._line_fk_field
            and getattr(self, f"{self._line_fk_field}_id", None)
        ):
            active = (
                type(self)
                .objects.filter(
                    is_active=True,
                    **{f"{self._line_fk_field}_id": getattr(self, f"{self._line_fk_field}_id")},
                )
                .first()
            )
            if active is not None:
                active.reverse(
                    officer=self.officer,
                    date=self.date,
                    reason=_("Superseded by a newer adjustment."),
                )
        return super().save(*args, **kwargs)

    def reverse(self, officer, date=None, reason=""):
        """Reverse this audit row through the adjustment service."""
        from apps.app_adjustment.services import reverse_audit_row

        return reverse_audit_row(self, officer=officer, date=date, reason=reason)
