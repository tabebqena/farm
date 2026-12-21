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
    _make_adjustment,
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


# ---------------------------------------------------------------------------
# AdjustmentTransactionTest
# ---------------------------------------------------------------------------


class AdjustmentReversalTest(AdjustmentTestBase):
    """
    Verify the full reversal lifecycle for Adjustment:
    - reverse() creates a counter-adjustment linked to the original
    - original is marked as reversed; reversal is marked as is_reversal
    - counter-transaction is created with flipped source/target
    - reversed and reversal adjustments are both constraints-checked
    """

    def setUp(self):
        super().setUp()
        self.adj = _make_adjustment(
            self.op, AdjustmentType.PURCHASE_RETURN, self.officer
        )

    def test_reverse_returns_new_adjustment_instance(self):
        reversal = self.adj.reverse(officer=self.officer)

        self.assertIsNotNone(reversal.pk)
        self.assertNotEqual(reversal.pk, self.adj.pk)

    def test_reversal_is_linked_to_original(self):
        reversal = self.adj.reverse(officer=self.officer)

        self.assertEqual(reversal.reversal_of, self.adj)

    def test_original_is_marked_as_reversed(self):
        reversal = self.adj.reverse(officer=self.officer)

        self.adj.refresh_from_db()
        self.assertTrue(self.adj.is_reversed)
        self.assertEqual(self.adj.reversed_by, reversal)

    def test_reversal_is_marked_as_reversal(self):
        reversal = self.adj.reverse(officer=self.officer)

        self.assertTrue(reversal.is_reversal)
        self.assertFalse(reversal.is_reversed)

    def test_reversal_inherits_type_amount_operation(self):
        reversal = self.adj.reverse(officer=self.officer)

        self.assertEqual(reversal.operation, self.adj.operation)
        self.assertEqual(reversal.type, self.adj.type)
        self.assertEqual(reversal.amount, self.adj.amount)

    def test_reverse_creates_counter_transaction(self):
        """Original has 1 PURCHASE_ADJUSTMENT; after reversal there should be 2."""
        self.adj.reverse(officer=self.officer)

        all_txs = self.adj.get_all_transactions()
        self.assertEqual(all_txs.count(), 2)
        self.assertEqual(all_txs.filter(reversal_of__isnull=False).count(), 1)

    def test_counter_transaction_flips_source_and_target(self):
        self.adj.reverse(officer=self.officer)

        original_tx = self.adj.get_all_transactions().get(reversal_of__isnull=True)
        counter_tx = original_tx.reversed_by

        self.assertEqual(counter_tx.source, original_tx.target)
        self.assertEqual(counter_tx.target, original_tx.source)
        self.assertEqual(counter_tx.amount, original_tx.amount)

    def test_cannot_reverse_already_reversed_adjustment(self):
        self.adj.reverse(officer=self.officer)
        self.adj.refresh_from_db()

        with self.assertRaises(ValidationError):
            self.adj.reverse(officer=self.officer)

    def test_cannot_reverse_a_reversal(self):
        reversal = self.adj.reverse(officer=self.officer)

        with self.assertRaises(ValidationError):
            reversal.reverse(officer=self.officer)

    # ------------------------------------------------------------------
    # SE4 — payables / receivables side effects of the adjustment + reversal
    # ------------------------------------------------------------------

    def test_purchase_return_reduces_project_payables(self):
        """PURCHASE_RETURN writes a PURCHASE_ADJUSTMENT_DECREASE that reduces the
        project's payable to the vendor (1000 issuance - 100 return = 900)."""
        self.assertEqual(self.project_entity.payables, Decimal("900.00"))

    def test_purchase_return_reduces_vendor_receivables(self):
        """PURCHASE_ADJUSTMENT_DECREASE reduces the vendor's receivable."""
        self.assertEqual(self.vendor_entity.receivables, Decimal("900.00"))

    def test_reverse_adjustment_restores_project_payables(self):
        """Reversing the return restores the full 1000 payable."""
        self.adj.reverse(officer=self.officer)

        self.assertEqual(self.project_entity.payables, Decimal("1000.00"))

    def test_reverse_adjustment_restores_vendor_receivables(self):
        self.adj.reverse(officer=self.officer)

        self.assertEqual(self.vendor_entity.receivables, Decimal("1000.00"))
