"""Tests for the purchase invoice hub's totals.

Line amounts are rounded half-up to 2 decimals before summing, so a many-line
invoice's items total matches its printed/declared total instead of drifting
by accumulated sub-cent fractions.
"""

from datetime import date
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.models import ProductTemplate
from apps.app_inventory.tests.general import make_user


class PurchaseInvoiceViewTest(TestCase):
    """Test the purchase invoice page's items total and difference."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="purchase_invoice")
        self.project = Entity.create(EntityType.PROJECT, name="Test Project")
        self.template = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
        )

    def _set_session(self, items, total_amount):
        session = self.client.session
        session[f"purchase_wizard_{self.project.pk}"] = {
            "date": date.today().isoformat(),
            "vendor_id": None,
            "description": "Test purchase",
            "total_amount": str(total_amount),
            "items": items,
        }
        session.save()

    def _get_page(self):
        self.client.login(username="purchase_invoice", password="testpass")
        return self.client.get(
            reverse("purchase_invoice", kwargs={"pk": self.project.pk})
        )

    def _item(self, idx, quantity, unit_price):
        return {
            "idx": idx,
            "product_template_id": self.template.pk,
            "description": "",
            "quantity": quantity,
            "unit_price": unit_price,
            "unique_id": "",
            "received_qty": "0",
        }

    def test_items_total_sums_rounded_line_totals(self):
        """Ten lines of 1.50 × 10.01 total 150.20, matching the declared total."""
        items = [
            self._item(idx, "1.50", "10.01")
            for idx in range(10)
        ]
        self._set_session(items, "150.20")

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["items_total"], Decimal("150.20"))
        self.assertEqual(response.context["difference"], Decimal("0.00"))
        self.assertTrue(response.context["submit_enabled"])
        self.assertNotContains(response, "short of the declared total")
        self.assertNotContains(response, "exceeds the declared total")

    def test_difference_within_tolerance_is_accepted(self):
        """A one-cent difference stays enabled and is marked as rounding."""
        items = [self._item(0, "5.00", "100.00")]
        self._set_session(items, "500.01")

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["items_total"], Decimal("500.00"))
        self.assertEqual(response.context["difference"], Decimal("0.01"))
        self.assertTrue(response.context["submit_enabled"])
        self.assertContains(
            response,
            "within the accepted tolerance",
        )

    def test_difference_beyond_tolerance_blocks_submit(self):
        items = [self._item(0, "5.00", "100.00")]
        self._set_session(items, "500.02")

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["submit_enabled"])
        self.assertContains(response, "short of the declared total")
