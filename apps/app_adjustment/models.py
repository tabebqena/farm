 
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
    """One line-level correction to an InvoiceItem on a PURCHASE or SALE.

    A single row records exactly one item change (new quantity and/or new unit
    price) and is linked 1:1 to the accounting :class:`Adjustment` that carries
    the signed delta into the operation's ``effective_amount`` and the ledger.
    Several items changed in one UI submit each get their own row and
    :class:`Adjustment`, share one ``batch_number``, and are applied atomically
    by :meth:`apply_changes`.
    """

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
    # Populated by finalize() after the row is saved.
    adjustment = models.OneToOneField(
        Adjustment,
        # PROTECT, not SET_NULL: the link stays a protected dependency.
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="item_adjustment",
        verbose_name=_("accounting adjustment"),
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
    date = models.DateField(_("date"))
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
                        reversed_by__isnull=True,
                        reversal_of__isnull=True,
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
        """Change from the before-effective quantity to the new quantity, or zero."""
        if self.new_quantity is None:
            return Decimal("0")
        before = self._before_effective_quantity()
        return self.new_quantity - before

    @property
    def value_delta(self) -> Decimal:
        """Positive = invoice total increased; negative = decreased.

        Calculated from the before-effective state (prior active adjustments
        applied) rather than the original invoice item values, so sequential
        adjustments each report only their own incremental change.
        """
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
        """Effective quantity before this row: latest prior active row, else base."""
        if self.kind == InvoiceItemAdjustmentKind.ADDED:
            return Decimal("0")
        qs = self.invoice_item.item_adjustments.filter(
            reversed_by__isnull=True,
            reversal_of__isnull=True,
            new_quantity__isnull=False,
        )
        if self.pk is not None:
            qs = qs.filter(pk__lt=self.pk)
        last_qty = qs.order_by("-pk").values_list("new_quantity", flat=True).first()
        if last_qty is not None:
            return last_qty
        if self.invoice_item.has_addition_rows:
            return Decimal("0")
        return self.invoice_item.quantity

    def _before_effective_unit_price(self) -> Decimal:
        """Effective unit price before this row: latest prior active row, else base."""
        if self.kind == InvoiceItemAdjustmentKind.ADDED:
            return Decimal("0")
        qs = self.invoice_item.item_adjustments.filter(
            reversed_by__isnull=True,
            reversal_of__isnull=True,
            new_unit_price__isnull=False,
        )
        if self.pk is not None:
            qs = qs.filter(pk__lt=self.pk)
        last_price = qs.order_by("-pk").values_list("new_unit_price", flat=True).first()
        if last_price is not None:
            return last_price
        if self.invoice_item.has_addition_rows:
            return Decimal("0")
        return self.invoice_item.unit_price

    def finalize(self):
        """Create the linked accounting :class:`Adjustment` for this row."""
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

        total_delta = self.value_delta
        logger.debug(
            f"Delta computed | item_adjustment_pk={self.pk} | total_delta={float(total_delta)}"
        )
        if total_delta == 0:
            logger.error(f"Net adjustment is zero | item_adjustment_pk={self.pk}")
            raise ValidationError(_("Net adjustment is zero — nothing to record."))

        is_increase = total_delta > 0
        if self.operation.operation_type == OperationType.PURCHASE:
            adj_type = (
                AdjustmentType.PURCHASE_ITEM_CORRECTION_INCREASE
                if is_increase
                else AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE
            )
        else:
            adj_type = (
                AdjustmentType.SALE_ITEM_CORRECTION_INCREASE
                if is_increase
                else AdjustmentType.SALE_ITEM_CORRECTION_DECREASE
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
        adj.save()  # creates issuance transaction via LinkedIssuanceTransactionMixin
        self.adjustment = adj
        self.save(update_fields=["adjustment"])
        self._sync_purchase_product_cost()
        logger.debug(
            f"InvoiceItemAdjustment finalized | item_adjustment_pk={self.pk} | "
            f"adjustment_pk={adj.pk}"
        )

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
        """Apply item edits and/or additions atomically.

        Each entry in *changed_items_data* is a dict with ``item``,
        ``new_quantity`` and/or ``new_unit_price`` (either may be ``None``).
        Each entry in *new_items_data* is a dict with ``product_template``,
        ``description``, ``new_quantity`` and ``new_unit_price``. Every changed
        or added item creates its own ``InvoiceItemAdjustment`` row and linked
        accounting ``Adjustment``; all rows share one ``batch_number``.
        """
        cls._validate_operation(operation)
        changes = list(changed_items_data or [])
        additions = list(new_items_data or [])
        if not changes and not additions:
            raise ValidationError(_("At least one item change is required."))
        date = date or timezone.now().date()
        if operation.operation_type == OperationType.PURCHASE:
            inc_type = InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE
            dec_type = InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE
        else:
            inc_type = InvoiceItemAdjustmentType.SALE_ITEM_INCREASE
            dec_type = InvoiceItemAdjustmentType.SALE_ITEM_DECREASE

        with db_transaction.atomic():
            batch_number = cls.next_batch_number(operation)
            rows = []
            for changed in changes:
                row = cls(
                    operation=operation,
                    invoice_item=changed["item"],
                    kind=InvoiceItemAdjustmentKind.EDITED,
                    type=inc_type,
                    new_quantity=changed.get("new_quantity"),
                    new_unit_price=changed.get("new_unit_price"),
                    reason=reason,
                    date=date,
                    officer=officer,
                    batch_number=batch_number,
                )
                if row.value_delta < 0:
                    row.type = dec_type
                row.save()
                row.finalize()
                rows.append(row)

            from apps.app_inventory.models import InvoiceItem

            for added in additions:
                template = added.get("product_template")
                new_qty = added.get("new_quantity")
                new_price = added.get("new_unit_price")
                if template is None:
                    raise ValidationError(_("A product template is required."))
                if (
                    new_qty is None
                    or new_price is None
                    or Decimal(new_qty) <= 0
                    or Decimal(new_price) <= 0
                ):
                    raise ValidationError(
                        _("An added item requires positive quantity and unit price.")
                    )
                new_qty = Decimal(new_qty)
                new_price = Decimal(new_price)
                item = InvoiceItem(
                    operation=operation,
                    product_template=template,
                    description=(added.get("description") or "").strip(),
                    quantity=new_qty,
                    unit_price=new_price,
                    origin=Origin.MANUAL,
                )
                item.save()
                row = cls(
                    operation=operation,
                    invoice_item=item,
                    kind=InvoiceItemAdjustmentKind.ADDED,
                    type=inc_type,
                    new_quantity=new_qty,
                    new_unit_price=new_price,
                    reason=reason,
                    date=date,
                    officer=officer,
                    batch_number=batch_number,
                )
                row.save()
                row.finalize()
                rows.append(row)
            return rows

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

    def _reverse_adjustment(self):
        """Reversal mirrors have no accounting Adjustment of their own."""
        return None

    def _validate_no_later_active_for_item(self):
        """Only the newest active adjustment for an item may be reversed."""
        later_exists = type(self).objects.filter(
            invoice_item_id=self.invoice_item_id,
            pk__gt=self.pk,
            reversed_by__isnull=True,
            reversal_of__isnull=True,
        ).exists()
        if later_exists:
            raise ValidationError(
                _(
                    "This is not the latest adjustment for this item. "
                    "Reverse the later adjustments for this item first."
                )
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
        else:
            prior_qty = (
                type(self).objects.filter(
                    invoice_item_id=self.invoice_item_id,
                    pk__lt=self.pk,
                    reversed_by__isnull=True,
                    reversal_of__isnull=True,
                    new_quantity__isnull=False,
                )
                .order_by("-pk")
                .values_list("new_quantity", flat=True)
                .first()
            )
            if prior_qty is not None:
                effective_after = prior_qty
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

    def reverse(self, officer, date=None, reason=""):
        """Reverse the linked accounting adjustment then this row."""
        logger.debug(
            f"InvoiceItemAdjustment.reverse() called | item_adjustment_pk={self.pk} | "
            f"adjustment_pk={self.adjustment_id} | officer={officer}"
        )
        if self.adjustment_id is None:
            logger.error(
                f"Cannot reverse un-finalized item adjustment | item_adjustment_pk={self.pk}"
            )
            raise ValidationError(_("Cannot reverse an un-finalized item adjustment."))
        if not self.is_reversal and not self.is_reversed:
            self._validate_no_later_active_for_item()
            self._validate_reversal_quantity_guard()
        date = date or timezone.now().date()
        with db_transaction.atomic():
            self.adjustment.reverse(
                officer=officer,
                date=date,
                reason=reason or "",
                _from_item_adjustment=True,
            )
            result = super().reverse(officer=officer, date=date, reason=reason)
            self._sync_purchase_product_cost()
            logger.debug("InvoiceItemAdjustment reversed successfully")
            return result

    def __str__(self):
        return f"Invoice item adjustment #{self.pk} ({self.type})"

    class Meta:
        verbose_name = _("invoice item adjustment")
        verbose_name_plural = _("invoice item adjustments")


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

    def _validate_no_later_active_for_line(self):
        """Only the newest active adjustment for a line may be reversed."""
        later_exists = type(self).objects.filter(
            expense_line_id=self.expense_line_id,
            pk__gt=self.pk,
            reversed_by__isnull=True,
            reversal_of__isnull=True,
        ).exists()
        if later_exists:
            raise ValidationError(
                _(
                    "This is not the latest adjustment for this expense line. "
                    "Reverse the later adjustments for this expense line first."
                )
            )

    def reverse(self, officer, date=None, reason=""):
        """Reverse the linked accounting adjustment then this document."""
        if self.adjustment_id is None:
            raise ValidationError(
                _("Cannot reverse an un-finalized expense line adjustment.")
            )
        if not self.is_reversal and not self.is_reversed:
            self._validate_no_later_active_for_line()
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
