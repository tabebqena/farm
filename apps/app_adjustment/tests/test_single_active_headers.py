"""Tests for the single-active header model, transactions authority and PriceAdjustment."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase

from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    ExpenseLineAdjustment,
    InvoiceItemAdjustment,
    PriceAdjustment,
)
from apps.app_adjustment.services import record_price_adjustment
from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation
from apps.app_transaction.models import Transaction
from apps.app_transaction.obligation import operation_effective_amount

from .item_adjustment_helpers import (
    link_vendor,
    make_invoice_with_item,
    make_officer,
    make_product_template,
    make_project,
    make_purchase_op,
    make_vendor,
)


class SingleActiveHeaderTests(TestCase):
    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()
        self.op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        self.item = make_invoice_with_item(
            self.op, self.template, Decimal("10"), Decimal("100.00")
        )

    def test_repeated_item_edits_keep_one_active_row_and_header(self):
        InvoiceItemAdjustment.apply_changes(
            self.op,
            [{"item": self.item, "new_unit_price": Decimal("90.00")}],
            date=date.today(),
            officer=self.officer,
        )
        InvoiceItemAdjustment.apply_changes(
            self.op,
            [{"item": self.item, "new_unit_price": Decimal("80.00")}],
            date=date.today(),
            officer=self.officer,
        )
        self.assertEqual(
            InvoiceItemAdjustment.objects.filter(
                invoice_item=self.item, is_active=True
            ).count(),
            1,
        )
        header = Adjustment.objects.get(operation=self.op, is_active=True)
        self.assertEqual(header.amount, Decimal("200.00"))
        self.assertEqual(header.type, AdjustmentType.PURCHASE_ADJUSTMENT_DECREASE)
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("800.00"))
        self.assertEqual(
            OperationTransactionCount(self.op), 2
        )  # issuance + adjustment

    def test_price_adjustment_positive_and_negative_snapshots(self):
        row = record_price_adjustment(
            self.op,
            kind=AdjustmentType.PURCHASE_RETURN,
            amount=Decimal("100.00"),
            reason="return",
            date=date.today(),
            officer=self.officer,
        )
        self.assertEqual(row.new_amount, Decimal("-100.00"))
        self.assertEqual(row.previous_amount, Decimal("0"))
        self.assertEqual(row.delta, Decimal("-100.00"))
        header = Adjustment.objects.get(operation=self.op, is_active=True)
        self.assertEqual(header.amount, Decimal("100.00"))
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("900.00"))

        # Raising a discount returns toward baseline with a positive delta.
        second = record_price_adjustment(
            self.op,
            kind=AdjustmentType.PURCHASE_RETURN,
            signed_amount=Decimal("40.00"),
            reason="reduce discount",
            date=date.today(),
            officer=self.officer,
        )
        self.assertEqual(second.new_amount, Decimal("-60.00"))
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("940.00"))
        self.assertEqual(
            PriceAdjustment.objects.filter(operation=self.op, is_active=True).count(),
            1,
        )

    def test_price_adjustment_reset_to_zero_reverses_only(self):
        row = record_price_adjustment(
            self.op,
            kind=AdjustmentType.PURCHASE_DISCOUNT,
            amount=Decimal("100.00"),
            date=date.today(),
            officer=self.officer,
        )
        record_price_adjustment(
            self.op,
            kind=AdjustmentType.PURCHASE_UNDERCHARGE,
            amount=Decimal("100.00"),
            date=date.today(),
            officer=self.officer,
        )
        row.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertFalse(Adjustment.objects.filter(operation=self.op, is_active=True).exists())
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("1000.00"))

    def test_reversing_active_price_adjustment_returns_baseline(self):
        row = record_price_adjustment(
            self.op,
            kind=AdjustmentType.PURCHASE_DISCOUNT,
            amount=Decimal("100.00"),
            date=date.today(),
            officer=self.officer,
        )
        row.reverse(officer=self.officer, date=date.today(), reason="undo")
        row.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertFalse(row.is_active)
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("1000.00"))

    def test_effective_amount_ignores_payments_and_counts_only_ledger(self):
        self.op.create_payment_transaction(
            Decimal("300.00"), self.officer, date=date.today()
        )
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("1000.00"))
        self.assertEqual(
            operation_effective_amount(self.op), Decimal("1000.00")
        )
        self.assertTrue(
            Transaction.objects.filter(operation=self.op, type__contains="PAYMENT").exists()
        )

    def test_unique_active_constraint_enforced_at_db_level(self):
        header = Adjustment.objects.create(
            operation=self.op,
            type=AdjustmentType.PURCHASE_ADJUSTMENT_INCREASE,
            amount=Decimal("10.00"),
            reason="",
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            Adjustment.objects.create(
                operation=self.op,
                type=AdjustmentType.PURCHASE_ADJUSTMENT_INCREASE,
                amount=Decimal("10.00"),
                reason="",
                date=date.today(),
                officer=self.officer,
            )


def OperationTransactionCount(op):
    return Transaction.objects.filter(operation=op, reversed_by__isnull=True, reversal_of__isnull=True).count()
