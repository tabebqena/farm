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


class AdjustmentDirectionTest(AdjustmentTestBase):
    """
    Verify that direction (payment_source_fund / payment_target_fund) is
    correctly derived from `type`.

    Reduction types flow in the reversed direction relative to the parent
    operation (operation's target pays operation's source).
    Increase types flow in the same direction as the parent operation.
    """


    def _adj(self, adj_type, reason=""):
        return _make_adjustment(self.op, adj_type, self.officer, reason=reason)

    # Reduction types: direction reversed → vendor pays project
    def test_purchase_return_reverses_direction(self):
        adj = self._adj(AdjustmentType.PURCHASE_RETURN)
        self.assertEqual(adj.payment_source_fund, self.vendor_entity)
        self.assertEqual(adj.payment_target_fund, self.project_entity)

    def test_purchase_discount_reverses_direction(self):
        adj = self._adj(AdjustmentType.PURCHASE_DISCOUNT)
        self.assertEqual(adj.payment_source_fund, self.vendor_entity)
        self.assertEqual(adj.payment_target_fund, self.project_entity)

    def test_purchase_general_reduction_reverses_direction(self):
        adj = self._adj(
            AdjustmentType.PURCHASE_GENERAL_REDUCTION, reason="Typo in invoice"
        )
        self.assertEqual(adj.payment_source_fund, self.vendor_entity)
        self.assertEqual(adj.payment_target_fund, self.project_entity)

    # Increase types: direction normal → project pays vendor
    def test_purchase_undercharge_keeps_direction(self):
        adj = self._adj(AdjustmentType.PURCHASE_UNDERCHARGE)
        self.assertEqual(adj.payment_source_fund, self.project_entity)
        self.assertEqual(adj.payment_target_fund, self.vendor_entity)

    def test_purchase_freight_keeps_direction(self):
        adj = self._adj(AdjustmentType.PURCHASE_FREIGHT)
        self.assertEqual(adj.payment_source_fund, self.project_entity)
        self.assertEqual(adj.payment_target_fund, self.vendor_entity)

    def test_purchase_general_increase_keeps_direction(self):
        adj = self._adj(
            AdjustmentType.PURCHASE_GENERAL_INCREASE, reason="Missed line item"
        )
        self.assertEqual(adj.payment_source_fund, self.project_entity)
        self.assertEqual(adj.payment_target_fund, self.vendor_entity)


# ---------------------------------------------------------------------------
# AdjustmentValidationTest
# ---------------------------------------------------------------------------
