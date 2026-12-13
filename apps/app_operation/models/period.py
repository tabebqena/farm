"""Financial-period model and closed-period guard.

Defines :class:`FinancialPeriod` (an immutable open/closed accounting period per
entity) and :func:`is_date_in_closed_period`, the shared guard that prevents
operations from being dated inside a period that has already been closed.
"""

from datetime import date as date_type
from datetime import timedelta
from decimal import Decimal
from typing import Optional

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q, Sum
from django.utils.translation import gettext_lazy as _

from apps.app_base.mixins import ImmutableMixin
from apps.app_base.models import BaseModel
from apps.app_base.money import quantize_money


def is_date_in_closed_period(entity, value) -> bool:
    """
    Return True if *value* (a date, or a datetime) falls within a closed
    financial period of *entity*.

    A period is "truly closed" when it has an ``end_date`` in the past.  Used
    to block new operations, payments, repayments, movements and adjustments
    whose date lands inside a closed period.  Reversals are intentionally
    exempt (see the callers).
    """
    if entity is None or value is None:
        return False
    from datetime import date as _date

    if isinstance(value, _date):
        day = value
    else:
        day = getattr(value, "date", lambda: None)()
        if day is None:
            return False
    return FinancialPeriod.objects.filter(
        entity=entity,
        end_date__isnull=False,
        end_date__lt=date_type.today(),  # truly closed: end_date in the past
        start_date__lte=day,
        end_date__gt=day,  # half-open interval: day < end_date
    ).exists()


