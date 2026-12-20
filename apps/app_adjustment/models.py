 
"""Models for the adjustment app.

Defines the adjustment-type catalog (:class:`AdjustmentType`), the
:class:`Adjustment` model for accounting adjustments on PURCHASE / SALE /
EXPENSE operations, and the :class:`InvoiceItemAdjustment` /
:class:`InvoiceItemAdjustmentLine` models used to correct individual invoice
items (quantity / unit price). Includes immutability, reversal and
ledger-entry behaviour.
"""

from decimal import Decimal, InvalidOperation
from typing import List

from django.conf import settings
from django.db import models
from django.db import transaction as db_transaction
from django.forms import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.app_base.batch import Origin
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.mixins import (
    AmountCleanMixin,
    ImmutableMixin,
    LinkedIssuanceTransactionMixin,
    OfficerMixin,
)
from apps.app_base.models import BaseModel, ReversableModel
from apps.app_base.money import (
    MONEY_PLACES,
    MONEY_QUANTUM,
    QUANTITY_PLACES,
    quantize_money,
    quantize_quantity,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_transaction.models import TransactionType


class AdjustmentType(models.TextChoices):
    """Catalog of adjustment reasons for PURCHASE / SALE / EXPENSE operations.

    Each type encodes whether it increases or decreases the operation amount and
    whether it flows with (reduction) or against (increase) the operation
    direction; helpers such as :meth:`is_reduction` and :meth:`is_general`
    classify the types.
    """

    # ==========================
    # PURCHASE ADJUSTMENTS (Our Debts)
    # ==========================

    # Reductions in what WE owe the Vendor
    PURCHASE_RETURN = "PUR_RET", _("Purchase: Return to Vendor (Credit)")
    PURCHASE_DISCOUNT = "PUR_DISC", _("Purchase: Post-Invoice Discount (Credit)")
    PURCHASE_OVERCHARGE = "PUR_OVER", _(
        "Purchase: Price Overcharge Correction (Credit)"
    )
    PURCHASE_SHORTAGE = "PUR_SHORT", _("Purchase: Quantity Shortage (Credit)")
    PURCHASE_DAMAGE = "PUR_DAM", _("Purchase: Damage Allowance (Credit)")
    PURCHASE_GENERAL_REDUCTION = (
        "PUR_G_RED",
        _("Purchase: Reduction of the amount of the purchase by a not mentioned cause"),
    )

    # Increases in what WE owe the Vendor
    PURCHASE_UNDERCHARGE = "PUR_UNDER", _(
        "Purchase: Price Undercharge Correction (Debit)"
    )
    PURCHASE_TAX_ADDITION = "PUR_TAX", _("Purchase: Tax Undercharge (Debit)")
    PURCHASE_FREIGHT = "PUR_FREIGHT", _("Purchase: Unbilled Freight (Debit)")
    PURCHASE_GENERAL_INCREASE = (
        "PUR_G_INC",
        _("Purchase: Increase of the amount of the purchase by a not mentioned cause"),
    )

    # ==========================
    # SALE ADJUSTMENTS (Their Debts)
    # ==========================

    # Reductions in what the CLIENT owes us
    SALE_RETURN = "SALE_RET", _("Sale: Return from Client (Credit)")
    SALE_DISCOUNT = "SALE_DISC", _("Sale: Post-Invoice Discount (Credit)")
    SALE_OVERCHARGE = "SALE_OVER", _("Sale: Price Overcharge Correction (Credit)")
    SALE_SHORTAGE = "SALE_SHORT", _("Sale: Quantity Shortage (Credit)")
    SALE_DAMAGE = "SALE_DAM", _("Sale: Damage Allowance (Credit)")
    SALE_WRITE_OFF = "SALE_WRITE", _("Sale: Bad Debt Write-off (Credit)")
    SALE_GENERAL_REDUCTION = (
        "SALE_G_RED",
        _("Sale: Reduction of the amount of the sale by a not mentioned cause"),
    )

    # Increases in what the CLIENT owes us
    SALE_UNDERCHARGE = "SALE_UNDER", _("Sale: Price Undercharge Correction (Debit)")
    SALE_TAX_ADDITION = "SALE_TAX", _("Sale: Tax Undercharge (Debit)")
    SALE_LATE_FEE = "SALE_FEE", _("Sale: Late Payment Penalty (Debit)")
    SALE_GENERAL_INCREASE = (
        "SALE_G_INC",
        _("Sale: Increase of the amount of the sale by a not mentioned cause"),
    )

    # ==========================
    # EXPENSE ADJUSTMENTS
    # ==========================
    EXPENSE_GENERAL_INCREASE = "EXP_G_INC", _("Expense: Increase")
    EXPENSE_GENERAL_REDUCTION = "EXP_G_RED", _("Expense: Decrease")

    # ==========================
    # INVOICE ITEM CORRECTIONS
    # ==========================
    PURCHASE_ITEM_CORRECTION_INCREASE = "PUR_ITEM_INC", _(
        "Purchase: Invoice Item Correction (Increase)"
    )
    PURCHASE_ITEM_CORRECTION_DECREASE = "PUR_ITEM_DEC", _(
        "Purchase: Invoice Item Correction (Decrease)"
    )
    SALE_ITEM_CORRECTION_INCREASE = "SALE_ITEM_INC", _(
        "Sale: Invoice Item Correction (Increase)"
    )
    SALE_ITEM_CORRECTION_DECREASE = "SALE_ITEM_DEC", _(
        "Sale: Invoice Item Correction (Decrease)"
    )

    # ==========================
    # EXPENSE LINE CORRECTIONS
    # ==========================
    EXPENSE_ITEM_CORRECTION_INCREASE = "EXP_ITEM_INC", _(
        "Expense: Expense Line Correction (Increase)"
    )
    EXPENSE_ITEM_CORRECTION_DECREASE = "EXP_ITEM_DEC", _(
        "Expense: Expense Line Correction (Decrease)"
    )

    # ==========================
    # PROPERTIES
    # ==========================
    @classmethod
    def is_item_correction(cls, tp):
        """True for the ``*_ITEM_*`` correction types."""
        return tp in (
            AdjustmentType.PURCHASE_ITEM_CORRECTION_INCREASE,
            AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE,
            AdjustmentType.SALE_ITEM_CORRECTION_INCREASE,
            AdjustmentType.SALE_ITEM_CORRECTION_DECREASE,
            AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE,
            AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE,
        )

    @classmethod
    def is_general(cls, tp):
        """True for the general (reason-required) increase/decrease types."""
        return tp in (
            AdjustmentType.PURCHASE_GENERAL_INCREASE,
            AdjustmentType.PURCHASE_GENERAL_REDUCTION,
            AdjustmentType.SALE_GENERAL_INCREASE,
            AdjustmentType.SALE_GENERAL_REDUCTION,
            AdjustmentType.EXPENSE_GENERAL_INCREASE,
            AdjustmentType.EXPENSE_GENERAL_REDUCTION,
        )

    @classmethod
    def is_reduction(cls, tp):
        """Returns True if this type flows in the reversed direction (target pays source).

        Direction encodes the effect: reduction types flip source↔target relative to
        the parent operation so that source always pays target — consistent with all
        other operation types.
        """
        return tp in (
            AdjustmentType.PURCHASE_RETURN,
            AdjustmentType.PURCHASE_DISCOUNT,
            AdjustmentType.PURCHASE_OVERCHARGE,
            AdjustmentType.PURCHASE_SHORTAGE,
            AdjustmentType.PURCHASE_DAMAGE,
            AdjustmentType.SALE_RETURN,
            AdjustmentType.SALE_DISCOUNT,
            AdjustmentType.SALE_OVERCHARGE,
            AdjustmentType.SALE_SHORTAGE,
            AdjustmentType.SALE_DAMAGE,
            AdjustmentType.SALE_WRITE_OFF,
            AdjustmentType.PURCHASE_GENERAL_REDUCTION,
            AdjustmentType.SALE_GENERAL_REDUCTION,
            AdjustmentType.EXPENSE_GENERAL_REDUCTION,
            AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE,
            AdjustmentType.SALE_ITEM_CORRECTION_DECREASE,
            AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE,
        )


class InvoiceItemAdjustmentType(models.TextChoices):
    """Per-invoice-item correction directions for PURCHASE / SALE.

    Mirrors the ``*_ITEM_*`` values of :class:`AdjustmentType` for
    :class:`~apps.app_adjustment.models.InvoiceItemAdjustmentLine` records.
    """

    PURCHASE_ITEM_INCREASE = "PUR_ITEM_INC", _("Purchase Item: Increase")
    PURCHASE_ITEM_DECREASE = "PUR_ITEM_DEC", _("Purchase Item: Decrease")
    SALE_ITEM_INCREASE = "SALE_ITEM_INC", _("Sale Item: Increase")
    SALE_ITEM_DECREASE = "SALE_ITEM_DEC", _("Sale Item: Decrease")


class Adjustment(
    ImmutableMixin,
    AmountCleanMixin,
    OfficerMixin,
    LinkedIssuanceTransactionMixin,
    ReversableModel,
    BaseModel,
):
    """A financial adjustment applied to a PURCHASE / SALE / EXPENSE operation.

    Records an increase or decrease of the operation's amount under an
    :class:`AdjustmentType` (reduction types flow against the operation
    direction). Immutable once saved and reversible through a linked issuance
    transaction.
    """

    _immutable_fields = {
        "operation": {},
        "type": {},
        "amount": {},
    }
    _amount_name = "amount"
    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="adjustments",
        verbose_name=_("operation"),
    )
    type = models.CharField(_("type"), max_length=20, choices=AdjustmentType.choices)
    amount = models.DecimalField(
        _("amount"), max_digits=22, decimal_places=MONEY_PLACES
    )
    reason = models.TextField(_("reason"), blank=True)
    date = models.DateField(_("date"))
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="adjustments_supervised",
        verbose_name=_("officer"),
    )

    # Direction determines the effect: reduction types flow in the reversed direction
    # (operation's target pays operation's source), increases flow normally.
    # Source always pays target — consistent with all other operation types.
    @property
    def payment_source_fund(self):
        """The paying fund: reversed for reduction types."""
        op = self._cast_operation()
        if AdjustmentType.is_reduction(self.type):
            return op.payment_target_fund
        return op.payment_source_fund

    @property
    def payment_target_fund(self):
        """The receiving fund: reversed for reduction types."""
        op = self._cast_operation()
        if AdjustmentType.is_reduction(self.type):
            return op.payment_source_fund
        return op.payment_target_fund

    @property
    def is_reduction(self):
        """Returns True if this adjustment type represents a reduction (decrease)
        in the operation's total amount rather than an increase.

        Template-friendly wrapper around AdjustmentType.is_reduction() —
        allows templates to check ``{% if adj.is_reduction %}`` to determine
        the visual indicator (red for decrease, green for increase).
        """
        return AdjustmentType.is_reduction(self.type)

    def _cast_operation(self):
        """Return self.operation cast to its proper proxy subclass."""
        op = self.operation
        from apps.app_operation.models.proxies import PROXY_MAP

        proxy_cls = PROXY_MAP.get(op.operation_type)
        if proxy_cls:
            op.__class__ = proxy_cls
        return op

    @property
    def _issuance_transaction_type(self):
        """The matching adjustment transaction type for this operation/type."""
        if AdjustmentType.is_reduction(self.type):
            return {
                OperationType.PURCHASE: TransactionType.PURCHASE_ADJUSTMENT_DECREASE,
                OperationType.SALE: TransactionType.SALE_ADJUSTMENT_DECREASE,
                OperationType.EXPENSE: TransactionType.EXPENSE_ADJUSTMENT_DECREASE,
            }.get(self.operation.operation_type)
        return {
            OperationType.PURCHASE: TransactionType.PURCHASE_ADJUSTMENT_INCREASE,
            OperationType.SALE: TransactionType.SALE_ADJUSTMENT_INCREASE,
            OperationType.EXPENSE: TransactionType.EXPENSE_ADJUSTMENT_INCREASE,
        }.get(self.operation.operation_type)

    def clean(self):
        """Allow adjustments only on PURCHASE/SALE/EXPENSE; require reasons for general types."""
        # Entry-date floor/lock for both parties (creation / date change).
        from apps.app_entity.models import validate_entry_dates

        _op = self.operation_id and self.operation
        _parties = (getattr(_op, "source", None), getattr(_op, "destination", None))
        if self._state.adding:
            validate_entry_dates(_parties, self.date)
        elif self.pk and self.date is not None:
            original_date = (
                type(self).objects.only("date").get(pk=self.pk).date
            )
            if original_date != self.date:
                validate_entry_dates(_parties, self.date, old_value=original_date)
        logger.debug(
            f"Adjustment.clean() for operation {self.operation.pk} | "
            f"type={self.type} | operation_type={self.operation.operation_type} | "
            f"amount={float(self.amount)}"
        )
        if self.operation.operation_type not in (
            OperationType.PURCHASE,
            OperationType.SALE,
            OperationType.EXPENSE,
        ):
            logger.error(
                f"Invalid operation type for adjustment | "
                f"operation_type={self.operation.operation_type} | "
                f"allowed=['PURCHASE', 'SALE', 'EXPENSE']"
            )
            raise ValidationError(_("This operation cannot be adjusted."))
        # A purchase from the World is an ad-hoc, fully-settled one-off: it must
        # not be adjusted (the fully-settled invariant would otherwise break).
        if (
            self.operation.operation_type == OperationType.PURCHASE
            and self.operation.destination.is_world
        ):
            logger.warning(
                f"Adjustment blocked on World purchase | operation={self.operation.pk}"
            )
            raise ValidationError(
                _("A purchase from the World cannot be adjusted.")
            )
        if AdjustmentType.is_general(self.type) and not self.reason:
            logger.warning(
                f"General adjustment type requires reason | type={self.type}"
            )
            raise ValidationError(_("Reason is required in general adjustment types."))
        logger.debug("Adjustment validation passed")
        return super().clean()

    def save(self, *args, **kwargs):
        """Save adjustment with audit logging."""
        is_new = self.pk is None
        action = "created" if is_new else "updated"
        result = super().save(*args, **kwargs)
        logger.debug(
            f"Adjustment {action} | pk={self.pk} | operation={self.operation} | "
            f"type={self.type} | amount={float(self.amount)}"
        )

        audit_logger.info(
            f"adjustment_{action} | Adjustment:{self.pk} | user={self.officer} | "
            f"operation={self.operation} | type={self.type} | amount={float(self.amount)}"
        )
        return result

    @property
    def _reversable_transaction_types(self) -> List[TransactionType]:
        """The adjustment issuance transaction is reversed with the document."""
        return [self._issuance_transaction_type]  # type: ignore

    @property
    def _implicit_reversable_transaction_types(self):
        """The adjustment transaction reverses implicitly."""
        return [self._issuance_transaction_type]  # type: ignore

    def reverse(
        self,
        officer,
        date=None,
        reason=None,
        _from_item_adjustment=False,
        _from_expense_line_adjustment=False,
    ):
        """
        Delegate reversal to the parent InvoiceItemAdjustment or
        ExpenseLineAdjustment if one exists, ensuring the line-level record
        is reversed together with the accounting side.

        The ``_from_*`` flags prevent infinite recursion when the linked
        line-adjustment document calls this method internally.
        """
        item_adj = getattr(self, "item_adjustment", None)
        if (
            item_adj is not None
            and not item_adj.is_reversed
            and not _from_item_adjustment
        ):
            return item_adj.reverse(
                officer=officer, date=date or self.date, reason=reason or ""
            )
        expense_line_adj = getattr(self, "expense_line_adjustment", None)
        if (
            expense_line_adj is not None
            and not expense_line_adj.is_reversed
            and not _from_expense_line_adjustment
        ):
            return expense_line_adj.reverse(
                officer=officer, date=date or self.date, reason=reason or ""
            )
        return super().reverse(officer=officer, date=date, reason=reason)

    class Meta:
        verbose_name = _("adjustment")
        verbose_name_plural = _("adjustments")


