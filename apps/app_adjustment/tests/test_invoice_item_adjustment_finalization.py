"""Tests for single-row ``InvoiceItemAdjustment`` finalization and batches."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentType,
)
from apps.app_operation.tests.base import assert_tx_types
from apps.app_transaction.transaction_type import TransactionType

from .item_adjustment_helpers import (
    link_vendor,
    make_invoice_with_item,
    make_item_adj,
    make_officer,
    make_product_for_item,
    make_product_template,
    make_project,
    make_purchase_op,
    make_sale_op,
    make_vendor,
    make_client,
    link_client,
    make_commodity_template,
)


class FinalizationTest(TestCase):
    """finalize() creates one Adjustment for the single changed item."""

    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()

    def _purchase_setup(self, qty, price):
        op = make_purchase_op(self.project, self.vendor, self.officer, qty * price)
        item = make_invoice_with_item(op, self.template, qty, price)
        make_product_for_item(self.template, item, price)
        return op, item

    def test_finalize_purchase_decrease_creates_correct_adjustment(self):
        op, item = self._purchase_setup(qty=Decimal("10"), price=Decimal("100.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        row.finalize()

        header = Adjustment.objects.get(operation=op, is_active=True)
        self.assertEqual(header.type, AdjustmentType.PURCHASE_ADJUSTMENT_DECREASE)
        self.assertEqual(header.amount, Decimal("100.00"))

    def test_finalize_purchase_increase_creates_correct_adjustment(self):
        op, item = self._purchase_setup(qty=Decimal("5"), price=Decimal("200.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            self.officer,
            item,
            new_unit_price=Decimal("220.00"),
        )
        row.finalize()

        header = Adjustment.objects.get(operation=op, is_active=True)
        self.assertEqual(header.type, AdjustmentType.PURCHASE_ADJUSTMENT_INCREASE)
        self.assertEqual(header.amount, Decimal("100.00"))

    def test_finalize_sale_decrease_uses_sale_correction_type(self):
        client = make_client()
        link_client(self.project, client)
        op = make_sale_op(client, self.project, self.officer, Decimal("400.00"))
        item = make_invoice_with_item(
            op, make_commodity_template(), Decimal("4"), Decimal("100.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        row.finalize()

        header = Adjustment.objects.get(operation=op, is_active=True)
        self.assertEqual(header.type, AdjustmentType.SALE_ADJUSTMENT_DECREASE)
        self.assertEqual(header.amount, Decimal("40.00"))

    def test_finalize_reflects_in_effective_amount(self):
        op, item = self._purchase_setup(qty=Decimal("10"), price=Decimal("100.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        row.finalize()

        self.assertEqual(op.effective_amount, Decimal("900.00"))

    def test_finalize_creates_issuance_transaction(self):
        op, item = self._purchase_setup(qty=Decimal("10"), price=Decimal("100.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        row.finalize()

        header = Adjustment.objects.get(operation=op, is_active=True)
        txn = header.get_all_transactions().get(
            type=TransactionType.PURCHASE_ADJUSTMENT_DECREASE
        )
        self.assertEqual(txn.amount, Decimal("100.00"))

    def test_no_effective_change_is_rejected_by_service(self):
        op, item = self._purchase_setup(qty=Decimal("10"), price=Decimal("100.00"))
        with self.assertRaises(ValidationError):
            InvoiceItemAdjustment.apply_changes(
                op,
                [{"item": item, "new_unit_price": Decimal("100.00")}],
                date=date.today(),
                officer=self.officer,
            )

    def test_direct_finalize_keeps_one_active_header(self):
        op, item = self._purchase_setup(qty=Decimal("10"), price=Decimal("100.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        row.finalize()
        self.assertEqual(
            Adjustment.objects.filter(operation=op, is_active=True).count(), 1
        )
        header = Adjustment.objects.get(operation=op, is_active=True)
        self.assertEqual(header.amount, Decimal("100.00"))

    def test_apply_changes_multiple_items_creates_one_row_and_adjustment_each(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1500.00")
        )
        item1 = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        item2 = make_invoice_with_item(
            op, self.template, Decimal("5"), Decimal("100.00")
        )
        rows = InvoiceItemAdjustment.apply_changes(
            op,
            [
                {"item": item1, "new_unit_price": Decimal("90.00")},
                {
                    "item": item2,
                    "new_quantity": Decimal("3.00"),
                    "new_unit_price": Decimal("80.00"),
                },
            ],
            reason="Multi item edit",
            date=date.today(),
            officer=self.officer,
        )

        self.assertEqual(len(rows), 2)
        self.assertEqual({row.batch_number for row in rows}, {1})
        self.assertEqual(
            [row.invoice_item_id for row in rows], [item1.pk, item2.pk]
        )
        header = Adjustment.objects.get(operation=op, is_active=True)
        self.assertEqual(header.type, AdjustmentType.PURCHASE_ADJUSTMENT_DECREASE)
        self.assertEqual(header.amount, Decimal("360.00"))
        self.assertEqual(header.get_all_transactions().count(), 1)
        # item1: 10*(90-100) = -100; item2: 3*80 - 5*100 = -260; total -360
        self.assertEqual(op.effective_amount, Decimal("1140.00"))
        assert_tx_types(self, op, {TransactionType.PURCHASE_ISSUANCE: 1})

    def test_apply_changes_rolls_back_all_rows_on_failure(self):
        op, item = self._purchase_setup(qty=Decimal("10"), price=Decimal("100.00"))
        other_op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("100.00")
        )
        other_item = make_invoice_with_item(
            other_op, self.template, Decimal("1"), Decimal("100.00")
        )
        before_adjustments = Adjustment.objects.count()
        with self.assertRaises(ValidationError):
            InvoiceItemAdjustment.apply_changes(
                op,
                [
                    {"item": item, "new_unit_price": Decimal("90.00")},
                    {"item": other_item, "new_unit_price": Decimal("80.00")},
                ],
                reason="bad",
                date=date.today(),
                officer=self.officer,
            )
        self.assertEqual(InvoiceItemAdjustment.objects.filter(operation=op).count(), 0)
        self.assertEqual(Adjustment.objects.count(), before_adjustments)
        self.assertEqual(op.effective_amount, Decimal("1000.00"))