class FinancialPeriod(ImmutableMixin, BaseModel):
    """
    An accounting period for one entity.
    Interval semantics: [start_date, end_date) — start_date is included, end_date is excluded.
    Periods are sequential and non-overlapping per entity.
    A period is "open" while end_date is None or end_date is in the future; it becomes
    "closed" once end_date is set AND end_date is before today.
    Once set, end_date cannot be changed (enforced by ImmutableMixin ALLOW_SET logic).
    amount is a calculated property that derives profit (>0) or loss (<0) for closed project periods.
    """

    _immutable_fields = {
        "entity": {},
        "start_date": {},
        "end_date": {"ALLOW_SET": True, "NULL_VALUES": (None,)},
    }

    entity = models.ForeignKey(
        "app_entity.Entity",
        on_delete=models.PROTECT,
        related_name="financial_periods",
    )
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = _("Financial Period")
        verbose_name_plural = _("Financial Periods")
        ordering = ["entity", "-start_date"]

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def as_of(self) -> date_type:
        """Reference date: end_date if closed, else today."""
        return self.end_date if self.end_date is not None else date_type.today()

    @property
    def amount(self) -> Optional[Decimal]:
        """Profit/loss for this period (only for closed project periods)."""
        if not self.is_closed or not self.entity.is_project:
            return None
        return self.entity.profit_loss(self)

    @property
    def is_closed(self) -> bool:
        """True when the period has ended (end_date set and in the past)."""
        return self.end_date is not None and self.end_date < date_type.today()

    @property
    def can_close(self) -> bool:
        """A period can be closed if it has no end_date set yet."""
        return self.end_date is None

    def closure_warnings(self) -> list[str]:
        """
        Build a list of warning messages about outstanding balances that
        should be reviewed before closing this period.
        """
        warnings: list[str] = []
        if self.receivables > 0:
            warnings.append(
                _("Outstanding receivables: {amount}").format(amount=self.receivables)
            )
        if self.payables > 0:
            warnings.append(
                _("Outstanding payables: {amount}").format(amount=self.payables)
            )
        if self.outstanding_loan_credited > 0:
            warnings.append(
                _("Outstanding loans given: {amount}").format(
                    amount=self.outstanding_loan_credited
                )
            )
        if self.outstanding_loan_received > 0:
            warnings.append(
                _("Outstanding loans received: {amount}").format(
                    amount=self.outstanding_loan_received
                )
            )
        if self.outstanding_worker_advance_paid > 0:
            warnings.append(
                _("Outstanding worker advances paid: {amount}").format(
                    amount=self.outstanding_worker_advance_paid
                )
            )
        if self.outstanding_worker_advance_received > 0:
            warnings.append(
                _("Outstanding worker advances received: {amount}").format(
                    amount=self.outstanding_worker_advance_received
                )
            )
        return warnings

    @property
    def is_profit(self) -> bool:
        """True when this closed period shows a profit."""
        return self.amount is not None and self.amount > Decimal("0.00")

    @property
    def is_loss(self) -> bool:
        """True when this closed period shows a loss."""
        return self.amount is not None and self.amount < Decimal("0.00")

    # ------------------------------------------------------------------
    # Balance-sheet snapshots (as of end_date)
    # ------------------------------------------------------------------

    def _incoming_tx_sum(self, types, date_lte=None) -> Decimal:
        """
        Sum incoming transactions of the given types into entity's fund.
        Reversed and reversal transactions are included so that cross-period
        reversals are counted in the period they actually occurred in.
        """
        from apps.app_transaction.models import Transaction

        filters: dict = dict(
            target=self.entity,
            type__in=types,
        )
        if date_lte is not None:
            filters["date__date__lte"] = date_lte
        return quantize_money(
            Transaction.objects.filter(**filters).aggregate(total=Sum("amount"))[
                "total"
            ]
        ) or Decimal("0.00")

    def _outgoing_tx_sum(self, types, date_lte=None) -> Decimal:
        """
        Sum outgoing transactions of the given types from entity's fund.
        Reversed and reversal transactions are included so that cross-period
        reversals are counted in the period they actually occurred in.
        """
        from apps.app_transaction.models import Transaction

        filters: dict = dict(
            source=self.entity,
            type__in=types,
        )
        if date_lte is not None:
            filters["date__date__lte"] = date_lte
        return quantize_money(
            Transaction.objects.filter(**filters).aggregate(total=Sum("amount"))[
                "total"
            ]
        ) or Decimal("0.00")

    def _net_write_off_sum(self, tx_type, *, as_source: bool) -> Decimal:
        """Net active bad-debt write-offs of *tx_type* on one side, as of end_date.

        Originals are counted on their own side (``source`` for the creditor,
        ``target`` for the debtor); a reversal counter-transaction swaps the
        sides, so it is counted on the opposite side and subtracted. Without
        this, reversing a write-off would leave the period asset/liability
        permanently reduced. Each row is counted as of its own date, so a
        reversal after ``end_date`` does not affect the snapshot.
        """
        from apps.app_transaction.models import Transaction

        base_filters: dict = {"type": tx_type, "deleted_at__isnull": True}
        if self.end_date is not None:
            base_filters["date__date__lte"] = self.end_date
        if as_source:
            original_filters = {
                **base_filters,
                "source": self.entity,
                "reversal_of__isnull": True,
            }
            reversal_filters = {
                **base_filters,
                "target": self.entity,
                "reversal_of__isnull": False,
            }
        else:
            original_filters = {
                **base_filters,
                "target": self.entity,
                "reversal_of__isnull": True,
            }
            reversal_filters = {
                **base_filters,
                "source": self.entity,
                "reversal_of__isnull": False,
            }

        def _sum(filters):
            return quantize_money(
                Transaction.objects.filter(**filters).aggregate(total=Sum("amount"))[
                    "total"
                ]
            ) or Decimal("0.00")

        return _sum(original_filters) - _sum(reversal_filters)

    @property
    def previous_balance(self) -> Decimal:
        """Entity fund balance as of start_date (beginning balance for this period)."""
        from datetime import timedelta

        day_before = self.start_date - timedelta(days=1)
        return self.entity.balance_at(day_before)

    @property
    def balance(self) -> Decimal:
        """Entity fund balance as of as_of (end_date if closed, else today)."""
        return self.entity.balance_at(self.as_of)

    @property
    def end_balance(self) -> Optional[Decimal]:
        """
        Entity fund balance as of end_date (cumulative, not period-only).
        Returns None when the period is still open (end_date is None).
        """
        if self.end_date is None:
            return None
        return self.entity.balance_at(self.end_date)

    @property
    def receivables(self) -> Decimal:
        """Outstanding receivables as of as_of."""
        return self.entity.receivables_at(self.as_of)

    @property
    def payables(self) -> Decimal:
        """Outstanding payables as of as_of."""
        return self.entity.payables_at(self.as_of)

    @property
    def cash_in(self) -> Decimal:
        """Total incoming cash payments as of as_of."""
        from apps.app_transaction.transaction_type import TransactionType

        return self._incoming_tx_sum(TransactionType.payment_types(), self.as_of)

    @property
    def cash_out(self) -> Decimal:
        """Total outgoing cash payments as of as_of."""
        from apps.app_transaction.transaction_type import TransactionType

        return self._outgoing_tx_sum(TransactionType.payment_types(), self.as_of)

    @property
    def payables_previous(self) -> Decimal:
        """Outstanding payables at start_date."""
        return self.entity.payables_at(self.start_date)

    @property
    def payables_in(self) -> Decimal:
        """New payables during the period."""
        return self.payables - self.payables_previous

    @property
    def payables_out(self) -> Decimal:
        """Payables paid during the period (negative of payables_in)."""
        return max(Decimal("0.00"), self.payables_previous - self.payables)

    @property
    def payables_end(self) -> Optional[Decimal]:
        """Outstanding payables at end_date (only if period is closed)."""
        if self.end_date is None:
            return None
        return self.entity.payables_at(self.end_date)

    @property
    def receivables_previous(self) -> Decimal:
        """Outstanding receivables at start_date."""
        return self.entity.receivables_at(self.start_date)

    @property
    def receivables_in(self) -> Decimal:
        """New receivables during the period."""
        return self.receivables - self.receivables_previous

    @property
    def receivables_out(self) -> Decimal:
        """Receivables collected during the period."""
        return max(Decimal("0.00"), self.receivables_previous - self.receivables)

    @property
    def receivables_end(self) -> Optional[Decimal]:
        """Outstanding receivables at end_date (only if period is closed)."""
        if self.end_date is None:
            return None
        return self.entity.receivables_at(self.end_date)

    @property
    def inventory_value_previous(self) -> Decimal:
        """Inventory value at start_date."""
        from apps.app_inventory.stock import inventory_value

        return inventory_value(self.entity, self.start_date)

    @property
    def inventory_value_in(self) -> Decimal:
        """Inventory added during the period."""
        return self.inventory_value - self.inventory_value_previous

    @property
    def inventory_value_out(self) -> Decimal:
        """Inventory reduced/sold during the period."""
        return max(
            Decimal("0.00"), self.inventory_value_previous - self.inventory_value
        )

    @property
    def inventory_value_end(self) -> Optional[Decimal]:
        """Inventory value at end_date (only if period is closed)."""
        if self.end_date is None:
            return None
        from apps.app_inventory.stock import inventory_value

        return inventory_value(self.entity, self.end_date)

    @property
    def inventory_value(self) -> Decimal:
        """Net book value of inventory as of as_of (movement-based, no ledger)."""
        from apps.app_inventory.stock import inventory_value

        return inventory_value(self.entity, self.as_of)

    @property
    def outstanding_loan_credited(self) -> Decimal:
        """
        Amount the entity is owed as creditor (lent out but not yet repaid):
            disbursed via LOAN_PAYMENT - recovered via LOAN_REPAYMENT, as of end_date.
        """
        from apps.app_transaction.transaction_type import TransactionType

        loaned = self._outgoing_tx_sum([TransactionType.LOAN_PAYMENT], self.end_date)
        repaid = self._incoming_tx_sum([TransactionType.LOAN_REPAYMENT], self.end_date)
        # A forgiven loan written off is no longer an asset.
        written_off = self._net_write_off_sum(
            TransactionType.LOAN_BAD_DEBT_WRITE_OFF, as_source=True
        )
        return loaned - repaid - written_off

    @property
    def outstanding_worker_advance_paid(self) -> Decimal:
        """
        Advance amounts the entity paid to workers not yet recovered:
            paid via WORKER_ADVANCE_PAYMENT - recovered via WORKER_ADVANCE_REPAYMENT, as of end_date.
        """
        from apps.app_transaction.transaction_type import TransactionType

        paid = self._outgoing_tx_sum(
            [TransactionType.WORKER_ADVANCE_PAYMENT], self.end_date
        )
        recovered = self._incoming_tx_sum(
            [TransactionType.WORKER_ADVANCE_REPAYMENT], self.end_date
        )
        # An unrecoverable advance written off is no longer an asset.
        written_off = self._net_write_off_sum(
            TransactionType.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF, as_source=True
        )
        return paid - recovered - written_off

    @property
    def end_assets(self) -> Optional[Decimal]:
        """
        Total assets at end_date:
            cash balance + movement-based inventory value + outstanding loan credits + outstanding worker advances paid.
        Returns None when the period is still open.

        Inventory is the movement-based valuation ([`inventory_value()`] —
        net quantity × carried unit cost + capital gain/loss), the same basis
        the period's Inventory Value card and stock views use. This counts a
        birth once (as inventory), and values a sale at carried cost so the
        assets correctly reflect profit.
        """
        if self.end_date is None:
            return None
        from apps.app_transaction.transaction_type import TransactionType
        from apps.app_inventory.stock import inventory_value

        balance: Decimal = self._incoming_tx_sum(
            TransactionType.payment_types(), self.end_date
        ) - self._outgoing_tx_sum(TransactionType.payment_types(), self.end_date)
        return (
            balance
            + inventory_value(self.entity, self.end_date)
            + self.outstanding_loan_credited
            + self.outstanding_worker_advance_paid
        )

    @property
    def outstanding_loan_received(self) -> Decimal:
        """
        Amount the entity owes as debtor (received but not yet repaid):
            received via LOAN_PAYMENT - repaid via LOAN_REPAYMENT, as of end_date.
        """
        from apps.app_transaction.transaction_type import TransactionType

        received = self._incoming_tx_sum([TransactionType.LOAN_PAYMENT], self.end_date)
        repaid = self._outgoing_tx_sum([TransactionType.LOAN_REPAYMENT], self.end_date)
        # A forgiven loan no longer represents an obligation of the debtor.
        written_off = self._net_write_off_sum(
            TransactionType.LOAN_BAD_DEBT_WRITE_OFF, as_source=False
        )
        return received - repaid - written_off

    @property
    def outstanding_worker_advance_received(self) -> Decimal:
        """
        Advance amounts received by the entity (as a worker) not yet repaid:
            received via WORKER_ADVANCE_PAYMENT - repaid via WORKER_ADVANCE_REPAYMENT, as of end_date.
        """
        from apps.app_transaction.transaction_type import TransactionType

        received = self._incoming_tx_sum(
            [TransactionType.WORKER_ADVANCE_PAYMENT], self.end_date
        )
        repaid = self._outgoing_tx_sum(
            [TransactionType.WORKER_ADVANCE_REPAYMENT], self.end_date
        )
        # A written-off advance no longer represents an obligation of the worker.
        written_off = self._net_write_off_sum(
            TransactionType.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF, as_source=False
        )
        return received - repaid - written_off

    @property
    def end_liabilities(self) -> Decimal:
        """
        Total obligations against the entity at end_date:
            loans received but not yet repaid + worker advances received but not yet repaid.
        """
        return self.outstanding_loan_received + self.outstanding_worker_advance_received

    # ------------------------------------------------------------------
    # Business actions
    # ------------------------------------------------------------------

    def close(self, end_date: Optional[date_type] = None) -> "FinancialPeriod | None":
        """
        Close this period by setting end_date.
        If the entity is still active, automatically opens the next period
        starting on end_date and returns it; otherwise returns None.
        end_date must be > start_date.
        """
        if self.end_date is not None:
            raise ValidationError(_("This period is already closed."))
        if end_date is None:
            end_date = date_type.today() + timedelta(days=1)

        if end_date < self.start_date:
            raise ValidationError(
                _("end_date must be strictly after start_date (%(start)s).")
                % {"start": self.start_date}
            )

        self.end_date = end_date
        self.save()
        if self.entity.active:
            next_period = FinancialPeriod(entity=self.entity, start_date=end_date)
            next_period.save()
            return next_period
        return None

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def clean_end_date(self):
        """Require ``end_date`` to be strictly after ``start_date``."""
        if self.end_date and self.end_date <= self.start_date:
            raise ValidationError(
                _("end_date must be strictly greater than start_date.")
            )

    def clean(self):
        """Reject periods for inactive entities or with overlapping date ranges."""
        if self.pk is None and self.entity_id and not self.entity.active:
            raise ValidationError(
                _("Cannot create a financial period for an inactive entity.")
            )
        if self.entity_id and self.start_date:
            self._validate_no_overlap()
        return super().clean()

    def _validate_no_overlap(self):
        """Ensure no existing period for this entity overlaps with [start_date, end_date)."""
        qs = FinancialPeriod.objects.filter(entity=self.entity)
        if self.pk:
            qs = qs.exclude(pk=self.pk)

        # Half-open interval overlap: [A.start, A.end) overlaps [B.start, B.end)
        # iff A.start < B.end AND B.start < A.end  (strict inequalities).
        # For open-ended periods (end_date=None), treat end as +∞.
        if self.end_date:
            # Our interval: [start_date, end_date)
            # Overlap iff other.start_date < self.end_date AND (other.end_date is None OR other.end_date > self.start_date)
            qs = qs.filter(start_date__lt=self.end_date).filter(
                Q(end_date__isnull=True) | Q(end_date__gt=self.start_date)
            )
        else:
            # Our interval: [start_date, ∞)
            # Overlap iff (other.end_date is None OR other.end_date > self.start_date)
            qs = qs.filter(Q(end_date__isnull=True) | Q(end_date__gt=self.start_date))

        if qs.exists():
            raise ValidationError(
                _(
                    "This period overlaps with an existing financial period for "
                    "this entity."
                )
            )

    def __str__(self):
        status = f"→ {self.end_date}" if self.end_date else "open"
        return f"Period [{self.start_date} {status}] for {self.entity}"
