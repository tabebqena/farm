"""Reversal tests for single-row ``InvoiceItemAdjustment``."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.models import Adjustment, InvoiceItemAdjustmentType
from apps.app_inventory.models import InventoryMovementLine

from .item_adjustment_helpers import (
    link_client,
    link_vendor,
    make_client,
    make_commodity_template,
    make_invoice_with_item,
    make_item_adj,
    make_officer,
    make_product_for_item,
    make_product_template,
    make_project,
    make_purchase_op,
    make_sale_op,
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

    def _quantity_increase_with_receipt(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        item = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        product = make_product_for_item(self.template, item, Decimal("100.00"))
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("10.00"),
            date=date.today(),
            officer=self.officer,
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            self.officer,
            item,
            new_quantity=Decimal("12.00"),
        )
        row.finalize()
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("2.00"),
            date=date.today(),
            officer=self.officer,
        )
        return op, item, product, row

    def test_reversing_quantity_increase_blocked_when_extra_movements_received(self):
        op, item, product, row = self._quantity_increase_with_receipt()
        self.assertEqual(item.adjusted_quantity, Decimal("12.00"))

        with self.assertRaisesMessage(
            ValidationError, "Reverse the movements first"
        ):
            row.reverse(officer=self.officer, date=date.today(), reason="undo")

        row.refresh_from_db()
        row.adjustment.refresh_from_db()
        op.refresh_from_db()
        item.refresh_from_db()
        self.assertFalse(row.is_reversed)
        self.assertFalse(row.adjustment.is_reversed)
        self.assertEqual(op.effective_amount, Decimal("1200.00"))
        self.assertEqual(item.adjusted_quantity, Decimal("12.00"))

        # After reversing the extra receipt, the adjustment can be reversed.
        extra_line = (
            InventoryMovementLine.objects.filter(invoice_item=item)
            .order_by("-pk")
            .first()
        )
        extra_line.reverse(officer=self.officer, date=date.today())
        row.reverse(officer=self.officer, date=date.today(), reason="undo")
        row.refresh_from_db()
        op.refresh_from_db()
        item.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertEqual(op.effective_amount, Decimal("1000.00"))
        self.assertEqual(item.adjusted_quantity, Decimal("10.00"))

    def test_direct_linked_adjustment_reversal_blocked_by_quantity_guard(self):
        op, item, product, row = self._quantity_increase_with_receipt()
        with self.assertRaisesMessage(
            ValidationError, "Reverse the movements first"
        ):
            row.adjustment.reverse(
                officer=self.officer, date=date.today(), reason="direct"
            )
        row.refresh_from_db()
        row.adjustment.refresh_from_db()
        self.assertFalse(row.is_reversed)
        self.assertFalse(row.adjustment.is_reversed)
        op.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("1200.00"))

    def test_reversal_guard_uses_prior_active_quantity_row(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        item = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        product = make_product_for_item(self.template, item, Decimal("100.00"))
        first = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_quantity=Decimal("8.00"),
        )
        first.finalize()
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("8.00"),
            date=date.today(),
            officer=self.officer,
        )
        second = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            self.officer,
            item,
            new_quantity=Decimal("10.00"),
        )
        second.finalize()
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("2.00"),
            date=date.today(),
            officer=self.officer,
        )

        with self.assertRaisesMessage(
            ValidationError, "resulting quantity (8.0000)"
        ):
            second.reverse(officer=self.officer, date=date.today(), reason="undo")

    def test_price_only_reversal_allowed_with_movements(self):
        op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        item = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        product = make_product_for_item(self.template, item, Decimal("100.00"))
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("10.00"),
            date=date.today(),
            officer=self.officer,
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        row.finalize()
        row.reverse(officer=self.officer, date=date.today(), reason="undo price")
        row.refresh_from_db()
        op.refresh_from_db()
        item.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertEqual(op.effective_amount, Decimal("1000.00"))
        self.assertEqual(item.adjusted_unit_price, Decimal("100.00"))

    def test_sale_quantity_increase_reversal_blocked_after_extra_dispatch(self):
        client = make_client("Buyer")
        link_client(self.project, client)
        commodity = make_commodity_template()
        op = make_sale_op(client, self.project, self.officer, Decimal("1000.00"))
        item = make_invoice_with_item(
            op, commodity, Decimal("10"), Decimal("100.00")
        )
        # The sold lot was received on a purchase (20 on hand) so the extra
        # 2-unit dispatch is physically available.
        purchase_op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("2000.00")
        )
        purchase_item = make_invoice_with_item(
            purchase_op, commodity, Decimal("20"), Decimal("100.00")
        )
        product = make_product_for_item(
            commodity, purchase_item, Decimal("100.00")
        )
        product.entity = self.project
        product.save()
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=purchase_op,
            invoice_item=purchase_item,
            product=product,
            quantity=Decimal("20.00"),
            date=date.today(),
            officer=self.officer,
        )
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("10.00"),
            date=date.today(),
            officer=self.officer,
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.SALE_ITEM_INCREASE,
            self.officer,
            item,
            new_quantity=Decimal("12.00"),
        )
        row.finalize()
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("2.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaisesMessage(
            ValidationError, "Reverse the movements first"
        ):
            row.reverse(officer=self.officer, date=date.today(), reason="undo")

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
