"""Operation mixins that account for active bad-debt write-offs.

The mixins live in their own app so the operation proxies can add the
``written_off_amount`` behaviour without importing the settlement model at
module level (the model's FK points back at ``Operation``).

Semantics: a write-off extinguishes part of the collectible obligation without
changing the declared/effective amount. The remaining collectible figure is
therefore ``total - settled - written_off``, and an operation counts as fully
settled only when payments plus write-offs cover the total.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils.translation import gettext_lazy as _

from apps.app_base.money import quantize_money


class WrittenOffMixin:
    """Add bad-debt write-off awareness to an operation proxy."""

    @property
    def written_off_amount(self) -> Decimal:
        """Total active (non-reversed) write-off amount for this operation."""
        if not self.pk:
            return Decimal("0.00")
        total = self._active_settlements().aggregate(total=Sum("amount"))["total"]
        return quantize_money(total) or Decimal("0.00")

    def _active_settlements(self):
        """Active write-offs of this operation (originals not yet reversed)."""
        return self.settlements.filter(
            reversal_of__isnull=True,
            reversed_by__isnull=True,
            deleted_at__isnull=True,
        )

    def _validate_no_active_settlements(self):
        """Block reversing the parent operation while a write-off is active."""
        if self._active_settlements().exists():
            raise ValidationError(
                _(
                    "Cannot reverse this operation while it has an active bad-debt "
                    "write-off. Reverse the write-off first."
                )
            )

    def reverse(self, officer, date=None, reason=None):
        """Guard the operation reversal against active write-offs."""
        self._validate_no_active_settlements()
        return super().reverse(officer=officer, date=date, reason=reason)


class SaleWrittenOffMixin(WrittenOffMixin):
    """Settlement semantics for a Sale: collection stops at the remainder."""

    @property
    def amount_remaining_to_settle(self):
        return super().amount_remaining_to_settle - self.written_off_amount

    @property
    def is_fully_settled(self) -> bool:
        return (
            self.amount_settled + self.written_off_amount
            >= self.total_settlable_amount
        )


class RepayableWrittenOffMixin(WrittenOffMixin):
    """Settlement semantics for repayable operations (Worker Advance, Loan).

    Recovery/repayment stops at the non-written-off remainder, and an
    operation counts as fully repaid once repayments plus write-offs cover
    the amount actually disbursed.
    """

    @property
    def amount_remaining_to_repay(self):
        return super().amount_remaining_to_repay - self.written_off_amount

    @property
    def is_fully_repayed(self) -> bool:
        return self.amount_repayed + self.written_off_amount >= self.repayable_amount


#: Backwards-compatible alias (the mixin now serves loans as well).
WorkerAdvanceWrittenOffMixin = RepayableWrittenOffMixin
