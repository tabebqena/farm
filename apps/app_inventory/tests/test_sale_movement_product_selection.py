"""SALE movement product selection for added / unlinked invoice items."""

from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from apps.app_adjustment.models import InvoiceItemAdjustment, InvoiceItemAdjustmentType
from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    InvoiceItem,
    Product,
    ProductTemplate,
)
from apps.app_inventory.tests.general import (
    make_entity,
    make_invoice_item,
    make_operation,
    make_product,
    make_product_template,
    make_project_entity,
    make_user,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation, SaleOperation


class SaleMovementProductSelectionTest(TestCase):
    def setUp(self):
        self.officer = make_user()
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        self.project = make_project_entity("Farm")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.client_entity = make_entity(
            EntityType.PERSON, "Client", is_client=True
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=self.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        self.template = make_product_template("Calves")
        self.template.entities.add(self.project)
        self.client.login(username=self.officer.username, password="testpass")

    def _received_product(self, unique_id="CALF-1", entity=None):
        """Create an active tagged calf owned by *entity* (default project)."""
        owner = entity or self.project
        product = Product.objects.create(
            product_template=self.template,
            entity=owner,
            unit_price=Decimal("100.00"),
            quantity=1,
            unique_id=unique_id,
        )
        # Give it an inbound movement so availability is physical stock.
        purchase = make_operation(
            source=owner,
            destination=self.vendor,
            officer=self.officer,
            proxy_class=PurchaseOperation,
            operation_type=OperationType.PURCHASE,
            amount=Decimal("100.00"),
        )
        item = make_invoice_item(
            purchase, self.template, quantity=Decimal("1"), unit_price=Decimal("100.00")
        )
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=item,
            product=product,
            quantity=Decimal("1.00"),
            date=date.today(),
            officer=self.officer,
        )
        return product

    def _sale_with_added_item(self):
        sale = make_operation(
            source=self.client_entity,
            destination=self.project,
            officer=self.officer,
            proxy_class=SaleOperation,
            operation_type=OperationType.SALE,
            amount=Decimal("100.00"),
        )
        row = InvoiceItemAdjustment.apply_changes(
            sale,
            [],
            new_items_data=[
                {
                    "product_template": self.template,
                    "description": "Extra calf",
                    "new_quantity": Decimal("1"),
                    "new_unit_price": Decimal("100.00"),
                }
            ],
            date=date.today(),
            officer=self.officer,
        )[0]
        return sale, row.invoice_item

    def _post_sale_movement(self, sale, item, product, quantity="1"):
        url = reverse("create_sale_movement", kwargs={"operation_pk": sale.pk})
        return self.client.post(
            url,
            {
                "date": date.today().isoformat(),
                "notes": "",
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "lines-0-invoice_item": item.pk,
                "lines-0-product": product.pk,
                "lines-0-quantity": quantity,
            },
        )

    def test_added_sale_item_dispatched_with_selected_product(self):
        sale, item = self._sale_with_added_item()
        product = self._received_product()
        response = self._post_sale_movement(sale, item, product)
        self.assertEqual(response.status_code, 302)
        lines = InventoryMovementLine.objects.filter(
            operation=sale, invoice_item=item, reversal_of__isnull=True
        )
        self.assertEqual(lines.count(), 1)
        self.assertEqual(lines.first().product, product)
        self.assertEqual(lines.first().quantity, Decimal("1.00"))
        self.assertTrue(product.invoice_items.filter(pk=item.pk).exists())

    def test_added_sale_item_rejects_wrong_template_product(self):
        sale, item = self._sale_with_added_item()
        other_template = ProductTemplate.objects.create(
            name="Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
            default_unit="Kg",
        )
        other_template.entities.add(self.project)
        product = make_product(
            other_template,
            unit_price=Decimal("10.00"),
            quantity=5,
            entity=self.project,
        )
        response = self._post_sale_movement(sale, item, product)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            InventoryMovementLine.objects.filter(operation=sale).exists()
        )

    def test_added_sale_item_rejects_product_from_another_project(self):
        sale, item = self._sale_with_added_item()
        other_project = make_project_entity("Other Farm")
        product = Product.objects.create(
            product_template=self.template,
            entity=other_project,
            unit_price=Decimal("100.00"),
            quantity=1,
            unique_id="OTHER-1",
        )
        response = self._post_sale_movement(sale, item, product)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            InventoryMovementLine.objects.filter(operation=sale).exists()
        )

    def test_internal_client_buyer_receipt_created_on_sale_movement(self):
        internal = Entity.create(
            EntityType.PERSON,
            name="Internal Buyer",
            is_client=True,
            is_internal=True,
            active=True,
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=internal,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        sale = make_operation(
            source=internal,
            destination=self.project,
            officer=self.officer,
            proxy_class=SaleOperation,
            operation_type=OperationType.SALE,
            amount=Decimal("100.00"),
        )
        item = InvoiceItem.objects.create(
            operation=sale,
            product_template=self.template,
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
        )
        product = self._received_product()
        response = self._post_sale_movement(sale, item, product)
        self.assertEqual(response.status_code, 302)
        lines = InventoryMovementLine.objects.filter(operation=sale)
        self.assertEqual(lines.count(), 2)
        buyer_lines = lines.filter(product__entity=internal)
        self.assertEqual(buyer_lines.count(), 1)
        self.assertEqual(buyer_lines.first().quantity, Decimal("1.00"))

    def test_sale_individual_quantity_two_movement_rejected(self):
        sale, item = self._sale_with_added_item()
        product = self._received_product()
        response = self._post_sale_movement(sale, item, product, quantity="2")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            InventoryMovementLine.objects.filter(operation=sale).exists()
        )

    def test_sale_item_form_rejects_individual_quantity_two(self):
        from apps.app_operation.forms import SaleItemForm

        product = self._received_product()
        form = SaleItemForm(
            {
                "product_id": product.pk,
                "description": "",
                "quantity": "2",
                "unit_price": "100.00",
            },
            product=product,
            entity=self.project,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("quantity", form.errors)

    def test_invoice_item_clean_rejects_individual_sale_quantity_two(self):
        from django.core.exceptions import ValidationError

        sale = make_operation(
            source=self.client_entity,
            destination=self.project,
            officer=self.officer,
            proxy_class=SaleOperation,
            operation_type=OperationType.SALE,
            amount=Decimal("200.00"),
        )
        with self.assertRaises(ValidationError):
            InvoiceItem.objects.create(
                operation=sale,
                product_template=self.template,
                quantity=Decimal("2"),
                unit_price=Decimal("100.00"),
            )
