"""Tests for the sale wizard's add/edit item page.

The selected-product card header shows the current unit price and the line
total (quantity × unit price); a client-side script keeps both in sync with
the amount fields.
"""

from datetime import date
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import (
    Entity,
    EntityType,
    Stakeholder,
    StakeholderRole,
)
from apps.app_inventory.models import (
    InventoryMovementLine,
    Product,
    ProductTemplate,
)
from apps.app_inventory.tests.general import (
    make_invoice_item,
    make_operation,
    make_person_entity,
    make_user,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation


class SaleAddItemViewTest(TestCase):
    """Test the pricing shown on the selected-product card header."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="add_item")
        self.project = Entity.create(EntityType.PROJECT, name="Test Project")
        self.vendor = make_person_entity(name="Test Vendor", is_vendor=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            role=StakeholderRole.VENDOR,
            active=True,
        )

        session = self.client.session
        session[f"sale_wizard_{self.project.pk}"] = {
            "date": date.today().isoformat(),
            "client_id": self.vendor.pk,
            "description": "Test sale",
            "total_amount": "2000.00",
            "items": [],
        }
        session.save()

        self.template = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
        )
        self.product = self._stocked_product(quantity="10", unit_price="100.00")

    def _stocked_product(self, quantity, unit_price, unique_id=None):
        """Receive stock of the test template into the project."""
        quantity = Decimal(quantity)
        unit_price = Decimal(unit_price)
        purchase = make_operation(
            source=self.project,
            destination=self.vendor,
            officer=self.officer,
            proxy_class=PurchaseOperation,
            operation_type=OperationType.PURCHASE,
            amount=(quantity * unit_price).quantize(Decimal("0.01")),
        )
        item = make_invoice_item(
            purchase, self.template, quantity=quantity, unit_price=unit_price
        )
        product = Product.objects.create(
            product_template=self.template,
            entity=self.project,
            unit_price=unit_price,
            quantity=int(quantity),
            unique_id=unique_id,
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=item,
            product=product,
            quantity=quantity,
            date=date.today(),
            officer=self.officer,
        )
        return product

    def _login(self):
        self.client.login(username="add_item", password="testpass")

    def test_header_shows_cost_price_and_total_cost(self):
        """The header shows the carried unit cost, not the sale price."""
        self._login()
        response = self.client.get(
            reverse("sale_add_item", kwargs={"pk": self.project.pk}),
            {"product_id": self.product.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cost_price"], Decimal("100.00"))
        self.assertEqual(response.context["total_cost"], Decimal("100.00"))
        self.assertEqual(response.context["profit_loss"], Decimal("0.00"))
        self.assertEqual(response.context["unit_profit_loss"], Decimal("0.00"))
        self.assertContains(response, 'id="header-cost-price"')
        self.assertContains(response, 'id="header-total-cost"')
        self.assertContains(response, 'data-cost-price="100.0000"')
        self.assertNotContains(response, 'id="header-unit-price"')
        self.assertContains(response, "E£ 100.00")

    def test_edit_header_uses_cost_and_reports_profit(self):
        """Edit mode: cost 100, sale 120, qty 3 -> cost 300, P/L 60."""
        session = self.client.session
        key = f"sale_wizard_{self.project.pk}"
        state = session[key]
        state["items"] = [
            {
                "idx": 0,
                "product_id": self.product.pk,
                "description": "",
                "quantity": "3",
                "unit_price": "120.00",
            }
        ]
        session[key] = state
        session.save()
        self._login()

        response = self.client.get(
            reverse(
                "sale_edit_item",
                kwargs={"pk": self.project.pk, "idx": 0},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_cost"], Decimal("300.00"))
        self.assertEqual(response.context["profit_loss"], Decimal("60.00"))
        self.assertEqual(response.context["unit_profit_loss"], Decimal("20.00"))
        self.assertContains(response, "E£ 300.00")
        self.assertContains(response, "E£ 60.00")
        self.assertContains(response, "E£ 20.00")
        self.assertContains(response, 'class="fs-5 money text-success"')

    def test_edit_header_reports_loss(self):
        """Selling below cost shows a negative P/L and the danger colour."""
        session = self.client.session
        key = f"sale_wizard_{self.project.pk}"
        state = session[key]
        state["items"] = [
            {
                "idx": 0,
                "product_id": self.product.pk,
                "description": "",
                "quantity": "2",
                "unit_price": "80.00",
            }
        ]
        session[key] = state
        session.save()
        self._login()

        response = self.client.get(
            reverse(
                "sale_edit_item",
                kwargs={"pk": self.project.pk, "idx": 0},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_cost"], Decimal("200.00"))
        self.assertEqual(response.context["profit_loss"], Decimal("-40.00"))
        self.assertEqual(response.context["unit_profit_loss"], Decimal("-20.00"))
        self.assertContains(response, "-E£ 40.00")
        self.assertContains(response, 'class="fs-5 money text-danger"')

    def test_page_has_live_cost_and_profit_hooks(self):
        """The page ships the client-side refresh for cost and P/L."""
        self._login()
        response = self.client.get(
            reverse("sale_add_item", kwargs={"pk": self.project.pk}),
            {"product_id": self.product.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="sale-item-form"')
        self.assertContains(response, 'id="header-total-cost"')
        self.assertContains(response, 'id="line-profit-loss"')
        self.assertContains(response, 'id="line-profit-loss-per-unit"')
        self.assertContains(response, "function refresh()")
