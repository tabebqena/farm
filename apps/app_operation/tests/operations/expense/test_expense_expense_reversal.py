from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import FinancialCategory
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CapitalValuationOperation, ExpenseOperation
from apps.app_operation.tests.base import (
    assert_derived_state_unchanged,
    snapshot_derived_state,
)
from apps.app_transaction.transaction_type import TransactionType
from apps.app_operation.tests.helpers import (
    _inject_project,
    _make_expense_category,
    _make_officer,
    _make_person_entity,
    _make_project_entity,
    _make_world_entity,
    save_expense_operation,
    setup_expense_world,
)


User = get_user_model()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ExpenseCreateTest
# ---------------------------------------------------------------------------


class ExpenseReversalTest(TestCase):
    """
    Tests for expense operation reversal.

    Reversal is allowed only when no EXPENSE_PAYMENT transactions exist.
    Reversing the operation creates counter-transactions for the issuance.
    Since EXPENSE_ISSUANCE is non-cash, the project fund balance is unaffected
    both before and after reversal.
    """

    def setUp(self):
        setup_expense_world(self)
        self.op = save_expense_operation(
            self.project_entity,
            self.world_entity,
            self.officer_user,
            self.category,
        )

    # ------------------------------------------------------------------
    # Happy path — no payments, reversal allowed
    # ------------------------------------------------------------------

    def test_reverse_creates_reversal_operation(self):
        reversal = self.op.reverse(officer=self.officer_user)

        self.assertIsNotNone(reversal.pk)
        self.assertEqual(reversal.reversal_of, self.op)

    def test_reverse_marks_original_as_reversed(self):
        reversal = self.op.reverse(officer=self.officer_user)

        self.op.refresh_from_db()
        self.assertTrue(self.op.is_reversed)
        self.assertEqual(self.op.reversed_by, reversal)

    def test_reversal_is_marked_as_reversal(self):
        reversal = self.op.reverse(officer=self.officer_user)

        self.assertTrue(reversal.is_reversal)
        self.assertFalse(reversal.is_reversed)

    def test_reverse_inherits_amount_source_destination(self):
        reversal = self.op.reverse(officer=self.officer_user)

        self.assertEqual(reversal.amount, self.op.amount)
        self.assertEqual(reversal.source, self.op.source)
        self.assertEqual(reversal.destination, self.op.destination)

    def test_reverse_creates_counter_transaction_for_issuance(self):
        """Only the EXPENSE_ISSUANCE is implicitly reversed (not one-shot operation)."""
        self.op.reverse(officer=self.officer_user)

        all_txs = self.op.get_all_transactions()
        # 1 original EXPENSE_ISSUANCE + 1 counter-EXPENSE_ISSUANCE
        self.assertEqual(all_txs.count(), 2)

        counter_txs = all_txs.filter(reversal_of__isnull=False)
        self.assertEqual(counter_txs.count(), 1)

    def test_reverse_counter_transaction_flips_funds(self):
        self.op.reverse(officer=self.officer_user)

        original_tx = self.op.get_all_transactions().get(reversal_of__isnull=True)
        counter_tx = original_tx.reversed_by

        self.assertEqual(counter_tx.source, original_tx.target)
        self.assertEqual(counter_tx.target, original_tx.source)
        self.assertEqual(counter_tx.amount, original_tx.amount)

    def test_project_fund_unchanged_after_reversal(self):
        """Issuance is non-cash; reversing it leaves the project fund balance untouched."""
        balance_before_reversal = self.project_entity.balance

        self.op.reverse(officer=self.officer_user)

        self.project_entity.refresh_from_db()
        self.assertEqual(self.project_entity.balance, balance_before_reversal)

    # ------------------------------------------------------------------
    # SE4 — payables / receivables restored on reversal (regression class:
    # reversal mirrors must not leak into the obligation buckets)
    # ------------------------------------------------------------------

    def test_reverse_restores_project_payables(self):
        """EXPENSE_ISSUANCE makes the project owe the payee; reversal clears it."""
        self.assertEqual(self.project_entity.payables, Decimal("1000.00"))
        self.op.reverse(officer=self.officer_user)

        self.assertEqual(self.project_entity.payables, Decimal("0.00"))

    def test_reverse_project_receivables_unchanged(self):
        self.op.reverse(officer=self.officer_user)

        self.assertEqual(self.project_entity.receivables, Decimal("0.00"))

    # ------------------------------------------------------------------
    # Differential invariant — create + reverse leaves the world unchanged
    # ------------------------------------------------------------------

    def test_create_then_reverse_leaves_world_unchanged(self):
        """Balances, payables, receivables and ledger must all return to the
        pre-operation state after a full create + reverse cycle."""
        before = snapshot_derived_state()

        op = ExpenseOperation(
            source=self.project_entity,
            destination=self.world_entity,
            amount=Decimal("1000.00"),
            operation_type=OperationType.EXPENSE,
            date=date.today(),
            description="Test expense",
            officer=self.officer_user,
            category=self.category,
        )
        op.save()
        op.reverse(officer=self.officer_user)

        assert_derived_state_unchanged(self, before, msg="expense create+reverse")

    # ------------------------------------------------------------------
    # Reversal blocked by existing payment
    # ------------------------------------------------------------------

    def test_reversal_blocked_when_payment_exists(self):
        self.op.create_payment_transaction(
            amount=Decimal("500.00"),
            officer=self.officer_user,
            date=date.today(),
        )

        with self.assertRaises(ValidationError):
            self.op.reverse(officer=self.officer_user)

    # ------------------------------------------------------------------
    # Constraints
    # ------------------------------------------------------------------

    def test_cannot_reverse_already_reversed_operation(self):
        self.op.reverse(officer=self.officer_user)
        self.op.refresh_from_db()

        with self.assertRaises(ValidationError):
            self.op.reverse(officer=self.officer_user)

    def test_cannot_reverse_a_reversal(self):
        reversal = self.op.reverse(officer=self.officer_user)

        with self.assertRaises(ValidationError):
            reversal.reverse(officer=self.officer_user)
