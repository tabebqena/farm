"""View tests for recording multiple item adjustments in one submit."""

from datetime import date
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentType,
)
from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.tests.general import (
    make_invoice_item,
    make_operation,
    make_product_template,
    make_project_entity,
    make_user,
)


class RecordItemAdjustmentViewTests(TestCase):
    """The multi-item form creates one row + linked Adjustment per changed item."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="item_adj_view_officer", is_staff=True)
        self.client.login(username="item_adj_view_officer", password="testpass")
        self.project = make_project_entity("Item Adj Farm")
        self.vendor = Entity.create(
            EntityType.PERSON, "Item Adj Vendor", is_vendor=True
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.template = make_product_template("Calves")
        self.op = make_operation(
            self.project, self.vendor, self.officer, amount=Decimal("1500.00")
        )
        self.item1 = make_invoice_item(
            self.op, self.template, Decimal("10"), Decimal("100.00")
        )
        self.item2 = make_invoice_item(
            self.op, self.template, Decimal("5"), Decimal("100.00")
        )
        self.url = reverse("record_item_adjustment", kwargs={"pk": self.op.pk})
        self.detail_url = reverse("operation_detail_view", kwargs={"pk": self.op.pk})

    def test_get_renders_items(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Calves")
        self.assertContains(response, f"item_{self.item1.pk}_new_quantity")
        self.assertContains(response, f"item_{self.item2.pk}_new_unit_price")

    def test_post_multiple_items_creates_row_and_adjustment_each(self):
        response = self.client.post(
            self.url,
            {
                "date": date.today().isoformat(),
                "reason": "Multi item correction",
                f"item_{self.item1.pk}_new_unit_price": "90.00",
                f"item_{self.item2.pk}_new_quantity": "4",
            },
        )
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)

        rows = list(
            InvoiceItemAdjustment.objects.filter(operation=self.op).order_by("pk")
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.batch_number for row in rows}, {1})
        self.assertEqual(
            [row.type for row in rows],
            [
                InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
                InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            ],
        )
        self.assertEqual(
            [row.adjustment.type for row in rows],
            [
                AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE,
                AdjustmentType.PURCHASE_ITEM_CORRECTION_DECREASE,
            ],
        )
        for row in rows:
            self.assertIsNotNone(row.adjustment)
            self.assertEqual(row.adjustment.get_all_transactions().count(), 1)
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("1300.00"))

    def test_post_no_effective_change_shows_error(self):
        response = self.client.post(
            self.url,
            {
                "date": date.today().isoformat(),
                f"item_{self.item1.pk}_new_unit_price": "100.00",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Net adjustment is zero")
        self.assertFalse(
            InvoiceItemAdjustment.objects.filter(operation=self.op).exists()
        )

    def test_adjustments_list_invoice_items_and_reverse_pages(self):
        self.client.post(
            self.url,
            {
                "date": date.today().isoformat(),
                "reason": "Multi item correction",
                f"item_{self.item1.pk}_new_unit_price": "90.00",
                f"item_{self.item2.pk}_new_quantity": "4",
            },
        )
        row1, row2 = list(
            InvoiceItemAdjustment.objects.filter(operation=self.op).order_by("pk")
        )

        response = self.client.get(
            reverse("adjustments_list_view", kwargs={"pk": self.op.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Calves")
        self.assertContains(response, "New Qty")

        response = self.client.get(
            reverse("invoice_items_list_view", kwargs={"pk": self.op.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Calves")
        self.assertContains(response, "Adjustments")

        response = self.client.get(
            reverse("reverse_item_adjustment", kwargs={"item_adjustment_id": row1.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Calves")

        response = self.client.post(
            reverse("reverse_item_adjustment", kwargs={"item_adjustment_id": row1.pk}),
            {"reversal_reason": "Undo first item"},
        )
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        row1.refresh_from_db()
        row2.refresh_from_db()
        self.assertTrue(row1.is_reversed)
        self.assertTrue(row1.adjustment.is_reversed)
        self.assertFalse(row2.is_reversed)
        self.assertFalse(row2.adjustment.is_reversed)
        self.op.refresh_from_db()
        self.assertEqual(self.op.effective_amount, Decimal("1400.00"))
        self.assertEqual(Adjustment.objects.filter(operation=self.op).count(), 3)

    def test_reverse_earlier_adjustment_on_same_item_blocked(self):
        self.client.post(
            self.url,
            {
                "date": date.today().isoformat(),
                "reason": "First correction",
                f"item_{self.item1.pk}_new_unit_price": "90.00",
            },
        )
        self.client.post(
            self.url,
            {
                "date": date.today().isoformat(),
                "reason": "Second correction",
                f"item_{self.item1.pk}_new_unit_price": "80.00",
            },
        )
        rows = list(
            InvoiceItemAdjustment.objects.filter(
                operation=self.op, invoice_item=self.item1
            ).order_by("pk")
        )
        self.assertEqual(len(rows), 2)

        response = self.client.post(
            reverse("reverse_item_adjustment", kwargs={"item_adjustment_id": rows[0].pk}),
            {"reversal_reason": "Undo older"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "not the latest adjustment for this item")
        rows[0].refresh_from_db()
        self.assertFalse(rows[0].is_reversed)
        self.item1.refresh_from_db()
        self.op.refresh_from_db()
        self.assertEqual(self.item1.adjusted_unit_price, Decimal("80.00"))
        self.assertEqual(self.op.effective_amount, Decimal("1300.00"))
