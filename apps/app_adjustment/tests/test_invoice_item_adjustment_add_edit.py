"""Tests for ADDED/EDITED invoice item adjustments (add/edit/zero)."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentKind,
    InvoiceItemAdjustmentType,
)
from apps.app_inventory.models import InvoiceItem, Product
from apps.app_inventory.stock import pending_items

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


class AddItemAdjustmentTest(TestCase):
    def setUp(self):
        self.officer = make_officer()
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()
        self.commodity = make_commodity_template()

    def _purchase(self, amount=Decimal("1000.00")):
        return make_purchase_op(self.project, self.vendor, self.officer, amount)

    def test_add_multiple_items_creates_rows_adjustments_and_batch(self):
        op = self._purchase()
        rows = InvoiceItemAdjustment.apply_changes(
            op,
            [],
            new_items_data=[
                {
                    "product_template": self.template,
                    "description": "Calf A",
                    "new_quantity": Decimal("1"),
                    "new_unit_price": Decimal("500.00"),
                },
                {
                    "product_template": self.commodity,
                    "description": "Feed",
                    "new_quantity": Decimal("2.5"),
                    "new_unit_price": Decimal("40.00"),
                },
            ],
            reason="add lines",
            date=date.today(),
            officer=self.officer,
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.kind for row in rows}, {InvoiceItemAdjustmentKind.ADDED})
        self.assertEqual({row.batch_number for row in rows}, {1})
        self.assertTrue(all(row.is_active for row in rows))
        header = Adjustment.objects.get(operation=op, is_active=True)
        self.assertEqual(header.type, AdjustmentType.PURCHASE_ADJUSTMENT_INCREASE)
        self.assertEqual(header.amount, Decimal("600.00"))
        op.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("1600.00"))
        self.assertEqual(InvoiceItem.objects.filter(operation=op).count(), 2)
        self.assertFalse(op.movement_lines.exists())

        items = list(op.items.all().order_by("pk"))
        self.assertEqual(items[0].adjusted_quantity, Decimal("1"))
        self.assertEqual(items[0].adjusted_unit_price, Decimal("500.00"))
        self.assertEqual(items[0].adjusted_total_price, Decimal("500.00"))
        self.assertEqual(items[1].adjusted_total_price, Decimal("100.00"))
        self.assertEqual(items[0].origin, "MANUAL")

    def test_edit_added_item_uses_prior_added_row_as_baseline(self):
        op = self._purchase()
        row = InvoiceItemAdjustment.apply_changes(
            op,
            [],
            new_items_data=[
                {
                    "product_template": self.commodity,
                    "new_quantity": Decimal("10"),
                    "new_unit_price": Decimal("100.00"),
                }
            ],
            reason="add",
            date=date.today(),
            officer=self.officer,
        )[0]
        item = row.invoice_item
        edit = InvoiceItemAdjustment.apply_changes(
            op,
            [
                {
                    "item": item,
                    "new_quantity": Decimal("8"),
                    "new_unit_price": None,
                }
            ],
            reason="edit",
            date=date.today(),
            officer=self.officer,
        )[0]
        self.assertEqual(edit.kind, InvoiceItemAdjustmentKind.ADDED)
        self.assertEqual(edit.quantity_delta, Decimal("8"))
        self.assertEqual(edit.value_delta, Decimal("800.00"))
        header = Adjustment.objects.get(operation=op, is_active=True)
        self.assertEqual(header.type, AdjustmentType.PURCHASE_ADJUSTMENT_INCREASE)
        self.assertEqual(header.amount, Decimal("800.00"))
        item.refresh_from_db()
        self.assertEqual(item.adjusted_quantity, Decimal("8"))
        op.refresh_from_db()
        self.assertEqual(op.effective_amount, Decimal("1800.00"))

    def test_zero_added_item_removes_financially(self):
        op = self._purchase()
        row = InvoiceItemAdjustment.apply_changes(
            op,
            [],
            new_items_data=[
                {
                    "product_template": self.commodity,
                    "new_quantity": Decimal("2"),
                    "new_unit_price": Decimal("50.00"),
                }
            ],
            reason="add",
            date=date.today(),
            officer=self.officer,
        )[0]
        item = row.invoice_item
        zero_rows = InvoiceItemAdjustment.apply_changes(
            op,
            [{"item": item, "new_quantity": Decimal("0"), "new_unit_price": None}],
            reason="zero",
            date=date.today(),
            officer=self.officer,
        )
        self.assertEqual(zero_rows, [])
        row.refresh_from_db()
        item.refresh_from_db()
        op.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertEqual(item.adjusted_quantity, Decimal("0"))
        self.assertEqual(item.adjusted_total_price, Decimal("0"))
        self.assertTrue(item.is_void_added_item)
        self.assertEqual(op.effective_amount, Decimal("1000.00"))

    def test_reverse_added_row_voids_item_and_restores_effective_amount(self):
        op = self._purchase()
        row = InvoiceItemAdjustment.apply_changes(
            op,
            [],
            new_items_data=[
                {
                    "product_template": self.commodity,
                    "new_quantity": Decimal("5"),
                    "new_unit_price": Decimal("100.00"),
                }
            ],
            reason="add",
            date=date.today(),
            officer=self.officer,
        )[0]
        item = row.invoice_item
        self.assertFalse(item.is_void_added_item)
        row.reverse(officer=self.officer, date=date.today(), reason="undo add")
        row.refresh_from_db()
        item.refresh_from_db()
        op.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertFalse(row.is_active)
        self.assertFalse(Adjustment.objects.filter(operation=op, is_active=True).exists())
        self.assertTrue(item.is_void_added_item)
        self.assertEqual(item.adjusted_quantity, Decimal("0"))
        self.assertEqual(item.adjusted_unit_price, Decimal("0"))
        self.assertEqual(item.adjusted_total_price, Decimal("0"))
        self.assertEqual(op.effective_amount, Decimal("1000.00"))
        self.assertEqual(pending_items(entity=self.project, as_of=date.today()), [])

    def test_reverse_added_row_blocked_after_movement(self):
        op = self._purchase()
        row = InvoiceItemAdjustment.apply_changes(
            op,
            [],
            new_items_data=[
                {
                    "product_template": self.commodity,
                    "new_quantity": Decimal("5"),
                    "new_unit_price": Decimal("100.00"),
                }
            ],
            reason="add",
            date=date.today(),
            officer=self.officer,
        )[0]
        item = row.invoice_item
        from apps.app_inventory.models import InventoryMovementLine

        product = make_product_for_item(
            self.commodity, item, Decimal("100.00"), quantity=5
        )
        product.entity = self.project
        product.save()
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("5.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaisesMessage(ValidationError, "Reverse the movements first"):
            row.reverse(officer=self.officer, date=date.today(), reason="undo")
        row.refresh_from_db()
        self.assertFalse(row.is_reversed)

    def test_sale_individual_add_quantity_two_rejected(self):
        client = make_client()
        link_client(self.project, client)
        op = make_sale_op(client, self.project, self.officer, Decimal("1000.00"))
        with self.assertRaises(ValidationError):
            InvoiceItemAdjustment.apply_changes(
                op,
                [],
                new_items_data=[
                    {
                        "product_template": self.template,
                        "new_quantity": Decimal("2"),
                        "new_unit_price": Decimal("500.00"),
                    }
                ],
                date=date.today(),
                officer=self.officer,
            )
        self.assertEqual(InvoiceItem.objects.filter(operation=op).count(), 0)

    def test_sale_individual_add_quantity_one_allowed(self):
        client = make_client()
        link_client(self.project, client)
        op = make_sale_op(client, self.project, self.officer, Decimal("1000.00"))
        row = InvoiceItemAdjustment.apply_changes(
            op,
            [],
            new_items_data=[
                {
                    "product_template": self.template,
                    "new_quantity": Decimal("1"),
                    "new_unit_price": Decimal("500.00"),
                }
            ],
            date=date.today(),
            officer=self.officer,
        )[0]
        self.assertEqual(row.kind, InvoiceItemAdjustmentKind.ADDED)
        self.assertEqual(row.invoice_item.adjusted_quantity, Decimal("1"))

    def test_sale_individual_quantity_increase_on_existing_item_rejected(self):
        client = make_client()
        link_client(self.project, client)
        op = make_sale_op(client, self.project, self.officer, Decimal("1000.00"))
        item = make_invoice_with_item(
            op, self.template, Decimal("1"), Decimal("1000.00")
        )
        with self.assertRaises(ValidationError):
            InvoiceItemAdjustment.apply_changes(
                op,
                [
                    {
                        "item": item,
                        "new_quantity": Decimal("2"),
                        "new_unit_price": None,
                    }
                ],
                date=date.today(),
                officer=self.officer,
            )

    def test_edit_existing_item_rejects_fractional_quantity_and_negative_price(self):
        op = self._purchase()
        item = make_invoice_with_item(
            op, self.template, Decimal("10"), Decimal("100.00")
        )
        with self.assertRaises(ValidationError):
            make_item_adj(
                op,
                InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
                self.officer,
                item,
                new_quantity=Decimal("1.5"),
            )
        commodity_item = make_invoice_with_item(
            op, self.commodity, Decimal("10"), Decimal("100.00")
        )
        with self.assertRaises(ValidationError):
            make_item_adj(
                op,
                InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
                self.officer,
                commodity_item,
                new_unit_price=Decimal("-5.00"),
            )

    def test_purchase_price_adjustment_syncs_linked_product_cost_and_reverses(self):
        op = self._purchase()
        item = make_invoice_with_item(
            op, self.commodity, Decimal("10"), Decimal("100.00")
        )
        product = make_product_for_item(self.commodity, item, Decimal("100.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("120.00"),
        )
        row.finalize()
        product.refresh_from_db()
        self.assertEqual(product.unit_price, Decimal("120.00"))
        row.reverse(officer=self.officer, date=date.today(), reason="undo price")
        product.refresh_from_db()
        self.assertEqual(product.unit_price, Decimal("100.00"))

    def test_sale_price_adjustment_does_not_change_product_cost(self):
        client = make_client()
        link_client(self.project, client)
        op = make_sale_op(client, self.project, self.officer, Decimal("1000.00"))
        item = make_invoice_with_item(
            op, self.commodity, Decimal("10"), Decimal("100.00")
        )
        product = make_product_for_item(self.commodity, item, Decimal("100.00"))
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.SALE_ITEM_DECREASE,
            self.officer,
            item,
            new_unit_price=Decimal("150.00"),
        )
        row.finalize()
        product.refresh_from_db()
        self.assertEqual(product.unit_price, Decimal("100.00"))

    def test_new_product_after_purchase_price_adjustment_uses_adjusted_price(self):
        from apps.app_inventory.models import InventoryMovementLine

        op = self._purchase()
        item = make_invoice_with_item(
            op, self.commodity, Decimal("10"), Decimal("100.00")
        )
        row = make_item_adj(
            op,
            InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            self.officer,
            item,
            new_unit_price=Decimal("120.00"),
        )
        row.finalize()
        InventoryMovementLine.create_received_movement_lines(
            operation=op,
            invoice_item=item,
            quantity=Decimal("2"),
            date=date.today(),
            officer=self.officer,
            group_key=InventoryMovementLine.next_batch_number(op),
            origin="MANUAL",
        )
        product = Product.objects.filter(invoice_items=item).first()
        self.assertIsNotNone(product)
        self.assertEqual(product.unit_price, Decimal("120.00"))

    def test_pending_items_reports_added_item_and_void_after_reversal(self):
        op = self._purchase()
        row = InvoiceItemAdjustment.apply_changes(
            op,
            [],
            new_items_data=[
                {
                    "product_template": self.commodity,
                    "new_quantity": Decimal("5"),
                    "new_unit_price": Decimal("100.00"),
                }
            ],
            date=date.today(),
            officer=self.officer,
        )[0]
        rows = pending_items(entity=self.project, as_of=date.today())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["issued_qty"], Decimal("5.00"))
        self.assertEqual(rows[0]["adjusted_quantity"], Decimal("5.00"))
        row.reverse(officer=self.officer, date=date.today(), reason="undo")
        self.assertEqual(pending_items(entity=self.project, as_of=date.today()), [])

    def test_apply_changes_rolls_back_additions_on_invalid_item(self):
        op = self._purchase()
        with self.assertRaises(ValidationError):
            InvoiceItemAdjustment.apply_changes(
                op,
                [],
                new_items_data=[
                    {
                        "product_template": self.commodity,
                        "new_quantity": Decimal("5"),
                        "new_unit_price": Decimal("100.00"),
                    },
                    {
                        "product_template": self.commodity,
                        "new_quantity": Decimal("-1"),
                        "new_unit_price": Decimal("100.00"),
                    },
                ],
                date=date.today(),
                officer=self.officer,
            )
        self.assertEqual(InvoiceItem.objects.filter(operation=op).count(), 0)
        self.assertEqual(
            InvoiceItemAdjustment.objects.filter(operation=op).count(), 0
        )
        self.assertEqual(Adjustment.objects.filter(operation=op).count(), 0)


class AddItemAdjustmentViewTest(TestCase):
    def setUp(self):
        self.officer = make_officer(username="addview_officer")
        self.project = make_project()
        self.vendor = make_vendor()
        link_vendor(self.project, self.vendor)
        self.template = make_product_template()
        self.commodity = make_commodity_template()
        self.op = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        self.item = make_invoice_with_item(
            self.op, self.commodity, Decimal("10"), Decimal("100.00")
        )
        self.client.login(username="addview_officer", password="x")
        self.url = reverse("record_item_adjustment", kwargs={"pk": self.op.pk})
        self.detail_url = reverse("operation_detail_view", kwargs={"pk": self.op.pk})

    def test_get_shows_add_item_fields(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "new_0_product_template")
        self.assertContains(response, "new_0_new_quantity")
        self.assertContains(response, "new_0_new_unit_price")

    def test_post_adds_multiple_items_and_edits_existing(self):
        response = self.client.post(
            self.url,
            {
                "date": date.today().isoformat(),
                "reason": "Add and edit",
                f"item_{self.item.pk}_new_unit_price": "90.00",
                "new_0_product_template": self.template.pk,
                "new_0_description": "New calf",
                "new_0_new_quantity": "1",
                "new_0_new_unit_price": "500.00",
                "new_1_product_template": self.commodity.pk,
                "new_1_description": "Feed",
                "new_1_new_quantity": "2",
                "new_1_new_unit_price": "50.00",
            },
        )
        self.assertRedirects(
            response, self.detail_url, fetch_redirect_response=False
        )
        self.assertEqual(InvoiceItem.objects.filter(operation=self.op).count(), 3)
        rows = list(
            InvoiceItemAdjustment.objects.filter(operation=self.op).order_by("pk")
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            [row.kind for row in rows],
            [
                InvoiceItemAdjustmentKind.EDITED,
                InvoiceItemAdjustmentKind.ADDED,
                InvoiceItemAdjustmentKind.ADDED,
            ],
        )
        self.assertEqual({row.batch_number for row in rows}, {1})
        self.op.refresh_from_db()
        # 1000 - 100 (price edit) + 500 + 100 = 1500
        self.assertEqual(self.op.effective_amount, Decimal("1500.00"))

    def test_post_invalid_new_item_rolls_back_whole_submit(self):
        response = self.client.post(
            self.url,
            {
                "date": date.today().isoformat(),
                "reason": "bad",
                "new_0_product_template": self.template.pk,
                "new_0_new_quantity": "2",  # SALE? no, purchase allows bulk
                "new_0_new_unit_price": "-5",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(InvoiceItem.objects.filter(operation=self.op).count(), 1)
        self.assertEqual(
            InvoiceItemAdjustment.objects.filter(operation=self.op).count(), 0
        )
