"""Inventory consistency with effective (adjusted) invoice-item quantities.

Covers Phase A: movement caps, pending obligations, the over-delivery guard,
movement-form JSON and INDIVIDUAL deferred receipt product allocation all read
``InvoiceItem.adjusted_quantity``.
"""

import json
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.app_adjustment.models import InvoiceItemAdjustment, InvoiceItemAdjustmentType
from apps.app_entity.models import EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    InvoiceItem,
    Product,
)
from apps.app_inventory.stock import pending_items
from apps.app_inventory.tests.general import (
    make_commodity_template,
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


class _QuantityAdjustmentFixture(TestCase):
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
        self.client_entity = make_entity(EntityType.PERSON, "Client", is_client=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.client_entity,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        self.template = make_product_template("Calves")
        self.template.entities.add(self.project)

    def _make_purchase(self, qty=Decimal("10.00"), received=None):
        op = make_operation(
            source=self.project,
            destination=self.vendor,
            officer=self.officer,
            proxy_class=PurchaseOperation,
            operation_type=OperationType.PURCHASE,
            amount=(qty * Decimal("100.00")).quantize(Decimal("0.01")),
        )
        item = make_invoice_item(
            op, self.template, quantity=qty, unit_price=Decimal("100.00")
        )
        if received:
            InventoryMovementLine.create_received_movement_lines(
                operation=op,
                invoice_item=item,
                quantity=received,
                date=date.today(),
                officer=self.officer,
                group_key=InventoryMovementLine.next_batch_number(op),
                origin="AUTO",
            )
        return op, item

    def _adjust_qty(self, item, new_quantity, increase=True):
        return InvoiceItemAdjustment.objects.create(
            operation=item.operation,
            invoice_item=item,
            type=(
                InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE
                if increase
                else InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE
            ),
            new_quantity=new_quantity,
            date=date.today(),
            officer=self.officer,
        )


class PurchaseQuantityIncreaseInventoryTest(_QuantityAdjustmentFixture):
    """Increasing the item quantity creates a receivable obligation that the
    inventory layer can actually receive."""

    def test_increase_after_full_receipt_allows_extra_heads(self):
        op, item = self._make_purchase(qty=Decimal("10.00"), received=Decimal("10.00"))
        self.assertEqual(Product.objects.filter(invoice_items=item).count(), 10)

        self._adjust_qty(item, Decimal("12.00"), increase=True)

        rows = pending_items(entity=self.project, as_of=date.today())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["issued_qty"], Decimal("12.00"))
        self.assertEqual(rows[0]["pending_qty"], Decimal("2.00"))

        payload = json.loads(InvoiceItem.build_movement_json(op))
        data = payload[str(item.pk)]
        self.assertEqual(Decimal(str(data["quantity"])), Decimal("12.00"))
        self.assertEqual(Decimal(str(data["max_allowed"])), Decimal("2.00"))

        over = InventoryMovementLine(
            operation=op,
            invoice_item=item,
            product=None,
            quantity=Decimal("3.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            over.full_clean()

    def test_deferred_receipt_creates_new_products_for_extra_heads(self):
        op, item = self._make_purchase(qty=Decimal("10.00"), received=Decimal("10.00"))
        self._adjust_qty(item, Decimal("12.00"), increase=True)
        old_product_ids = set(
            Product.objects.filter(invoice_items=item).values_list("pk", flat=True)
        )

        self.client.login(username=self.officer.username, password="testpass")
        url = reverse(
            "register_deferred_movements", kwargs={"operation_pk": op.pk}
        )
        response = self.client.post(
            url, {"invoice_item": item.pk, "quantity": "2.00", "notes": ""}
        )
        self.assertRedirects(
            response, reverse("operation_detail_view", kwargs={"pk": op.pk})
        )

        products = list(Product.objects.filter(invoice_items=item))
        self.assertEqual(len(products), 12)
        new_products = [p for p in products if p.pk not in old_product_ids]
        self.assertEqual(len(new_products), 2)
        self.assertTrue(all(p.unique_id for p in new_products))

        active_lines = InventoryMovementLine.objects.filter(
            invoice_item=item, reversal_of__isnull=True
        )
        self.assertEqual(active_lines.count(), 12)
        for product in products:
            self.assertEqual(
                active_lines.filter(product=product).count(),
                1,
                f"Product {product.pk} must have exactly one inbound line",
            )

    def test_reversing_increase_restores_quantity_cap(self):
        op, item = self._make_purchase(qty=Decimal("10.00"), received=Decimal("10.00"))
        adj = self._adjust_qty(item, Decimal("12.00"), increase=True)
        InvoiceItemAdjustment.objects.create(
            operation=op,
            invoice_item=item,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_INCREASE,
            new_quantity=Decimal("12.00"),
            date=date.today(),
            officer=self.officer,
            reversal_of=adj,
        )

        payload = json.loads(InvoiceItem.build_movement_json(op))
        data = payload[str(item.pk)]
        self.assertEqual(Decimal(str(data["max_allowed"])), Decimal("0.00"))
        self.assertEqual(
            pending_items(entity=self.project, as_of=date.today()), []
        )


class PurchaseQuantityDecreaseBeforeReceiptTest(_QuantityAdjustmentFixture):
    """Decreasing the item quantity caps receipts at the effective quantity."""

    def test_decrease_before_receipt_caps_movements(self):
        op, item = self._make_purchase(qty=Decimal("10.00"), received=None)
        self._adjust_qty(item, Decimal("8.00"), increase=False)

        payload = json.loads(InvoiceItem.build_movement_json(op))
        data = payload[str(item.pk)]
        self.assertEqual(Decimal(str(data["quantity"])), Decimal("8.00"))
        self.assertEqual(Decimal(str(data["max_allowed"])), Decimal("8.00"))

        rows = pending_items(entity=self.project, as_of=date.today())
        self.assertEqual(rows[0]["issued_qty"], Decimal("8.00"))
        self.assertEqual(rows[0]["pending_qty"], Decimal("8.00"))

        over = InventoryMovementLine(
            operation=op,
            invoice_item=item,
            product=None,
            quantity=Decimal("9.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            over.full_clean()


class MovementDateAwareQuantityTest(_QuantityAdjustmentFixture):
    """Movement validation/caps use the effective quantity as of the movement date."""

    def test_effective_quantity_and_caps_follow_adjustment_date(self):
        op, item = self._make_purchase(qty=Decimal("10.00"), received=None)
        tomorrow = date.today() + timedelta(days=1)
        InvoiceItemAdjustment.objects.create(
            operation=op,
            invoice_item=item,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            new_quantity=Decimal("8.00"),
            date=tomorrow,
            officer=self.officer,
        )
        self.assertEqual(item.adjusted_quantity_as_of(date.today()), Decimal("10"))
        self.assertEqual(item.adjusted_quantity_as_of(tomorrow), Decimal("8"))

        today_json = json.loads(
            InvoiceItem.build_movement_json(op, as_of=date.today())
        )[str(item.pk)]
        tomorrow_json = json.loads(
            InvoiceItem.build_movement_json(op, as_of=tomorrow)
        )[str(item.pk)]
        self.assertEqual(Decimal(str(today_json["max_allowed"])), Decimal("10"))
        self.assertEqual(Decimal(str(tomorrow_json["max_allowed"])), Decimal("8"))

        today_pending = pending_items(entity=self.project, as_of=date.today())
        tomorrow_pending = pending_items(entity=self.project, as_of=tomorrow)
        self.assertEqual(today_pending[0]["issued_qty"], Decimal("10.00"))
        self.assertEqual(tomorrow_pending[0]["issued_qty"], Decimal("8.00"))

        product = make_product(
            self.template, unit_price=Decimal("100.00"), quantity=1, entity=self.project
        )
        item.products.add(product)
        today_line = InventoryMovementLine(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("9.00"),
            date=date.today(),
            officer=self.officer,
        )
        today_line.full_clean()  # 9 <= 10 as of today

        tomorrow_line = InventoryMovementLine(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("9.00"),
            date=tomorrow,
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            tomorrow_line.full_clean()  # 9 > 8 as of tomorrow


class PurchaseDeferredProductAllocationTest(_QuantityAdjustmentFixture):
    """INDIVIDUAL purchase receipts reuse obligated-only products and mint new
    products for any extra heads."""

    def test_reuses_obligated_only_then_creates_new_products(self):
        op, item = self._make_purchase(qty=Decimal("5.00"), received=None)
        obligated = [
            make_product(self.template, entity=self.project, quantity=1)
            for _ in range(2)
        ]
        for product in obligated:
            product.invoice_items.add(item)
        # One already-received animal (has an inbound movement line).
        InventoryMovementLine.create_received_movement_lines(
            operation=op,
            invoice_item=item,
            quantity=Decimal("1.00"),
            date=date.today(),
            officer=self.officer,
            group_key=InventoryMovementLine.next_batch_number(op),
            origin="AUTO",
        )
        old_products = set(
            Product.objects.filter(invoice_items=item).values_list("pk", flat=True)
        )

        created = item.create_movements(
            operation=op,
            qty_to_move=Decimal("4.00"),
            date=date.today(),
            officer=self.officer,
            group_key=InventoryMovementLine.next_batch_number(op),
            origin="MANUAL",
        )

        self.assertEqual(created, 4)
        products = list(Product.objects.filter(invoice_items=item))
        self.assertEqual(len(products), 5)  # 2 obligated + 1 received + 2 new
        new_products = [p for p in products if p.pk not in old_products]
        self.assertEqual(len(new_products), 2)
        active_lines = InventoryMovementLine.objects.filter(
            invoice_item=item, reversal_of__isnull=True
        )
        self.assertEqual(active_lines.count(), 5)
        for product in products:
            self.assertEqual(active_lines.filter(product=product).count(), 1)


class SaleQuantityAdjustmentInventoryTest(_QuantityAdjustmentFixture):
    """Sale movement caps and pending obligations also follow the effective
    quantity."""

    def test_sale_increase_allows_extra_dispatch(self):
        commodity = make_commodity_template("Sale Feed")
        op = make_operation(
            source=self.client_entity,
            destination=self.project,
            officer=self.officer,
            proxy_class=SaleOperation,
            operation_type=OperationType.SALE,
            amount=Decimal("1000.00"),
        )
        item = make_invoice_item(
            op, commodity, quantity=Decimal("10.00"), unit_price=Decimal("100.00")
        )
        product = make_product(commodity, entity=self.project, quantity=10)
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("10.00"),
            date=date.today(),
            officer=self.officer,
        )
        InvoiceItemAdjustment.objects.create(
            operation=op,
            invoice_item=item,
            type=InvoiceItemAdjustmentType.SALE_ITEM_INCREASE,
            new_quantity=Decimal("12.00"),
            date=date.today(),
            officer=self.officer,
        )

        payload = json.loads(InvoiceItem.build_movement_json(op))
        data = payload[str(item.pk)]
        self.assertEqual(Decimal(str(data["quantity"])), Decimal("12.00"))
        self.assertEqual(Decimal(str(data["max_allowed"])), Decimal("2.00"))

        rows = pending_items(entity=self.project, as_of=date.today())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["issued_qty"], Decimal("-12.00"))
        self.assertEqual(rows[0]["pending_qty"], Decimal("-2.00"))

        over = InventoryMovementLine(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("3.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            over.full_clean()
