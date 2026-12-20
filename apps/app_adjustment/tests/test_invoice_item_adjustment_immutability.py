"""Immutability tests for single-row ``InvoiceItemAdjustment``."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.models import InvoiceItemAdjustmentType

from .item_adjustment_helpers import (
    link_vendor,
    make_invoice_with_item,
    make_item_adj,
    make_officer,
    make_product_template,
    make_project,
    make_purchase_op,
    make_vendor,
)


class ImmutabilityTest(TestCase):
    """Fields on the item adjustment row cannot be changed after save."""

    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()
        self.op = make_purchase_op(self.project, self.vendor, self.officer)
        self.item = make_invoice_with_item(
            self.op, self.template, Decimal("10"), Decimal("100.00")
        )

    def _row(self):
        return make_item_adj(
            self.op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            self.item,
            new_unit_price=Decimal("90.00"),
        )

    def test_item_adjustment_operation_is_immutable(self):
        row = self._row()
        other_op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("200.00")
        )
        row.operation = other_op
        with self.assertRaises(ValidationError):
            row.save()

    def test_item_adjustment_type_is_immutable(self):
        row = self._row()
        row.type = InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE
        with self.assertRaises(ValidationError):
            row.save()

    def test_item_fields_are_immutable(self):
        row = self._row()
        row.new_unit_price = Decimal("80.00")
        with self.assertRaises(ValidationError):
            row.save()

    def test_invoice_item_is_immutable(self):
        row = self._row()
        other_op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("200.00")
        )
        other_item = make_invoice_with_item(
            other_op, self.template, Decimal("2"), Decimal("100.00")
        )
        row.invoice_item = other_item
        with self.assertRaises(ValidationError):
            row.save()
