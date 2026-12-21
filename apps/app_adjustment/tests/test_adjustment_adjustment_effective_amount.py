from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.models import Adjustment, AdjustmentType
from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CapitalValuationOperation,
    ExpenseOperation,
    PurchaseOperation,
    SaleOperation,
)
from apps.app_operation.models.proxies.op_cash_injection import CashInjectionOperation
from apps.app_transaction.transaction_type import TransactionType
from apps.app_adjustment.tests.adjustment_helpers import (
    AdjustmentTestBase,
    _inject_project,
    _make_client_entity,
    _make_client_stakeholder,
    _make_expense_op,
    _make_officer,
    _make_person_entity,
    _make_project_entity,
    _make_purchase_op,
    _make_sale_op,
    _make_vendor_entity,
    _make_vendor_stakeholder,
)

User = get_user_model()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_adjustment(operation, adj_type, officer, amount=Decimal("100.00"), reason=""):
    from apps.app_adjustment.services import record_price_adjustment

    return record_price_adjustment(
        operation,
        kind=adj_type,
        amount=amount,
        reason=reason,
        date=date.today(),
        officer=officer,
    )


# ---------------------------------------------------------------------------
# AdjustmentTransactionTest
# ---------------------------------------------------------------------------


class AdjustmentEffectiveAmountTest(AdjustmentTestBase):
    """
    Verify that `operation.effective_amount` (from AdjustableMixin) correctly
    reflects the sum of all active, non-reversed adjustments.
    """


    def _adj(self, adj_type, amount, reason=""):
        return _make_adjustment(
            self.op, adj_type, self.officer, amount=amount, reason=reason
        )

    def test_no_adjustments_returns_base_amount(self):
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("1000.00"))

    def test_single_decrease_reduces_effective_amount(self):
        self._adj(AdjustmentType.PURCHASE_RETURN, Decimal("100.00"))

        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("900.00"))

    def test_single_increase_raises_effective_amount(self):
        self._adj(AdjustmentType.PURCHASE_UNDERCHARGE, Decimal("200.00"))

        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("1200.00"))

    def test_mixed_adjustments_combine_correctly(self):
        self._adj(AdjustmentType.PURCHASE_RETURN, Decimal("100.00"))  # -100
        self._adj(AdjustmentType.PURCHASE_UNDERCHARGE, Decimal("50.00"))  # +50

        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("950.00"))

    def test_multiple_decreases_accumulate(self):
        self._adj(AdjustmentType.PURCHASE_RETURN, Decimal("100.00"))
        self._adj(AdjustmentType.PURCHASE_DISCOUNT, Decimal("150.00"))

        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("750.00"))

    def test_reversed_adjustment_excluded_from_effective_amount(self):
        adj = self._adj(AdjustmentType.PURCHASE_RETURN, Decimal("100.00"))
        adj.reverse(officer=self.officer)

        self.op.refresh_from_db()
        # Reversed adjustment is excluded — effective_amount reverts to base
        self.assertEqual(self.op.effective_amount, Decimal("1000.00"))


# ---------------------------------------------------------------------------
# AdjustmentReversalTest
# ---------------------------------------------------------------------------