# ---------------------------------------------------------------------------
# InvoiceItem-basis adjustment
# ---------------------------------------------------------------------------


class InvoiceItemAdjustment(
    ImmutableMixin,
    OfficerMixin,
    ReversableModel,
    BaseModel,
):
    """
    Records a correction to one or more InvoiceItems on a PURCHASE or SALE.

    Responsibilities:
    - Owns the line-level change records (InvoiceItemAdjustmentLine).
    - Delegates financial bookkeeping by creating an Adjustment in finalize().
    """

    _immutable_fields = {
        "operation": {},
        "type": {},
    }

    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="item_adjustments",
        verbose_name=_("operation"),
    )
    # Populated by finalize() after all lines are saved.
    adjustment = models.OneToOneField(
        Adjustment,
        # PROTECT, not SET_NULL: delete() never hard-deletes or nulls, so the
        # link stays a protected dependency of both records.
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="item_adjustment",
        verbose_name=_("accounting adjustment"),
    )
    type = models.CharField(
        _("type"), max_length=20, choices=InvoiceItemAdjustmentType.choices
    )
    reason = models.TextField(_("reason"), blank=True)
    date = models.DateField(_("date"))
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="item_adjustments_supervised",
        verbose_name=_("officer"),
    )
    #: Batch number within the operation: item adjustments created in one
    #: action share the number (1, 2, 3, ...).
    batch_number = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
        help_text=_(
            "Sequential batch number within the operation (1, 2, 3, ...). "
            "Adjustments created in one action share the number; one created "
            "on its own is a batch of one."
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
        """Peek the next free batch number for *operation* (never consumes).

        The persistent counter advances only at save time, so a deleted
        adjustment's batch number is never reused. Allocation happens in
        :meth:`_prepare_batch_number`.
        """
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        return counters.peek_number(
            counters.operation_scope_ct(),
            operation.pk,
            0,
            NumberCounter.Kind.ADJUSTMENT_BATCH,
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
                    NumberCounter.Kind.ADJUSTMENT_BATCH,
                    live_next=type(self)._live_next_batch_number(self.operation),
                )
        else:
            counters.sync_number(
                counters.operation_scope_ct(),
                self.operation_id,
                0,
                NumberCounter.Kind.ADJUSTMENT_BATCH,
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

    def clean(self):
        """Require a PURCHASE/SALE operation and a matching item type."""
        # Entry-date floor/lock for both parties (creation / date change).
        from apps.app_entity.models import validate_entry_dates

        _op = self.operation_id and self.operation
        _parties = (getattr(_op, "source", None), getattr(_op, "destination", None))
        if self._state.adding:
            validate_entry_dates(_parties, self.date)
        elif self.pk and self.date is not None:
            original_date = (
                type(self).objects.only("date").get(pk=self.pk).date
            )
            if original_date != self.date:
                validate_entry_dates(_parties, self.date, old_value=original_date)
        if self.operation.operation_type not in (
            OperationType.PURCHASE,
            OperationType.SALE,
        ):
            raise ValidationError(
                _(
                    "Invoice item adjustments are only allowed on Purchase or Sale operations."
                )
            )
        # A purchase from the World is a fully-settled one-off — no item edits.
        if (
            self.operation.operation_type == OperationType.PURCHASE
            and self.operation.destination.is_world
        ):
            raise ValidationError(
                _("A purchase from the World cannot be adjusted.")
            )
        # Validate type matches operation
        purchase_types = (
            InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
        )
        sale_types = (
            InvoiceItemAdjustmentType.SALE_ITEM_INCREASE,
            InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
        )
        if (
            self.operation.operation_type == OperationType.PURCHASE
            and self.type not in purchase_types
        ):
            raise ValidationError(
                _("Use a PURCHASE_ITEM_* type for Purchase operations.")
            )
        if (
            self.operation.operation_type == OperationType.SALE
            and self.type not in sale_types
        ):
            raise ValidationError(_("Use a SALE_ITEM_* type for Sale operations."))
        return super().clean()

    def _reverse_adjustment(self):
        """Reversal records must not copy the OneToOneField — they have no
        accounting Adjustment of their own (the counter-transaction lives on
        the reversed Adjustment)."""
        return None

    def finalize(self):
        """
        Compute the net delta from all lines, create the accounting Adjustment,
        and link it back. Must be called inside an atomic block, after all lines
        have been saved.
        """
        logger.debug(
            f"InvoiceItemAdjustment.finalize() called | item_adjustment_pk={self.pk} | "
            f"type={self.type} | operation_pk={self.operation.pk}"
        )

        if self.adjustment_id is not None:
            logger.error(
                f"Item adjustment already finalized | item_adjustment_pk={self.pk} | "
                f"adjustment_pk={self.adjustment_id}"
            )
            raise ValidationError(_("This item adjustment has already been finalized."))

        lines = self.lines.all()
        logger.debug(
            f"Computing net delta from {lines.count()} lines | line_count={lines.count()}"
        )

        total_delta = sum(line.value_delta for line in lines)
        logger.debug(
            f"Net delta computed | total_delta={float(total_delta)} | "
            f"is_increase={total_delta > 0}"
        )

        if total_delta == 0:
            logger.error(f"Net adjustment is zero | line_count={lines.count()}")
            raise ValidationError(_("Net adjustment is zero — nothing to record."))

        # Direction (increase vs decrease) is encoded in the type, not an effect field.
        # The sign of the net delta determines which direction type to use.
        is_increase = total_delta > 0
        adj_type_map = {
            InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE: (
                AdjustmentType.PURCHASE_ITEM_CORRECTION_INCREASE
                if is_increase
                else AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE
            ),
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE: (
                AdjustmentType.PURCHASE_ITEM_CORRECTION_INCREASE
                if is_increase
                else AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE
            ),
            InvoiceItemAdjustmentType.SALE_ITEM_INCREASE: (
                AdjustmentType.SALE_ITEM_CORRECTION_INCREASE
                if is_increase
                else AdjustmentType.SALE_ITEM_CORRECTION_DECREASE
            ),
            InvoiceItemAdjustmentType.SALE_ITEM_DECREASE: (
                AdjustmentType.SALE_ITEM_CORRECTION_INCREASE
                if is_increase
                else AdjustmentType.SALE_ITEM_CORRECTION_DECREASE
            ),
        }

        adj_type = adj_type_map[self.type]
        logger.debug(
            f"Adjustment type mapped | input_type={self.type} | "
            f"output_type={adj_type} | is_increase={is_increase}"
        )

        adj = Adjustment(
            operation=self.operation,
            type=adj_type,
            amount=abs(total_delta).quantize(MONEY_QUANTUM),
            reason=self.reason,
            date=self.date,
            officer=self.officer,
        )
        adj.full_clean()
        logger.debug("Adjustment validation passed")
        adj.save()  # creates issuance transaction via LinkedIssuanceTransactionMixin
        logger.debug(f"Adjustment saved | adjustment_pk={adj.pk}")

        self.adjustment = adj
        self.save(update_fields=["adjustment"])
        logger.debug(
            f"InvoiceItemAdjustment finalized | item_adjustment_pk={self.pk} | "
            f"adjustment_pk={adj.pk}"
        )

    @classmethod
    def create_from_item_changes(
        cls, operation, changed_items_data, reason, date, officer
    ):
        """
        Create an ``InvoiceItemAdjustment`` (and its lines) from a list of
        changed-item dicts, then finalize it.

        ``changed_items_data`` entries are dicts with ``item``,
        ``new_quantity`` and ``new_unit_price`` (either may be ``None`` when the
        other field changed). Must be called inside an atomic block. Returns the
        created ``InvoiceItemAdjustment``.
        """
        # Determine the item adjustment type based on operation type
        if operation.operation_type == OperationType.PURCHASE:
            item_adj_type = InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE
        else:  # SALE
            item_adj_type = InvoiceItemAdjustmentType.SALE_ITEM_INCREASE

        item_adj = cls(
            operation=operation,
            type=item_adj_type,
            reason=reason,
            date=date,
            officer=officer,
        )
        item_adj.full_clean()
        item_adj.save()

        # All lines are written by the same action that created the item
        # adjustment — one shared batch, origin AUTO.
        line_batch = InvoiceItemAdjustmentLine.next_batch_number(item_adj)
        for changed_item_data in changed_items_data:
            line = InvoiceItemAdjustmentLine(
                adjustment=item_adj,
                invoice_item=changed_item_data["item"],
                new_quantity=changed_item_data["new_quantity"],
                new_unit_price=changed_item_data["new_unit_price"],
                batch_number=line_batch,
                origin=Origin.AUTO,
            )
            line.full_clean()
            line.save()

        # Finalize: creates the accounting Adjustment and transaction
        item_adj.finalize()
        return item_adj

    def reverse(self, officer, date, reason=""):
        """
        Reverse the item adjustment:
        1. Reverse the linked Adjustment (counter-transaction).
        2. Mark this record as reversed via ReversableModel.
        """
        logger.debug(
            f"InvoiceItemAdjustment.reverse() called | item_adjustment_pk={self.pk} | "
            f"adjustment_pk={self.adjustment_id} | officer={officer} | date={date}"
        )

        if self.adjustment is None:
            logger.error(
                f"Cannot reverse un-finalized item adjustment | item_adjustment_pk={self.pk}"
            )
            raise ValidationError(_("Cannot reverse an un-finalized item adjustment."))

        with db_transaction.atomic():
            logger.debug("Reversing linked Adjustment")
            self.adjustment.reverse(
                officer=officer,
                date=date,
                reason=reason,
                _from_item_adjustment=True,
            )
            logger.debug("Linked Adjustment reversed")

            result = super().reverse(officer=officer, date=date, reason=reason)
            logger.debug("InvoiceItemAdjustment reversed successfully")
            return result

    class Meta:
        verbose_name = _("invoice item adjustment")
        verbose_name_plural = _("invoice item adjustments")


class InvoiceItemAdjustmentLine(
    ImmutableMixin,
    BaseModel,
):
    """
    One line of an InvoiceItemAdjustment.

    Records how a single InvoiceItem was changed: price, quantity, or removal.
    The effective quantity/value deltas are computed on the fly.
    """

    _immutable_fields = {
        "adjustment": {},
        "invoice_item": {},
        "new_quantity": {},
        "new_unit_price": {},
    }

    adjustment = models.ForeignKey(
        InvoiceItemAdjustment,
        # PROTECT, not CASCADE: delete() only soft-deletes, so the parent item
        # adjustment can't be removed while its lines still exist.
        on_delete=models.PROTECT,
        related_name="lines",
        verbose_name=_("item adjustment"),
    )
    invoice_item = models.ForeignKey(
        "app_inventory.InvoiceItem",
        on_delete=models.PROTECT,
        related_name="item_adjustment_lines",
        verbose_name=_("invoice item"),
    )
    new_quantity = models.DecimalField(
        _("new quantity"),
        max_digits=12,
        decimal_places=QUANTITY_PLACES,
        null=True,
        blank=True,
    )
    new_unit_price = models.DecimalField(
        _("new unit price"),
        max_digits=17,
        decimal_places=MONEY_PLACES,
        null=True,
        blank=True,
    )

    #: Batch number within the item adjustment: lines created in one action
    #: share the number (1, 2, 3, ...).
    batch_number = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
        help_text=_(
            "Sequential batch number within the item adjustment (1, 2, 3, ...). "
            "Lines created in one action share the number; one created on "
            "its own is a batch of one."
        ),
    )
    #: AUTO = written with the item adjustment, MANUAL = a later action.
    origin = models.CharField(
        _("origin"),
        max_length=8,
        choices=Origin.choices,
        blank=True,
        editable=False,
        help_text=_(
            "AUTO when written with the item adjustment, MANUAL for later actions."
        ),
    )

    @classmethod
    def _live_next_batch_number(cls, item_adjustment) -> int:
        from django.db.models import Max

        highest = cls.objects.filter(adjustment=item_adjustment).aggregate(
            value=Max("batch_number")
        )["value"]
        return (highest or 0) + 1

    @classmethod
    def next_batch_number(cls, item_adjustment) -> int:
        """Peek the next free batch number for *item_adjustment* (never consumes)."""
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        return counters.peek_number(
            counters.concrete_ct_id(type(item_adjustment)),
            item_adjustment.pk,
            0,
            NumberCounter.Kind.ITEM_ADJUSTMENT_LINE_BATCH,
            live_next=cls._live_next_batch_number(item_adjustment),
        )

    def _prepare_batch_number(self) -> None:
        from apps.app_base import counters
        from apps.app_base.models import NumberCounter

        if self.adjustment_id is None:
            return
        ct_id = counters.concrete_ct_id(type(self.adjustment))
        if self.batch_number is None:
            if self._state.adding:
                self.batch_number = counters.allocate_number(
                    ct_id,
                    self.adjustment_id,
                    0,
                    NumberCounter.Kind.ITEM_ADJUSTMENT_LINE_BATCH,
                    live_next=type(self)._live_next_batch_number(self.adjustment),
                )
        else:
            counters.sync_number(
                ct_id,
                self.adjustment_id,
                0,
                NumberCounter.Kind.ITEM_ADJUSTMENT_LINE_BATCH,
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

    @property
    def quantity_delta(self) -> Decimal:
        """Change from the before-effective quantity (previous adjustments
        applied) to the new quantity, or zero if quantity unchanged."""
        if self.new_quantity is None:
            return Decimal("0")
        before = self._before_effective_quantity()
        return self.new_quantity - before

    @property
    def value_delta(self) -> Decimal:
        """Positive = invoice total increased; negative = decreased.

        Calculated from the before-effective state (prior adjustments
        applied) rather than the original invoice item values, so that
        multiple sequential adjustments each report only their own
        incremental change.
        """
        item = self.invoice_item
        before_qty = self._before_effective_quantity()
        before_price = self._before_effective_unit_price()
        new_qty = self.new_quantity if self.new_quantity is not None else before_qty
        new_price = (
            self.new_unit_price if self.new_unit_price is not None else before_price
        )
        return (new_qty * new_price) - (before_qty * before_price)

    # ------------------------------------------------------------------
    # Helpers: before-effective values (state prior to this adjustment)
    # ------------------------------------------------------------------

    def _before_effective_quantity(self) -> Decimal:
        """The effective quantity on the invoice item **before** this adjustment
        line is applied — i.e. the most recent ``new_quantity`` from a
        non-reversed adjustment line that was created *before* this one, or
        the original ``invoice_item.quantity`` if none."""
        qs = self.invoice_item.item_adjustment_lines.filter(
            adjustment__reversed_by__isnull=True,
            new_quantity__isnull=False,
        )
        # A brand-new (unsaved) line has pk=None; it is not yet in the DB,
        # so the pk__lt filter must be omitted to avoid "Cannot use None as
        # a query value".
        if self.pk is not None:
            qs = qs.filter(pk__lt=self.pk)
        last_qty = qs.order_by("-pk").values_list("new_quantity", flat=True).first()
        return last_qty if last_qty is not None else self.invoice_item.quantity

    def _before_effective_unit_price(self) -> Decimal:
        """The effective unit price on the invoice item **before** this adjustment
        line is applied — i.e. the most recent ``new_unit_price`` from a
        non-reversed adjustment line that was created *before* this one, or
        the original ``invoice_item.unit_price`` if none."""
        qs = self.invoice_item.item_adjustment_lines.filter(
            adjustment__reversed_by__isnull=True,
            new_unit_price__isnull=False,
        )
        # See _before_effective_quantity(): pk is None on a new, unsaved line.
        if self.pk is not None:
            qs = qs.filter(pk__lt=self.pk)
        last_price = qs.order_by("-pk").values_list("new_unit_price", flat=True).first()
        return last_price if last_price is not None else self.invoice_item.unit_price

    def clean(self):
        """Validate the line fields and enforce the VA3 moved-quantity guard."""
        # Sale/Purchase spec VA3 — "new qty ≥ already moved": an item may not be
        # shrunk below the quantity that has already been moved (delivered for
        # SALE, received for PURCHASE). Item adjustments remain purely financial
        # (no product/movement re-sync since the "Flatten products / Deferred
        # movement" refactor), so the moved quantity is read from the active
        # movement lines only — see ``Operation.get_items_data``.
        if self.new_quantity is None and self.new_unit_price is None:
            raise ValidationError(
                _("At least one of new_quantity or new_unit_price must be set.")
            )
        # Ensure the item belongs to the same operation
        try:
            item_op = self.invoice_item.operation
        except Exception:
            item_op = None
        if item_op is not None and item_op != self.adjustment.operation:
            raise ValidationError(
                _("The invoice item does not belong to the adjustment's operation.")
            )
        # VA3: new quantity must not be less than the already-moved quantity.
        if self.new_quantity is not None:
            from django.db.models import Sum

            from apps.app_inventory.stock import active_lines_for_item

            moved = quantize_quantity(
                active_lines_for_item(self.invoice_item).aggregate(
                    total=Sum("quantity")
                )["total"]
            ) or Decimal("0")
            if self.new_quantity < moved:
                raise ValidationError(
                    _(
                        "New quantity (%(new)s) cannot be less than the already-moved "
                        "quantity (%(moved)s) for '%(item)s'. Reverse the movements "
                        "first, then adjust the quantity."
                    )
                    % {
                        "new": self.new_quantity,
                        "moved": moved,
                        "item": self.invoice_item.product_template.name,
                    }
                )
        return super().clean()

    def save(self, *args, **kwargs):
        """Save the adjustment line with debug logging."""
        logger.debug(
            f"InvoiceItemAdjustmentLine.save() | pk={self.pk} | "
            f"adjustment_pk={self.adjustment_id} | invoice_item_pk={self.invoice_item_id} | "
            f"quantity_delta={(float(self.quantity_delta) if self.quantity_delta else None)} | "
            f"value_delta={(float(self.value_delta) if self.value_delta else None)}"
        )
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = _("invoice item adjustment line")
        verbose_name_plural = _("invoice item adjustment lines")


# ---------------------------------------------------------------------------
# Expense-line-basis adjustment
# ---------------------------------------------------------------------------


class ExpenseLineAdjustmentKind(models.TextChoices):
    """What happened to the expense line in one line adjustment row."""

    ADDED = "ADDED", _("Line added")
    EDITED = "EDITED", _("Line amount changed")
    REMOVED = "REMOVED", _("Line removed")


class ExpenseLineAdjustment(
    ImmutableMixin,
    OfficerMixin,
    ReversableModel,
    BaseModel,
):
    """One line-level change to an Expense operation with its accounting side.

    A single row records exactly one change to an :class:`ExpenseLine` — the
    line was added, its amount changed, or it was removed — and is linked 1:1
    to the accounting :class:`Adjustment` that carries the net delta into the
    operation's ``effective_amount`` and the ledger. ``ExpenseLine.amount``
    stays immutable; the line's ``effective_amount`` applies the newest active
    row on top of it (a reversed ADD zeroes the line because its base amount
    was never part of the original operation).

    Several changes submitted together (a future multi-line form) each get
    their own row and linked :class:`Adjustment`, share one ``batch_number``,
    and are applied atomically by :meth:`apply_changes`.
    """

    _immutable_fields = {
        "operation": {},
        "expense_line": {},
        "kind": {},
        "previous_amount": {},
        "new_amount": {},
        "delta": {},
    }

    kind = models.CharField(
        _("kind"), max_length=10, choices=ExpenseLineAdjustmentKind.choices
    )
    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="expense_line_adjustments",
        verbose_name=_("operation"),
    )
    expense_line = models.ForeignKey(
        "app_operation.ExpenseLine",
        on_delete=models.PROTECT,
        related_name="line_adjustments",
        verbose_name=_("expense line"),
    )
    # Populated by finalize() after the row is saved.
    adjustment = models.OneToOneField(
        Adjustment,
        # PROTECT, not SET_NULL: the link stays a protected dependency.
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="expense_line_adjustment",
        verbose_name=_("accounting adjustment"),
    )
    previous_amount = models.DecimalField(
        _("previous amount"), max_digits=22, decimal_places=MONEY_PLACES
    )
    new_amount = models.DecimalField(
        _("new amount"), max_digits=22, decimal_places=MONEY_PLACES
    )
    delta = models.DecimalField(
        _("delta"), max_digits=22, decimal_places=MONEY_PLACES
    )
    reason = models.TextField(_("reason"), blank=True)
    date = models.DateField(_("date"))
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="expense_line_adjustments_supervised",
        verbose_name=_("officer"),
    )
    #: Batch number within the operation: rows created in one action share
    #: the number (1, 2, 3, ...).
    batch_number = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
        help_text=_(
            "Sequential batch number within the operation (1, 2, 3, ...). "
            "Changes created in one action share the number; one created on "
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
            NumberCounter.Kind.ADJUSTMENT_BATCH,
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
                    NumberCounter.Kind.ADJUSTMENT_BATCH,
                    live_next=type(self)._live_next_batch_number(self.operation),
                )
        else:
            counters.sync_number(
                counters.operation_scope_ct(),
                self.operation_id,
                0,
                NumberCounter.Kind.ADJUSTMENT_BATCH,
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

    def clean(self):
        """Validate operation, line ownership, entry date and amount shape."""
        from apps.app_entity.models import validate_entry_dates

        if self.operation_id and self.operation.operation_type != OperationType.EXPENSE:
            raise ValidationError(
                _("Expense line adjustments are only allowed on Expense operations.")
            )
        if self.date is not None and self.operation_id:
            op = self.operation
            validate_entry_dates((op.source, op.destination), self.date)
        if (
            self.expense_line_id
            and self.operation_id
            and self.expense_line.operation_id != self.operation_id
        ):
            raise ValidationError(
                _("The expense line does not belong to this operation.")
            )
        if (
            self.kind is None
            or self.previous_amount is None
            or self.new_amount is None
            or self.delta is None
        ):
            return super().clean()

        if self.kind == ExpenseLineAdjustmentKind.ADDED:
            if self.previous_amount != 0 or self.new_amount <= 0:
                raise ValidationError(
                    _("An added line must start at zero and have a positive new amount.")
                )
            if self.delta != self.new_amount:
                raise ValidationError(
                    _("An added line's delta must equal its new amount.")
                )
        elif self.kind == ExpenseLineAdjustmentKind.EDITED:
            if self.previous_amount <= 0 or self.new_amount <= 0:
                raise ValidationError(
                    _("An edited line must have positive previous and new amounts.")
                )
            if self.delta != self.new_amount - self.previous_amount:
                raise ValidationError(
                    _("An edited line's delta must equal new minus previous amount.")
                )
            if self.delta == 0:
                raise ValidationError(
                    _("An edited line's delta must be non-zero.")
                )
        elif self.kind == ExpenseLineAdjustmentKind.REMOVED:
            if self.previous_amount <= 0 or self.new_amount != 0:
                raise ValidationError(
                    _("A removed line must end at zero with a positive previous amount.")
                )
            if self.delta != -self.previous_amount:
                raise ValidationError(
                    _("A removed line's delta must negate its previous amount.")
                )
        return super().clean()

    def finalize(self):
        """Create the linked accounting :class:`Adjustment` and link it back.

        Must be called inside the atomic block that created the row.
        """
        if self.adjustment_id is not None:
            raise ValidationError(
                _("This expense line adjustment has already been finalized.")
            )
        if self.delta == 0:
            raise ValidationError(_("Net adjustment is zero — nothing to record."))

        if self.delta > 0:
            adj_type = AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE
        else:
            adj_type = AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE

        adj = Adjustment(
            operation=self.operation,
            type=adj_type,
            amount=abs(self.delta),
            reason=self.reason,
            date=self.date,
            officer=self.officer,
        )
        adj.full_clean()
        adj.save()
        self.adjustment = adj
        self.save(update_fields=["adjustment"])

    def _reverse_adjustment(self):
        """Reversal mirrors have no accounting Adjustment of their own."""
        return None

    def reverse(self, officer, date=None, reason=""):
        """Reverse the linked accounting adjustment then this document."""
        if self.adjustment_id is None:
            raise ValidationError(
                _("Cannot reverse an un-finalized expense line adjustment.")
            )
        date = date or timezone.now().date()
        with db_transaction.atomic():
            self.adjustment.reverse(
                officer=officer,
                date=date,
                reason=reason or "",
                _from_expense_line_adjustment=True,
            )
            return super().reverse(officer=officer, date=date, reason=reason)

    @classmethod
    def _validate_operation(cls, operation):
        if operation.operation_type != OperationType.EXPENSE:
            raise ValidationError(
                _("Expense line adjustments are only allowed on Expense operations.")
            )
        if operation.is_reversed or operation.is_reversal:
            raise ValidationError(
                _("Cannot adjust the lines of a reversed or reversal operation.")
            )

    @classmethod
    def _validate_expense_line(cls, operation, expense_line):
        if expense_line is None or expense_line.operation_id != operation.pk:
            raise ValidationError(
                _("The expense line does not belong to this operation.")
            )

    @staticmethod
    def _clean_amount(amount) -> Decimal:
        try:
            value = quantize_money(Decimal(str(amount)))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError(
                _("Amount should be positive, got %(amount)s") % {"amount": amount}
            )
        if value is None or value <= 0:
            raise ValidationError(
                _("Amount should be positive, got %(amount)s") % {"amount": amount}
            )
        return value

    @classmethod
    def _add_line(
        cls,
        operation,
        *,
        description,
        category,
        amount,
        officer,
        reason,
        date,
        batch_number,
    ):
        from apps.app_entity.models.category import FinancialCategory
        from apps.app_operation.models.expense_line import ExpenseLine

        description = (description or "").strip()
        if not description:
            raise ValidationError(_("Expense line description is required."))
        if category is None:
            raise ValidationError(_("Expense line category is required."))
        linked = FinancialCategory.objects.filter(
            pk=category.pk,
            entities_relations__entity=operation.source,
            entities_relations__is_active=True,
        ).exists()
        if not linked:
            raise ValidationError(
                _("Select a category linked to the expense project.")
            )
        amount = cls._clean_amount(amount)

        line = ExpenseLine(
            operation=operation,
            description=description,
            category=category,
            amount=amount,
            batch_number=ExpenseLine.next_batch_number(operation),
            origin=Origin.MANUAL,
        )
        line.save()

        row = cls(
            operation=operation,
            expense_line=line,
            kind=ExpenseLineAdjustmentKind.ADDED,
            previous_amount=Decimal("0.0000"),
            new_amount=amount,
            delta=amount,
            reason=reason,
            date=date,
            officer=officer,
            batch_number=batch_number,
        )
        row.save()
        row.finalize()
        return row

    @classmethod
    def _edit_amount(
        cls,
        operation,
        expense_line,
        new_amount,
        *,
        officer,
        reason,
        date,
        batch_number,
    ):
        cls._validate_expense_line(operation, expense_line)
        current = expense_line.effective_amount
        if current <= 0:
            raise ValidationError(
                _("Cannot change the amount of a removed expense line.")
            )
        new_amount = cls._clean_amount(new_amount)
        if new_amount == current:
            raise ValidationError(
                _("The new amount must differ from the current amount.")
            )
        row = cls(
            operation=operation,
            expense_line=expense_line,
            kind=ExpenseLineAdjustmentKind.EDITED,
            previous_amount=current,
            new_amount=new_amount,
            delta=quantize_money(new_amount - current),
            reason=reason,
            date=date,
            officer=officer,
            batch_number=batch_number,
        )
        row.save()
        row.finalize()
        return row

    @classmethod
    def _remove_line(
        cls,
        operation,
        expense_line,
        *,
        officer,
        reason,
        date,
        batch_number,
    ):
        cls._validate_expense_line(operation, expense_line)
        current = expense_line.effective_amount
        if current <= 0:
            raise ValidationError(_("The expense line is already removed."))
        row = cls(
            operation=operation,
            expense_line=expense_line,
            kind=ExpenseLineAdjustmentKind.REMOVED,
            previous_amount=current,
            new_amount=Decimal("0.0000"),
            delta=quantize_money(-current),
            reason=reason,
            date=date,
            officer=officer,
            batch_number=batch_number,
        )
        row.save()
        row.finalize()
        return row

    @classmethod
    def apply_changes(cls, operation, changes, *, officer, reason="", date=None):
        """Apply one or more line changes atomically.

        *changes* is an iterable of dicts:

        - ``{"action": "add", "description": ..., "category": ..., "amount": ...}``
        - ``{"action": "edit", "expense_line": ..., "amount": ...}``
        - ``{"action": "remove", "expense_line": ...}``

        Each change creates its own ``ExpenseLineAdjustment`` and linked
        accounting ``Adjustment``; all rows share one ``batch_number``. Any
        failure rolls the whole batch back.
        """
        cls._validate_operation(operation)
        changes = list(changes)
        if not changes:
            raise ValidationError(_("At least one expense line change is required."))
        date = date or timezone.now().date()

        with db_transaction.atomic():
            batch_number = cls.next_batch_number(operation)
            rows = []
            for change in changes:
                action = change.get("action")
                if action == "add":
                    rows.append(
                        cls._add_line(
                            operation,
                            description=change.get("description"),
                            category=change.get("category"),
                            amount=change.get("amount"),
                            officer=officer,
                            reason=reason,
                            date=date,
                            batch_number=batch_number,
                        )
                    )
                elif action == "edit":
                    rows.append(
                        cls._edit_amount(
                            operation,
                            change.get("expense_line"),
                            change.get("amount"),
                            officer=officer,
                            reason=reason,
                            date=date,
                            batch_number=batch_number,
                        )
                    )
                elif action == "remove":
                    rows.append(
                        cls._remove_line(
                            operation,
                            change.get("expense_line"),
                            officer=officer,
                            reason=reason,
                            date=date,
                            batch_number=batch_number,
                        )
                    )
                else:
                    raise ValidationError(
                        _("Unknown expense line change action: %(action)s.")
                        % {"action": action}
                    )
            return rows

    @classmethod
    def add_line(
        cls,
        operation,
        *,
        description,
        category,
        amount,
        officer,
        reason="",
        date=None,
    ):
        """Add a new expense line and record its matching increase adjustment."""
        return cls.apply_changes(
            operation,
            [
                {
                    "action": "add",
                    "description": description,
                    "category": category,
                    "amount": amount,
                }
            ],
            officer=officer,
            reason=reason,
            date=date,
        )[0]

    @classmethod
    def edit_amount(
        cls,
        operation,
        expense_line,
        new_amount,
        *,
        officer,
        reason="",
        date=None,
    ):
        """Change an expense line's effective amount via a delta adjustment."""
        return cls.apply_changes(
            operation,
            [
                {
                    "action": "edit",
                    "expense_line": expense_line,
                    "amount": new_amount,
                }
            ],
            officer=officer,
            reason=reason,
            date=date,
        )[0]

    @classmethod
    def remove_line(cls, operation, expense_line, *, officer, reason="", date=None):
        """Remove an expense line (effective amount 0) via a decrease adjustment."""
        return cls.apply_changes(
            operation,
            [{"action": "remove", "expense_line": expense_line}],
            officer=officer,
            reason=reason,
            date=date,
        )[0]

    def __str__(self):
        return f"Expense line adjustment #{self.pk} ({self.kind})"

    class Meta:
        verbose_name = _("expense line adjustment")
        verbose_name_plural = _("expense line adjustments")
