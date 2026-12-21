 
"""Models for the adjustment app.

Defines the adjustment-type catalog (:class:`AdjustmentType`), the
:class:`Adjustment` model for accounting adjustments on PURCHASE / SALE /
EXPENSE operations, the :class:`InvoiceItemAdjustment` model used to correct
individual invoice items (quantity / unit price), and the
:class:`ExpenseLineAdjustment` model used to add/edit/remove expense lines.
Includes immutability, reversal and ledger-entry behaviour.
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
from apps.app_base.fields import BusinessDateTimeField
from apps.app_base.line_contract import BatchNumberMixin, LineAdjustmentMixin
from apps.app_base.logging_utils import audit_logger, logger
from apps.app_base.mixins import (
    AmountCleanMixin,
    ImmutableMixin,
    LinkedIssuanceTransactionMixin,
    OfficerMixin,
)
from apps.app_base.models import BaseModel, NumberCounter, ReversableModel
from apps.app_base.money import (
    MONEY_PLACES,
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
    # ADJUSTMENT HEADER TYPES (generic, one active header per operation)
    # ==========================
    PURCHASE_ADJUSTMENT_INCREASE = "PUR_HEAD_INC", _(
        "Purchase: Adjustment (Increase)"
    )
    PURCHASE_ADJUSTMENT_DECREASE = "PUR_HEAD_DEC", _(
        "Purchase: Adjustment (Decrease)"
    )
    SALE_ADJUSTMENT_INCREASE = "SALE_HEAD_INC", _("Sale: Adjustment (Increase)")
    SALE_ADJUSTMENT_DECREASE = "SALE_HEAD_DEC", _("Sale: Adjustment (Decrease)")
    EXPENSE_ADJUSTMENT_INCREASE = "EXP_HEAD_INC", _("Expense: Adjustment (Increase)")
    EXPENSE_ADJUSTMENT_DECREASE = "EXP_HEAD_DEC", _("Expense: Adjustment (Decrease)")

    # ==========================
    # PROPERTIES
    # ==========================

    @classmethod
    def header_type_for(cls, operation_type, is_increase):
        """Return the generic header type for *operation_type* and direction."""
        mapping = {
            OperationType.PURCHASE: (
                cls.PURCHASE_ADJUSTMENT_INCREASE,
                cls.PURCHASE_ADJUSTMENT_DECREASE,
            ),
            OperationType.SALE: (
                cls.SALE_ADJUSTMENT_INCREASE,
                cls.SALE_ADJUSTMENT_DECREASE,
            ),
            OperationType.EXPENSE: (
                cls.EXPENSE_ADJUSTMENT_INCREASE,
                cls.EXPENSE_ADJUSTMENT_DECREASE,
            ),
        }
        pair = mapping.get(operation_type)
        if pair is None:
            return None
        return pair[0] if is_increase else pair[1]

    @classmethod
    def is_header(cls, tp):
        """True for the six generic header types."""
        return tp in (
            cls.PURCHASE_ADJUSTMENT_INCREASE,
            cls.PURCHASE_ADJUSTMENT_DECREASE,
            cls.SALE_ADJUSTMENT_INCREASE,
            cls.SALE_ADJUSTMENT_DECREASE,
            cls.EXPENSE_ADJUSTMENT_INCREASE,
            cls.EXPENSE_ADJUSTMENT_DECREASE,
        )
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
            AdjustmentType.PURCHASE_ADJUSTMENT_DECREASE,
            AdjustmentType.SALE_ADJUSTMENT_DECREASE,
            AdjustmentType.EXPENSE_ADJUSTMENT_DECREASE,
        )


class InvoiceItemAdjustmentType(models.TextChoices):
    """Per-invoice-item correction directions for PURCHASE / SALE.

    Mirrors the ``*_ITEM_*`` values of :class:`AdjustmentType` for
    :class:`~apps.app_adjustment.models.InvoiceItemAdjustment` rows.
    """

    PURCHASE_ITEM_INCREASE = "PUR_ITEM_INC", _("Purchase Item: Increase")
    PURCHASE_ITEM_DECREASE = "PUR_ITEM_DEC", _("Purchase Item: Decrease")
    SALE_ITEM_INCREASE = "SALE_ITEM_INC", _("Sale Item: Increase")
    SALE_ITEM_DECREASE = "SALE_ITEM_DEC", _("Sale Item: Decrease")


class InvoiceItemAdjustmentKind(models.TextChoices):
    """Whether the row added a new invoice item or edited an existing one."""

    ADDED = "ADDED", _("Item added")
    EDITED = "EDITED", _("Item edited")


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
    date = BusinessDateTimeField(_("date"))
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="adjustments_supervised",
        verbose_name=_("officer"),
    )
    #: Local active marker: the single live header for its operation.
    is_active = models.BooleanField(_("active"), default=True, editable=False)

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

    @property
    def signed_amount(self):
        """Positive for increases, negative for reductions."""
        return -self.amount if self.is_reduction else self.amount

    @property
    def line_adjustment(self):
        """The linked line-adjustment document (item or expense), if any.

        Kept as a compatibility shim; audit rows now link to the operation
        rather than 1:1 to the header.
        """
        return getattr(self, "item_adjustment", None) or getattr(
            self, "expense_line_adjustment", None
        )

    def _reverse_is_active(self):
        """Reversal mirrors are never active."""
        return False

    def reverse(self, officer, date=None, reason=None, _internal=False):
        """Reverse this header.

        A service-managed header is reversed by the adjustment service during
        reverse-and-replace; standalone headers (no active audit lines) may be
        reversed directly.
        """
        if not _internal and self.operation_id:
            has_audit = (
                self.operation.item_adjustments.filter(is_active=True).exists()
                or self.operation.expense_line_adjustments.filter(
                    is_active=True
                ).exists()
                or self.operation.price_adjustments.filter(is_active=True).exists()
            )
            if has_audit and self.is_active:
                raise ValidationError(
                    _(
                        "This adjustment is the operation's current aggregate. "
                        "Reverse the active line/price adjustment instead."
                    )
                )
        result = super().reverse(officer=officer, date=date, reason=reason)
        if self.is_active:
            self.is_active = False
            self.save(update_fields=["is_active"])
        return result

    class Meta:
        verbose_name = _("adjustment")
        verbose_name_plural = _("adjustments")
        constraints = [
            models.UniqueConstraint(
                fields=["operation"],
                condition=models.Q(is_active=True),
                name="unique_active_operation_adjustment",
            ),
        ]


# ---------------------------------------------------------------------------
# InvoiceItem-basis adjustment
# ---------------------------------------------------------------------------


class InvoiceItemAdjustment(
    LineAdjustmentMixin,
    ImmutableMixin,
    OfficerMixin,
    ReversableModel,
    BaseModel,
):
    """One line-level correction to an InvoiceItem on a PURCHASE or SALE.

    A single row records exactly one item change (new quantity and/or new unit
    price) and is linked 1:1 to the accounting :class:`Adjustment` that carries
    the signed delta into the operation's ``effective_amount`` and the ledger.
    Several items changed in one UI submit each get their own row and
    :class:`Adjustment`, share one ``batch_number``, and are applied atomically
    by :meth:`apply_changes`.
    """

    _line_fk_field = "invoice_item"
    _batch_counter_kind = NumberCounter.Kind.ADJUSTMENT_BATCH
    _adjustment_type_map = {
        OperationType.PURCHASE: (
            AdjustmentType.PURCHASE_ITEM_CORRECTION_INCREASE,
            AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE,
        ),
        OperationType.SALE: (
            AdjustmentType.SALE_ITEM_CORRECTION_INCREASE,
            AdjustmentType.SALE_ITEM_CORRECTION_DECREASE,
        ),
    }
    _already_finalized_message = _(
        "This item adjustment has already been finalized."
    )
    _unfinalized_reverse_message = _(
        "Cannot reverse an un-finalized item adjustment."
    )

    _immutable_fields = {
        "operation": {},
        "invoice_item": {},
        "kind": {},
        "type": {},
        "new_quantity": {},
        "new_unit_price": {},
    }

    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="item_adjustments",
        verbose_name=_("operation"),
    )
    kind = models.CharField(
        _("kind"),
        max_length=10,
        choices=InvoiceItemAdjustmentKind.choices,
        default=InvoiceItemAdjustmentKind.EDITED,
    )
    invoice_item = models.ForeignKey(
        "app_inventory.InvoiceItem",
        on_delete=models.PROTECT,
        related_name="item_adjustments",
        verbose_name=_("invoice item"),
    )
    type = models.CharField(
        _("type"), max_length=20, choices=InvoiceItemAdjustmentType.choices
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
    reason = models.TextField(_("reason"), blank=True)
    date = BusinessDateTimeField(_("date"))
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="item_adjustments_supervised",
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
    #: Local active marker: at most one active row per invoice item.
    is_active = models.BooleanField(_("active"), default=True, editable=False)

    @property
    def baseline_quantity(self) -> Decimal:
        """Baseline quantity before any active adjustment (0 for added items)."""
        if self.kind == InvoiceItemAdjustmentKind.ADDED:
            return Decimal("0")
        if self.invoice_item_id and self.invoice_item.has_addition_rows:
            return Decimal("0")
        return self.invoice_item.quantity if self.invoice_item_id else Decimal("0")

    @property
    def baseline_unit_price(self) -> Decimal:
        """Baseline unit price before any active adjustment (0 for added items)."""
        if self.kind == InvoiceItemAdjustmentKind.ADDED:
            return Decimal("0")
        if self.invoice_item_id and self.invoice_item.has_addition_rows:
            return Decimal("0")
        return self.invoice_item.unit_price if self.invoice_item_id else Decimal("0")

    @property
    def target_quantity(self) -> Decimal:
        """Complete target quantity attribute for an active snapshot."""
        if self.new_quantity is not None:
            return self.new_quantity
        return self.baseline_quantity

    @property
    def target_unit_price(self) -> Decimal:
        """Complete target unit price attribute for an active snapshot."""
        if self.new_unit_price is not None:
            return self.new_unit_price
        return self.baseline_unit_price

    def _line_delta(self):
        """Signed value delta of this item correction (baseline-relative)."""
        return self.value_delta

    def clean(self):
        """Require a PURCHASE/SALE operation, matching item type and valid change."""
        from apps.app_entity.models import validate_entry_dates

        if self.operation_id:
            op = self.operation
            parties = (getattr(op, "source", None), getattr(op, "destination", None))
            if self._state.adding:
                if self.date is not None:
                    validate_entry_dates(parties, self.date)
            elif self.pk and self.date is not None:
                original_date = (
                    type(self).objects.only("date").get(pk=self.pk).date
                )
                if original_date != self.date:
                    validate_entry_dates(parties, self.date, old_value=original_date)
            if op.operation_type not in (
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
                op.operation_type == OperationType.PURCHASE
                and op.destination.is_world
            ):
                raise ValidationError(
                    _("A purchase from the World cannot be adjusted.")
                )
            purchase_types = (
                InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
                InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            )
            sale_types = (
                InvoiceItemAdjustmentType.SALE_ITEM_INCREASE,
                InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
            )
            if op.operation_type == OperationType.PURCHASE and self.type not in purchase_types:
                raise ValidationError(
                    _("Use a PURCHASE_ITEM_* type for Purchase operations.")
                )
            if op.operation_type == OperationType.SALE and self.type not in sale_types:
                raise ValidationError(
                    _("Use a SALE_ITEM_* type for Sale operations.")
                )
        if (
            self.invoice_item_id
            and self.operation_id
            and self.invoice_item.operation_id != self.operation_id
        ):
            raise ValidationError(
                _("The invoice item does not belong to the adjustment's operation.")
            )
        if self.new_quantity is None and self.new_unit_price is None:
            raise ValidationError(
                _("At least one of new_quantity or new_unit_price must be set.")
            )
        if self.is_active and (self.kind or InvoiceItemAdjustmentKind.EDITED) == InvoiceItemAdjustmentKind.EDITED:
            if self.new_quantity is None or self.new_unit_price is None:
                item = self.invoice_item
                active = (
                    item.item_adjustments.filter(is_active=True)
                    .exclude(pk=self.pk)
                    .first()
                )
                if self.new_quantity is None:
                    self.new_quantity = (
                        active.new_quantity if active is not None else item.adjusted_quantity
                    )
                if self.new_unit_price is None:
                    self.new_unit_price = (
                        active.new_unit_price if active is not None else item.adjusted_unit_price
                    )
        if self.new_quantity is None and self.new_unit_price is None:
            raise ValidationError(
                _("At least one of new_quantity or new_unit_price must be set.")
            )
        kind = self.kind or InvoiceItemAdjustmentKind.EDITED
        if kind == InvoiceItemAdjustmentKind.ADDED:
            if self.new_quantity is None or self.new_unit_price is None:
                raise ValidationError(
                    _("An added item requires both quantity and unit price.")
                )
            if self.new_quantity <= 0 or self.new_unit_price <= 0:
                raise ValidationError(
                    _("An added item requires positive quantity and unit price.")
                )
        if self.invoice_item_id and self.operation_id:
            from apps.app_inventory.models import ProductTemplate

            op = self.operation
            template = self.invoice_item.product_template
            if kind == InvoiceItemAdjustmentKind.EDITED:
                if self.invoice_item.has_addition_rows and not (
                    self.invoice_item.item_adjustments.filter(
                        is_active=True
                    ).exists()
                ):
                    raise ValidationError(
                        _("Cannot adjust a void added item.")
                    )
            if self.new_unit_price is not None and self.new_unit_price <= 0:
                raise ValidationError(_("Unit price must be positive."))
            if self.new_quantity is not None and self.new_quantity > 0:
                min_qty = template.minimum_quantity
                if min_qty and min_qty > 0 and (self.new_quantity % min_qty) != 0:
                    raise ValidationError(
                        _(
                            "Quantity %(qty)s must be a multiple of the minimum "
                            "increment %(min)s for '%(p)s'."
                        )
                        % {
                            "qty": self.new_quantity,
                            "min": min_qty,
                            "p": template,
                        }
                    )
            if (
                op.operation_type == OperationType.SALE
                and template.tracking_mode
                == ProductTemplate.TrackingMode.INDIVIDUAL
                and self.new_quantity is not None
                and self.new_quantity not in (Decimal("0"), Decimal("1"))
            ):
                raise ValidationError(
                    _("Each animal must be sold on its own line with quantity 1.")
                )
        # VA3: new quantity must not be less than the already-moved quantity.
        if self.new_quantity is not None and self.invoice_item_id:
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

    @property
    def quantity_delta(self) -> Decimal:
        """Change from the baseline quantity to the target quantity."""
        return self.target_quantity - self.baseline_quantity

    @property
    def value_delta(self) -> Decimal:
        """Baseline-relative value delta (positive = total increased)."""
        baseline_total = self.baseline_quantity * self.baseline_unit_price
        target_total = self.target_quantity * self.target_unit_price
        return target_total - baseline_total

    def _after_finalize(self):
        """Push a purchase item's effective price onto linked products."""
        self._sync_purchase_product_cost()

    def _after_reverse(self):
        """Restore the previous purchase price on linked products."""
        self._sync_purchase_product_cost()

    def _sync_purchase_product_cost(self):
        """Push a PURCHASE item's effective unit price onto its linked products.

        Purchase price corrections change the carried stock cost; SALE price
        corrections only affect revenue and leave product cost untouched.
        """
        if self.operation.operation_type != OperationType.PURCHASE:
            return
        effective_price = self.invoice_item.adjusted_unit_price
        if effective_price <= 0:
            return
        for product in self.invoice_item.products.all():
            if product.unit_price != effective_price:
                product.unit_price = effective_price
                product.save()

    @classmethod
    def _validate_operation(cls, operation):
        if operation.operation_type not in (OperationType.PURCHASE, OperationType.SALE):
            raise ValidationError(
                _(
                    "Invoice item adjustments are only allowed on Purchase or Sale operations."
                )
            )
        if getattr(operation, "is_reversed", False) or getattr(
            operation, "is_reversal", False
        ):
            raise ValidationError(
                _("Cannot adjust items of a reversed or reversal operation.")
            )
        if (
            operation.operation_type == OperationType.PURCHASE
            and operation.destination.is_world
        ):
            raise ValidationError(_("A purchase from the World cannot be adjusted."))

    @classmethod
    def apply_changes(
        cls,
        operation,
        changed_items_data,
        reason="",
        date=None,
        officer=None,
        new_items_data=None,
    ):
        """Apply item edits and/or additions atomically via the adjustment service."""
        from apps.app_adjustment.services import apply_item_changes

        return apply_item_changes(
            operation,
            list(changed_items_data or []),
            list(new_items_data or []),
            officer=officer,
            reason=reason,
            date=date,
        )

    @classmethod
    def create_from_item_changes(
        cls, operation, changed_items_data, reason, date, officer
    ):
        """Backward-compatible alias for :meth:`apply_changes` (returns rows)."""
        return cls.apply_changes(
            operation,
            changed_items_data,
            reason=reason,
            date=date,
            officer=officer,
        )

    def _validate_reversal_quantity_guard(self):
        """Block reversal when the resulting effective quantity is below moved.

        Reversing a quantity-bearing row restores the quantity from the latest
        prior active row (or the item's base effective quantity; 0 for an
        added item or an ADDED row). If movements already exceed that quantity,
        reversing would leave stock above the contract; the officer must
        reverse the movements first.
        """
        if self.new_quantity is None:
            return
        from django.db.models import Sum

        from apps.app_inventory.stock import active_lines_for_item

        if self.kind == InvoiceItemAdjustmentKind.ADDED:
            effective_after = Decimal("0")
        elif self.invoice_item.has_addition_rows:
            effective_after = Decimal("0")
        else:
            effective_after = self.invoice_item.quantity
        moved = quantize_quantity(
            active_lines_for_item(self.invoice_item).aggregate(
                total=Sum("quantity")
            )["total"]
        ) or Decimal("0")
        if effective_after < moved:
            raise ValidationError(
                _(
                    "Cannot reverse this item adjustment: the resulting quantity "
                    "(%(new)s) would be less than the already-moved quantity "
                    "(%(moved)s) for '%(item)s'. Reverse the movements first, "
                    "then reverse the adjustment."
                )
                % {
                    "new": effective_after,
                    "moved": moved,
                    "item": self.invoice_item.product_template.name,
                }
            )

    def _reverse_is_active(self):
        return False

    def _reverse_reason(self):
        return getattr(self, "_mirror_reason", self.reason)

    def reverse(self, officer, date=None, reason=""):
        """Reverse this active audit row and refresh its operation header."""
        from apps.app_adjustment.services import reverse_audit_row

        return reverse_audit_row(self, officer=officer, date=date, reason=reason)

    def __str__(self):
        return f"Invoice item adjustment #{self.pk} ({self.type})"

    class Meta:
        verbose_name = _("invoice item adjustment")
        verbose_name_plural = _("invoice item adjustments")
        constraints = [
            models.UniqueConstraint(
                fields=["invoice_item"],
                condition=models.Q(is_active=True),
                name="unique_active_item_adjustment",
            ),
        ]


