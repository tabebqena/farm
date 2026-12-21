"""Quantity/value delta computation for single-row item adjustments."""

from datetime import date
from decimal import Decimal

from django.test import TestCase

from apps.app_adjustment.models import InvoiceItemAdjustment, InvoiceItemAdjustmentType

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


class LedgerEntryTest(TestCase):
    """A row computes the correct effective quantity/value deltas."""

    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.client = make_client()
        link_client(self.project, self.client)
        self.template = make_product_template()
        self.commodity = make_commodity_template()

    def _purchase_setup(self, qty, price):
        op = make_purchase_op(self.project, self.vendor, self.officer, qty * price)
        item = make_invoice_with_item(op, self.template, qty, price)
        product = make_product_for_item(self.template, item, price)
        return op, item, product

    def _sale_setup(self, qty, price):
        op = make_sale_op(self.client, self.project, self.officer, qty * price)
        item = make_invoice_with_item(op, self.commodity, qty, price)
        product = make_product_for_item(self.commodity, item, price)
        return op, item, product

    def test_purchase_price_decrease_ledger_entry(self):
        op, item, product = self._purchase_setup(
            qty=Decimal("10"), price=Decimal("100.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        self.assertEqual(row.quantity_delta, Decimal("0.00"))
        self.assertEqual(row.value_delta, Decimal("-100.00"))

    def test_purchase_quantity_decrease_ledger_entry(self):
        op, item, product = self._purchase_setup(
            qty=Decimal("10"), price=Decimal("100.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_quantity=Decimal("8.00"),
        )
        self.assertEqual(row.quantity_delta, Decimal("-2.00"))
        self.assertEqual(row.value_delta, Decimal("-200.00"))

    def test_purchase_removal_ledger_entry(self):
        op, item, product = self._purchase_setup(
            qty=Decimal("5"), price=Decimal("200.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_quantity=Decimal("0"),
        )
        self.assertEqual(row.quantity_delta, Decimal("-5.00"))
        self.assertEqual(row.value_delta, Decimal("-1000.00"))

    def test_sale_price_decrease_ledger_entry(self):
        op, item, product = self._sale_setup(
            qty=Decimal("4"), price=Decimal("50.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("40.00"),
        )
        self.assertEqual(row.quantity_delta, Decimal("0.00"))
        self.assertEqual(row.value_delta, Decimal("-40.00"))

    def test_sale_item_removal_ledger_entry(self):
        op, item, product = self._sale_setup(
            qty=Decimal("3"), price=Decimal("100.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
            self.officer,
            item,
            new_quantity=Decimal("0"),
        )
        self.assertEqual(row.quantity_delta, Decimal("-3.00"))
        self.assertEqual(row.value_delta, Decimal("-300.00"))

    def test_idempotency_key_prevents_duplicate_entries(self):
        op, item, product = self._purchase_setup(
            qty=Decimal("10"), price=Decimal("100.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("90.00"),
        )
        row.save()
        row.refresh_from_db()
        self.assertEqual(row.value_delta, Decimal("-100.00"))

    def test_sequential_rows_use_previous_adjustment_as_baseline(self):
        op, item, product = self._purchase_setup(
            qty=Decimal("10"), price=Decimal("100.00")
        )
        InvoiceItemAdjustment.apply_changes(
            op,
            [{"item": item, "new_unit_price": Decimal("90.00")}],
            date=date.today(),
            officer=self.officer,
        )
        second = InvoiceItemAdjustment.apply_changes(
            op,
            [{"item": item, "new_unit_price": Decimal("80.00")}],
            date=date.today(),
            officer=self.officer,
        )[0]
        self.assertEqual(second.value_delta, Decimal("-200.00"))  # baseline 10*100 -> 10*80
