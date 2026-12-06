"""Tests for the sale wizard's stock product picker (select-product page).

The picker shows each on-hand product row with its availability, unit price and
total price (``unit_price × available``). Individually tracked animals have one
unit per row, so their total equals their unit price.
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


def _make_project(name="Test Project"):
    """Create a project entity."""
    return Entity.create(EntityType.PROJECT, name=name)


class SaleSelectProductViewTest(TestCase):
    """Test the select-product page's pricing columns."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="select_product")
        self.project = _make_project()
        self.vendor = make_person_entity(name="Test Vendor", is_vendor=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            role=StakeholderRole.VENDOR,
            active=True,
        )

        # Minimal completed session so the view does not redirect to step 1.
        session = self.client.session
        session[f"sale_wizard_{self.project.pk}"] = {
            "date": date.today().isoformat(),
            "client_id": self.vendor.pk,
            "description": "Test sale",
            "total_amount": "2000.00",
            "items": [],
        }
        session.save()

    def _stocked_product(self, template, quantity, unit_price, unique_id=None):
        """Receive *quantity* of *template* into the project's stock."""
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
            purchase, template, quantity=quantity, unit_price=unit_price
        )
        product = Product.objects.create(
            product_template=template,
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

    def _get_page(self):
        self.client.login(username="select_product", password="testpass")
        return self.client.get(
            reverse("sale_select_product", kwargs={"pk": self.project.pk})
        )

    def test_commodity_row_unit_price_times_available_is_total(self):
        """A commodity row shows its per-unit price and quantity × price total."""
        commodity = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
        )
        self._stocked_product(commodity, quantity="10", unit_price="100.00")

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        rows = response.context["templates"][0][1]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["available"], Decimal("10.00"))
        self.assertEqual(rows[0]["unit_price"], Decimal("100.00"))
        self.assertEqual(rows[0]["total_price"], Decimal("1000.00"))
        self.assertContains(response, "Unit Price")
        self.assertContains(response, "E£ 100.00")
        self.assertContains(response, "E£ 1,000.00")

    def test_animal_row_total_equals_unit_price(self):
        """Each animal row holds one head, so its total equals its unit price."""
        animal = ProductTemplate.objects.create(
            name="Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            default_unit="Head",
        )
        self._stocked_product(
            animal, quantity="1", unit_price="250.00", unique_id="CALF1"
        )

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        rows = response.context["templates"][0][1]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["available"], Decimal("1.00"))
        self.assertEqual(rows[0]["unit_price"], Decimal("250.00"))
        self.assertEqual(rows[0]["total_price"], Decimal("250.00"))
        self.assertContains(response, "E£ 250.00")

    def test_page_exposes_client_side_filter(self):
        """The picker ships a client-side filter above the product cards."""
        commodity = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
        )
        self._stocked_product(commodity, quantity="10", unit_price="100.00")

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="product-filter-form"')
        self.assertContains(response, 'id="filter-q"')
        self.assertContains(response, "data-template-card")
        self.assertContains(response, "data-product-row")
        self.assertEqual(
            response.context["nature_choices"], ProductTemplate.Nature.choices
        )
        self.assertEqual(
            response.context["tracking_choices"],
            ProductTemplate.TrackingMode.choices,
        )

    def test_row_links_to_originating_invoice_item(self):
        """Each stocked row links to the invoice item that received it."""
        commodity = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
        )
        product = self._stocked_product(
            commodity, quantity="10", unit_price="100.00"
        )
        item = product.invoice_items.select_related("operation").get()

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        rows = response.context["templates"][0][1]
        self.assertEqual(rows[0]["invoice_item"], item)
        self.assertContains(
            response,
            f'{reverse("invoice_items_list_view", args=[item.operation_id])}'
            f"#item-{item.pk}",
        )

    def test_product_already_in_invoice_is_marked_and_not_addable(self):
        """An added product is highlighted and offers Edit instead of Add."""
        commodity = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
        )
        product = self._stocked_product(commodity, quantity="10", unit_price="100.00")

        session = self.client.session
        key = f"sale_wizard_{self.project.pk}"
        state = session[key]
        state["items"] = [
            {
                "idx": 0,
                "product_id": product.pk,
                "description": "",
                "quantity": "1",
                "unit_price": "100.00",
            }
        ]
        session[key] = state
        session.save()

        response = self._get_page()

        self.assertEqual(response.status_code, 200)
        rows = response.context["templates"][0][1]
        self.assertTrue(rows[0]["added"])
        self.assertEqual(rows[0]["added_item_idx"], 0)
        self.assertContains(response, "table-success")
        self.assertContains(response, "Added")
        self.assertContains(
            response,
            reverse("sale_edit_item", kwargs={"pk": self.project.pk, "idx": 0}),
        )
        add_url = reverse("sale_add_item", kwargs={"pk": self.project.pk})
        self.assertNotContains(response, f"{add_url}?product_id={product.pk}")
