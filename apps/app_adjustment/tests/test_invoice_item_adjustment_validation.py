"""Validation tests for single-row ``InvoiceItemAdjustment``."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.models import (
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentType,
)
from apps.app_entity.models import Entity, EntityType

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


class ValidationTest(TestCase):
    """Model-level validation rules on the single row."""

    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()
        self.op = make_purchase_op(self.project, self.vendor, self.officer)
        self.item = make_invoice_with_item(
            self.op, self.template, Decimal("5"), Decimal("100.00")
        )

    def test_item_adjustment_requires_purchase_or_sale(self):
        from apps.app_entity.models.category import FinancialCategory
        from apps.app_operation.models.proxies import ExpenseOperation

        world = Entity.create(EntityType.WORLD)
        cat, _ = FinancialCategory.objects.get_or_create(
            name="Veterinary Consultation",
            aspect="Medications",
        )
        expense_op = ExpenseOperation.objects.create(
            source=self.project,
            destination=world,
            amount=Decimal("500.00"),
            operation_type="EXPENSE",
            date=date.today(),
            officer=self.officer,
            category=cat,
        )
        row = InvoiceItemAdjustment(
            operation=expense_op,
            invoice_item=self.item,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            new_unit_price=Decimal("90.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_type_must_match_operation(self):
        row = InvoiceItemAdjustment(
            operation=self.op,
            invoice_item=self.item,
            type=InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
            new_unit_price=Decimal("90.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_row_requires_at_least_one_change_field(self):
        row = InvoiceItemAdjustment(
            operation=self.op,
            invoice_item=self.item,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_row_must_belong_to_same_operation(self):
        op2 = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("500.00")
        )
        item_of_op2 = make_invoice_with_item(
            op2, self.template, Decimal("5"), Decimal("100.00")
        )
        row = InvoiceItemAdjustment(
            operation=self.op,
            invoice_item=item_of_op2,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            new_unit_price=Decimal("80.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_world_purchase_cannot_be_adjusted(self):
        world = Entity.create(EntityType.WORLD)
        op = make_purchase_op(self.project, world, self.officer)
        item = make_invoice_with_item(
            op, self.template, Decimal("2"), Decimal("100.00")
        )
        row = InvoiceItemAdjustment(
            operation=op,
            invoice_item=item,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            new_unit_price=Decimal("90.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_apply_changes_rejects_empty_and_reversed_operation(self):
        with self.assertRaises(ValidationError):
            InvoiceItemAdjustment.apply_changes(
                self.op, [], date=date.today(), officer=self.officer
            )
        reversed_op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("100.00")
        )
        reversed_op.reverse(officer=self.officer, date=date.today(), reason="x")
        brave_item = make_invoice_with_item(
            reversed_op, self.template, Decimal("1"), Decimal("100.00")
        )
        with self.assertRaises(ValidationError):
            InvoiceItemAdjustment.apply_changes(
                reversed_op,
                [{"item": brave_item, "new_unit_price": Decimal("90.00")}],
                date=date.today(),
                officer=self.officer,
            )


class DecreaseWithMovementsTest(TestCase):
    """VA3: new quantity must not be less than the already-moved quantity."""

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
        self.product = make_product_for_item(
            self.template, self.item, Decimal("100.00"), quantity=10
        )

    def _simulate_movement(self):
        from apps.app_inventory.models import InventoryMovementLine

        InventoryMovementLine.objects.create(
            operation=self.op,
            invoice_item=self.item,
            product=self.product,
            quantity=Decimal("5.00"),
            date=date.today(),
            officer=self.officer,
        )

    def _row(self, adj_type=None, **kwargs):
        row = InvoiceItemAdjustment(
            operation=self.op,
            invoice_item=self.item,
            type=adj_type or InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            date=date.today(),
            officer=self.officer,
            **kwargs,
        )
        row.full_clean()
        return row

    def test_decrease_quantity_with_moved_products_succeeds(self):
        self._simulate_movement()
        row = self._row(new_quantity=Decimal("8.00"))
        row.save()

    def test_decrease_price_with_moved_products_succeeds(self):
        self._simulate_movement()
        row = self._row(new_unit_price=Decimal("80.00"))
        row.save()

    def test_increase_with_moved_products_succeeds(self):
        self._simulate_movement()
        row = self._row(
            adj_type=InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            new_quantity=Decimal("12.00"),
            new_unit_price=Decimal("110.00"),
        )
        row.save()

    def test_ledger_entry_still_recorded_after_movement(self):
        self._simulate_movement()
        row = make_item_adj(
            self.op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            self.item,
            new_quantity=Decimal("8.00"),
        )
        self.assertEqual(row.quantity_delta, Decimal("-2.00"))
        self.assertEqual(row.value_delta, Decimal("-200.00"))

    def test_decrease_below_moved_quantity_raises(self):
        self._simulate_movement()
        with self.assertRaises(ValidationError):
            self._row(new_quantity=Decimal("3.00"))

    def test_decrease_to_moved_quantity_succeeds(self):
        self._simulate_movement()
        row = self._row(new_quantity=Decimal("5.00"))
        row.save()

    def test_sale_decrease_below_moved_quantity_raises(self):
        client = make_client("Buyer")
        link_client(self.project, client)
        sale_op = make_sale_op(client, self.project, self.officer)
        commodity = make_commodity_template()
        item = make_invoice_with_item(
            sale_op, commodity, Decimal("10"), Decimal("100.00")
        )
        product = make_product_for_item(commodity, item, Decimal("100.00"))
        product.entity = self.project
        product.save()

        from apps.app_inventory.models import InventoryMovementLine

        InventoryMovementLine.objects.create(
            operation=sale_op,
            invoice_item=item,
            product=product,
            quantity=Decimal("8.00"),
            date=date.today(),
            officer=self.officer,
        )
        row = InvoiceItemAdjustment(
            operation=sale_op,
            invoice_item=item,
            type=InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
            new_quantity=Decimal("5.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()
