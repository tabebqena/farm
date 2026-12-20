"""Reversal tests for single-row ``InvoiceItemAdjustment``."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.models import Adjustment, InvoiceItemAdjustmentType

from .item_adjustment_helpers import (
    link_vendor,
    make_invoice_with_item,
    make_item_adj,
    make_officer,
    make_product_for_item,
    make_product_template,
    make_project,
    make_purchase_op,
    make_vendor,
)


class ReversalTest(TestCase):
    """Reversing a row creates a counter-transaction and restores values."""

    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()

    def _finalized(self, qty=Decimal("10"), price=Decimal("100.00"), new_price=Decimal("90.00")):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, qty * price
        )
        item = make_invoice_with_item(op, self.template, qty, price)
        make_product_for_item(self.template, item, price)
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=new_price,
        )
        row.finalize()
        return op, item, row

    def test_reversal_creates_counter_transaction(self):
        op, item, row = self._finalized()
        row.reverse(officer=self.officer, date=date.today(), reason="mistake")

        adj = row.adjustment
        self.assertTrue(adj.is_reversed)
        self.assertTrue(row.is_reversed)

    def test_reversal_creates_negating_ledger_entry(self):
        op, item, row = self._finalized(
            qty=Decimal("5"), price=Decimal("100.00"), new_price=Decimal("80.00")
        )
        self.assertEqual(op.effective_amount, Decimal("400.00"))
        row.reverse(officer=self.officer, date=date.today(), reason="cancel")

        self.assertTrue(row.adjustment.is_reversed)
        op.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("500.00"))
        item.refresh_from_db()
        self.assertEqual(item.adjusted_unit_price, Decimal("100.00"))

    def test_reversal_restores_effective_amount(self):
        op, item, row = self._finalized()
        self.assertEqual(op.effective_amount, Decimal("900.00"))
        row.reverse(officer=self.officer, date=date.today(), reason="cancel")
        op.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("1000.00"))

    def test_reversed_row_does_not_affect_adjusted_values(self):
        op, item, row = self._finalized()
        self.assertEqual(item.adjusted_unit_price, Decimal("90.00"))
        row.reverse(officer=self.officer, date=date.today(), reason="cancel")
        item.refresh_from_db()
        self.assertEqual(item.adjusted_quantity, Decimal("10"))
        self.assertEqual(item.adjusted_unit_price, Decimal("100.00"))
        self.assertEqual(item.adjusted_total_price, Decimal("1000.00"))
        self.assertFalse(item.has_adjustments)

    def _chain(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        item = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        make_product_for_item(self.template, item, Decimal("100.00"))
        first = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        first.finalize()
        second = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("80.00"),
        )
        second.finalize()
        return op, item, first, second

    def test_reversing_earlier_adjustment_blocked_until_later_reversed(self):
        op, item, first, second = self._chain()
        self.assertEqual(op.effective_amount, Decimal("800.00"))
        self.assertEqual(item.adjusted_total_price, Decimal("800.00"))

        with self.assertRaisesMessage(
            ValidationError, "not the latest adjustment for this item"
        ):
            first.reverse(officer=self.officer, date=date.today(), reason="undo")

        first.refresh_from_db()
        first.adjustment.refresh_from_db()
        self.assertFalse(first.is_reversed)
        self.assertFalse(first.adjustment.is_reversed)
        self.assertEqual(Adjustment.objects.filter(operation=op).count(), 2)
        op.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("800.00"))
        self.assertEqual(item.adjusted_total_price, Decimal("800.00"))

        second.reverse(officer=self.officer, date=date.today(), reason="undo latest")
        op.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("900.00"))
        self.assertEqual(item.adjusted_total_price, Decimal("900.00"))

        first.reverse(officer=self.officer, date=date.today(), reason="undo first")
        op.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("1000.00"))
        self.assertEqual(item.adjusted_total_price, Decimal("1000.00"))

    def test_later_active_adjustment_on_other_item_does_not_block(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1500.00")
        )
        item1 = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        item2 = make_invoice_with_item(
            op, self.template, Decimal("5"), Decimal("100.00")
        )
        make_product_for_item(self.template, item1, Decimal("100.00"))
        first = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item1,
            new_unit_price=Decimal("90.00"),
        )
        first.finalize()
        second = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item2,
            new_unit_price=Decimal("80.00"),
        )
        second.finalize()

        first.reverse(officer=self.officer, date=date.today(), reason="undo item1")
        first.refresh_from_db()
        self.assertTrue(first.is_reversed)
        op.refresh_from_db()
        item1.refresh_from_db()
        item2.refresh_from_db()
        self.assertEqual(item1.adjusted_total_price, Decimal("1000.00"))
        self.assertEqual(item2.adjusted_total_price, Decimal("400.00"))
        self.assertEqual(op.effective_amount, Decimal("1400.00"))


class DirectAdjustmentReversalDelegationTest(TestCase):
    """Reversing the linked Adjustment directly also reverses the row."""

    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()

    def _finalized(self, qty=Decimal("10"), price=Decimal("100.00"), new_price=Decimal("90.00")):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, qty * price
        )
        item = make_invoice_with_item(op, self.template, qty, price)
        make_product_for_item(self.template, item, price)
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=new_price,
        )
        row.finalize()
        return op, item, row

    def test_direct_reversal_delegates_to_item_adjustment(self):
        op, item, row = self._finalized()
        row.adjustment.reverse(
            officer=self.officer, date=date.today(), reason="direct"
        )
        row.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertTrue(row.adjustment.is_reversed)

    def test_direct_reversal_creates_negating_ledger_entries(self):
        op, item, row = self._finalized(
            qty=Decimal("5"), price=Decimal("100.00"), new_price=Decimal("80.00")
        )
        self.assertEqual(op.effective_amount, Decimal("400.00"))
        row.adjustment.reverse(
            officer=self.officer, date=date.today(), reason="direct"
        )
        op.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("500.00"))

    def test_direct_reversal_restores_effective_amount(self):
        op, item, row = self._finalized()
        self.assertEqual(op.effective_amount, Decimal("900.00"))
        row.adjustment.reverse(
            officer=self.officer, date=date.today(), reason="direct"
        )
        op.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("1000.00"))

    def test_direct_reversal_creates_counter_transaction(self):
        op, item, row = self._finalized()
        adj = row.adjustment
        original_tx_count = adj.get_all_transactions().count()
        adj.reverse(officer=self.officer, date=date.today(), reason="direct")
        all_txs = adj.get_all_transactions()
        self.assertEqual(all_txs.count(), original_tx_count + 1)

    def test_direct_reversal_of_earlier_linked_adjustment_is_blocked(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        item = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        make_product_for_item(self.template, item, Decimal("100.00"))
        first = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        first.finalize()
        second = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("80.00"),
        )
        second.finalize()

        with self.assertRaisesMessage(
            ValidationError, "not the latest adjustment for this item"
        ):
            first.adjustment.reverse(
                officer=self.officer, date=date.today(), reason="direct"
            )

        first.refresh_from_db()
        first.adjustment.refresh_from_db()
        self.assertFalse(first.is_reversed)
        self.assertFalse(first.adjustment.is_reversed)
        op.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("800.00"))
        self.assertEqual(item.adjusted_total_price, Decimal("800.00"))

    def test_unfinalized_item_adjustment_cannot_be_reversed(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        item = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        make_product_for_item(self.template, item, Decimal("100.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        self.assertIsNone(row.adjustment)
        with self.assertRaises(ValidationError):
            row.reverse(officer=self.officer, date=date.today(), reason="x")