# ---------------------------------------------------------------------------
# Expense-line-basis adjustment
# ---------------------------------------------------------------------------


class ExpenseLineAdjustmentKind(models.TextChoices):
    """What happened to the expense line in one line adjustment row."""

    ADDED = "ADDED", _("Line added")
    EDITED = "EDITED", _("Line amount changed")
    REMOVED = "REMOVED", _("Line removed")


class ExpenseLineAdjustment(
    LineAdjustmentMixin,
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

    _line_fk_field = "expense_line"
    _batch_counter_kind = NumberCounter.Kind.ADJUSTMENT_BATCH
    _adjustment_type_map = {
        OperationType.EXPENSE: (
            AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE,
            AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE,
        ),
    }
    _already_finalized_message = _(
        "This expense line adjustment has already been finalized."
    )
    _unfinalized_reverse_message = _(
        "Cannot reverse an un-finalized expense line adjustment."
    )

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
    date = BusinessDateTimeField(_("date"))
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
    #: Local active marker: at most one active row per expense line.
    is_active = models.BooleanField(_("active"), default=True, editable=False)

    def _line_delta(self):
        """Signed amount delta of this expense line change (baseline-relative)."""
        return self.delta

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
    def apply_changes(cls, operation, changes, *, officer, reason="", date=None):
        """Apply one or more line changes atomically via the adjustment service."""
        from apps.app_adjustment.services import apply_expense_changes as _apply

        return _apply(
            operation,
            list(changes),
            officer=officer,
            reason=reason,
            date=date,
        )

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
        """Change an expense line's effective amount via a snapshot adjustment."""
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
        """Remove an expense line (effective amount 0) via a baseline reset."""
        rows = cls.apply_changes(
            operation,
            [{"action": "remove", "expense_line": expense_line}],
            officer=officer,
            reason=reason,
            date=date,
        )
        return rows[0] if rows else None

    def _reverse_is_active(self):
        return False

    def _reverse_reason(self):
        return getattr(self, "_mirror_reason", self.reason)

    def reverse(self, officer, date=None, reason=""):
        """Reverse this active audit row and refresh its operation header."""
        from apps.app_adjustment.services import reverse_audit_row

        return reverse_audit_row(self, officer=officer, date=date, reason=reason)

    def __str__(self):
        return f"Expense line adjustment #{self.pk} ({self.kind})"

    class Meta:
        verbose_name = _("expense line adjustment")
        verbose_name_plural = _("expense line adjustments")
        constraints = [
            models.UniqueConstraint(
                fields=["expense_line"],
                condition=models.Q(is_active=True),
                name="unique_active_expense_line_adjustment",
            ),
        ]


# ---------------------------------------------------------------------------
# Price-total adjustment (sibling audit row)
# ---------------------------------------------------------------------------


class PriceAdjustment(
    BatchNumberMixin,
    ImmutableMixin,
    OfficerMixin,
    ReversableModel,
    BaseModel,
):
    """A signed adjustment of an operation's total without touching its lines.

    At most one active row exists per operation. Each active row is a complete
    absolute snapshot measured against baseline 0: ``previous_amount`` is 0,
    ``new_amount`` is the current signed price adjustment (may be negative),
    and ``delta == new_amount``. The row is audit history; the ledger
    transaction belongs to the operation's single active ``Adjustment`` header.
    """

    _batch_counter_kind = NumberCounter.Kind.ADJUSTMENT_BATCH
    _immutable_fields = {
        "operation": {},
        "kind": {},
        "previous_amount": {},
        "new_amount": {},
        "delta": {},
    }

    kind = models.CharField(_("kind"), max_length=20, choices=AdjustmentType.choices)
    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="price_adjustments",
        verbose_name=_("operation"),
    )
    previous_amount = models.DecimalField(
        _("previous amount"), max_digits=22, decimal_places=MONEY_PLACES, default=Decimal("0")
    )
    new_amount = models.DecimalField(
        _("new amount"), max_digits=22, decimal_places=MONEY_PLACES
    )
    delta = models.DecimalField(
        _("delta"), max_digits=22, decimal_places=MONEY_PLACES
    )
    reason = models.TextField(_("reason"), blank=True)
    date = BusinessDateTimeField(_("date"))
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="price_adjustments_supervised",
        verbose_name=_("officer"),
    )
    batch_number = models.PositiveIntegerField(
        _("batch number"),
        blank=True,
        editable=False,
    )
    origin = models.CharField(
        _("origin"),
        max_length=8,
        choices=Origin.choices,
        blank=True,
        editable=False,
    )
    is_active = models.BooleanField(_("active"), default=True, editable=False)

    @property
    def signed_amount(self):
        return self.new_amount

    def clean(self):
        from apps.app_entity.models import validate_entry_dates

        if self.operation_id:
            op = self.operation
            if op.operation_type not in (
                OperationType.PURCHASE,
                OperationType.SALE,
                OperationType.EXPENSE,
            ):
                raise ValidationError(_("This operation cannot be adjusted."))
            if op.operation_type == OperationType.PURCHASE and op.destination.is_world:
                raise ValidationError(_("A purchase from the World cannot be adjusted."))
            if self.date is not None:
                validate_entry_dates((op.source, op.destination), self.date)
        if self.kind and AdjustmentType.is_item_correction(self.kind):
            raise ValidationError(_("This adjustment kind is not valid for a price adjustment."))
        if (
            self.kind
            and AdjustmentType.is_general(self.kind)
            and not self.reason
        ):
            raise ValidationError(_("Reason is required in general adjustment types."))
        if self.previous_amount is not None and self.new_amount is not None and self.delta is not None:
            if self.delta != quantize_money(self.new_amount - self.previous_amount):
                raise ValidationError(
                    _("A price adjustment's delta must equal new minus previous amount.")
                )
        if self.new_amount is not None and self.new_amount == 0:
            raise ValidationError(_("Net adjustment is zero — nothing to record."))
        return super().clean()

    def _reverse_is_active(self):
        return False

    def _reverse_reason(self):
        return getattr(self, "_mirror_reason", self.reason)

    def reverse(self, officer, date=None, reason=""):
        from apps.app_adjustment.services import reverse_audit_row

        return reverse_audit_row(self, officer=officer, date=date, reason=reason)

    def __str__(self):
        return f"Price adjustment #{self.pk} ({self.kind})"

    class Meta:
        verbose_name = _("price adjustment")
        verbose_name_plural = _("price adjustments")
        constraints = [
            models.UniqueConstraint(
                fields=["operation"],
                condition=models.Q(is_active=True),
                name="unique_active_price_adjustment",
            ),
        ]
