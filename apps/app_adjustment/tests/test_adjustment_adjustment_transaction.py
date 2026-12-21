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
from apps.app_operation.tests.base import assert_tx_types
from apps.app_transaction.transaction_type import TransactionType
from apps.app_adjustment.tests.adjustment_helpers import (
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


class AdjustmentTransactionTest(TestCase):
    """
    Verify that saving an Adjustment creates exactly one issuance transaction
    of the correct type, matching the parent operation type.
    """

    def setUp(self):
        self.system_entity = Entity.create(EntityType.SYSTEM)
        self.world_entity = Entity.create(EntityType.WORLD)
        self.officer = _make_officer()

        self.project_entity = _make_project_entity("Test Farm Project")
        _inject_project(
            self.system_entity, self.project_entity, Decimal("5000.00"), self.officer
        )

        self.vendor_entity = _make_vendor_entity("Vendor Ltd")
        _make_vendor_stakeholder(self.project_entity, self.vendor_entity)

        self.client_entity = _make_client_entity("Client Co")
        _make_client_stakeholder(self.project_entity, self.client_entity)
        CashInjectionOperation(
            source=self.world_entity,
            destination=self.client_entity,
            amount=Decimal("5000.00"),
            operation_type=OperationType.CASH_INJECTION,
            date=date.today(),
            description="Setup injection",
            officer=self.officer,
        ).save()

    def test_purchase_adjustment_creates_purchase_adjustment_transaction(self):
        op = _make_purchase_op(self.project_entity, self.vendor_entity, self.officer)
        adj = _make_adjustment(op, AdjustmentType.PURCHASE_RETURN, self.officer)

        assert_tx_types(
            self, adj, {TransactionType.PURCHASE_ADJUSTMENT_DECREASE: 1}
        )

    def test_sale_adjustment_creates_sale_adjustment_transaction(self):
        op = _make_sale_op(self.client_entity, self.project_entity, self.officer)
        adj = _make_adjustment(op, AdjustmentType.SALE_RETURN, self.officer)

        assert_tx_types(self, adj, {TransactionType.SALE_ADJUSTMENT_DECREASE: 1})

    def test_expense_adjustment_creates_expense_adjustment_transaction(self):
        op = _make_expense_op(self.project_entity, self.world_entity, self.officer)
        adj = _make_adjustment(op, AdjustmentType.PURCHASE_RETURN, self.officer)

        assert_tx_types(
            self, adj, {TransactionType.EXPENSE_ADJUSTMENT_DECREASE: 1}
        )

    def test_adjustment_transaction_source_and_target_match_adjustment_funds(self):
        """Transaction direction must match the adjustment's own source/target funds.

        For reduction types (e.g. PURCHASE_RETURN) the direction is reversed
        relative to the operation: vendor pays project, not project pays vendor.
        """
        op = _make_purchase_op(self.project_entity, self.vendor_entity, self.officer)
        adj = _make_adjustment(op, AdjustmentType.PURCHASE_RETURN, self.officer)

        tx = adj.get_all_transactions().get()
        self.assertEqual(tx.source, adj.payment_source_fund)  # vendor
        self.assertEqual(tx.target, adj.payment_target_fund)  # project

    def test_adjustment_transaction_amount_matches_adjustment(self):
        op = _make_purchase_op(self.project_entity, self.vendor_entity, self.officer)
        adj = _make_adjustment(
            op, AdjustmentType.PURCHASE_RETURN, self.officer, amount=Decimal("250.00")
        )

        tx = adj.get_all_transactions().get()
        self.assertEqual(tx.amount, Decimal("250.00"))

    def test_deleting_adjustment_is_restricted_and_transaction_intact(self):
        """Adjustments are reversal-only: delete() raises, nothing is orphaned."""
        from django.core.exceptions import ValidationError

        op = _make_purchase_op(self.project_entity, self.vendor_entity, self.officer)
        adj = _make_adjustment(op, AdjustmentType.PURCHASE_RETURN, self.officer)
        self.assertEqual(adj.get_all_transactions().count(), 1)

        with self.assertRaises(ValidationError):
            adj.delete()

        self.assertTrue(type(adj).objects.filter(pk=adj.pk).exists())
        self.assertEqual(adj.get_all_transactions().count(), 1)


# ---------------------------------------------------------------------------
# AdjustmentDirectionTest
# ---------------------------------------------------------------------------
