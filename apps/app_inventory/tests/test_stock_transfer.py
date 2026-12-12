"""Stock-query contract for STOCK_TRANSFER.

The transfer is bidirectional per ownership: source-owned lines are outbound,
destination-owned lines are inbound. Pending obligations do not include it.
"""

from datetime import date
from decimal import Decimal

from django.test import TestCase

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    Product,
    ProductTemplate,
)
from apps.app_inventory.stock import (
    history_direction_q,
    inventory_value,
    line_direction,
    movement_delta,
    movement_state,
    pending_items,
    portfolio,
)
from apps.app_inventory.tests.general import make_entity, make_invoice_item, make_user
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import StockTransferOperation


def make_internal_project(name):
    return Entity.create(EntityType.PROJECT, name=name, is_internal=True)


class StockTransferQueryTest(TestCase):
    def setUp(self):
        self.officer = make_user("transfer_query_officer")
        self.source = make_internal_project("Source Project")
        self.destination = make_internal_project("Destination Project")
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        Stakeholder.objects.create(
            parent=self.source,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.template = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("0.01"),
        )
        self.template.entities.add(self.source)
        self.template.entities.add(self.destination)
        self.product = self._make_moved_product()
        self.op = self._transfer()
        self.source_line = self.op.movement_lines.get(product=self.product)
        self.destination_product = Product.objects.get(
            entity=self.destination, product_template=self.template
        )
        self.destination_line = self.op.movement_lines.get(
            product=self.destination_product
        )

    def _make_moved_product(self):
        purchase = Operation.objects.create(
            source=self.source,
            destination=self.vendor,
            officer=self.officer,
            operation_type=OperationType.PURCHASE,
            amount=Decimal("55000.00"),
            date=date.today(),
        )
        item = make_invoice_item(
            purchase, self.template, Decimal("5500"), Decimal("10")
        )
        product = Product.objects.create(
            product_template=self.template,
            entity=self.source,
            unit_price=Decimal("10"),
            quantity=5500,
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=item,
            product=product,
            quantity=Decimal("5500"),
            date=date.today(),
            officer=self.officer,
        )
        return product

    def _transfer(self):
        raw_post = {
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-id": "",
            "items-0-quantity": "5500",
            "items-0-unit_price": "10",
            "items-0-description": "",
            "items-0-selected_product": str(self.product.pk),
            "items-0-destination_unique_id": "",
            "items-0-DELETE": "",
        }
        return StockTransferOperation.create(
            operation_type=OperationType.STOCK_TRANSFER,
            source=self.source,
            destination=self.destination,
            amount=Decimal("55000.00"),
            date=date.today(),
            description="Hay transfer",
            officer=self.officer,
            amount_paid=Decimal("0.00"),
            raw_post=raw_post,
            project=self.source,
        )

    # ------------------------------------------------------------------
    # Signed quantities / state
    # ------------------------------------------------------------------

    def test_movement_delta_is_owner_aware(self):
        self.assertEqual(
            movement_delta(self.source_line, self.source.pk), Decimal("-5500.0000")
        )
        self.assertEqual(
            movement_delta(self.destination_line, self.destination.pk),
            Decimal("5500.0000"),
        )
        self.assertEqual(
            movement_delta(self.source_line, 999999), Decimal("0.0000")
        )

    def test_movement_state_moves_between_projects(self):
        self.assertEqual(
            movement_state(self.product)["quantity"], Decimal("0.0000")
        )
        self.assertEqual(
            movement_state(self.destination_product)["quantity"],
            Decimal("5500.0000"),
        )
        self.assertEqual(
            movement_state(self.destination_product)["value"],
            Decimal("55000.0000"),
        )

    def test_portfolio_and_inventory_value(self):
        self.assertNotIn(
            self.product.pk, {row["product_id"] for row in portfolio(self.source)}
        )
        self.assertIn(
            self.destination_product.pk,
            {row["product_id"] for row in portfolio(self.destination)},
        )
        self.assertEqual(inventory_value(self.source), Decimal("0.0000"))
        self.assertEqual(inventory_value(self.destination), Decimal("55000.0000"))

    def test_pending_items_excludes_transfer(self):
        self.assertEqual(pending_items(entity=self.source), [])
        self.assertEqual(pending_items(entity=self.destination), [])

    # ------------------------------------------------------------------
    # Direction classification
    # ------------------------------------------------------------------

    def test_line_direction_forward(self):
        self.assertEqual(line_direction(self.source_line), "OUT")
        self.assertEqual(line_direction(self.destination_line), "IN")

    def test_history_direction_filter(self):
        inbound = InventoryMovementLine.objects.filter(history_direction_q("in"))
        outbound = InventoryMovementLine.objects.filter(history_direction_q("out"))
        self.assertIn(self.destination_line, inbound)
        self.assertNotIn(self.source_line, inbound)
        self.assertIn(self.source_line, outbound)
        self.assertNotIn(self.destination_line, outbound)

    def test_reversal_lines_reverse_direction(self):
        self.op.reverse(officer=self.officer)
        reversal_lines = self.op.movement_lines.filter(reversal_of__isnull=False)
        source_reversal = reversal_lines.get(product=self.product)
        destination_reversal = reversal_lines.get(product=self.destination_product)
        self.assertEqual(line_direction(source_reversal), "IN")
        self.assertEqual(line_direction(destination_reversal), "OUT")
