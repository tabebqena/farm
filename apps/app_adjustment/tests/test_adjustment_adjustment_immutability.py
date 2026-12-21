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


class AdjustmentImmutabilityTest(AdjustmentTestBase):
    """
    After save, the fields `operation`, `type`, `amount`, and `effect`
    must be immutable — re-assigning and saving must raise ValidationError.
    """

    def setUp(self):
        super().setUp()
        self.adj = _make_adjustment(
            self.op, AdjustmentType.PURCHASE_RETURN, self.officer
        )

    def test_operation_is_immutable_after_save(self):
        vendor2 = _make_vendor_entity("Second Vendor")
        _make_vendor_stakeholder(self.project_entity, vendor2)
        op2 = _make_purchase_op(self.project_entity, vendor2, self.officer)

        self.adj.operation = op2
        with self.assertRaises(ValidationError):
            self.adj.save()

    def test_type_is_immutable_after_save(self):
        self.adj.type = AdjustmentType.PURCHASE_DISCOUNT
        with self.assertRaises(ValidationError):
            self.adj.save()

    def test_amount_is_immutable_after_save(self):
        self.adj.amount = Decimal("999.00")
        with self.assertRaises(ValidationError):
            self.adj.save()


# ---------------------------------------------------------------------------
# AdjustmentEffectiveAmountTest
# ---------------------------------------------------------------------------
