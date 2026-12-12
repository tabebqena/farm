"""Stock-transfer reversal tests."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    Product,
    ProductTemplate,
)
from apps.app_inventory.stock import movement_state
from apps.app_inventory.tests.general import make_entity, make_invoice_item, make_user
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import StockTransferOperation
from apps.app_transaction.transaction_type import TransactionType


def make_internal_project(name):
    return Entity.create(EntityType.PROJECT, name=name, is_internal=True)


class StockTransferReversalTest(TestCase):
    def setUp(self):
        self.officer = make_user("transfer_reversal_officer")
        self.system = Entity.create(EntityType.SYSTEM)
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

    def _destination_product(self):
        return Product.objects.get(
            entity=self.destination, product_template=self.template
        )

    # ------------------------------------------------------------------
    # Happy path
    # ------------------------------------------------------------------

    def test_reverse_restores_source_and_removes_destination(self):
        self.op.reverse(officer=self.officer)

        self.product.refresh_from_db()
        self.assertEqual(movement_state(self.product)["quantity"], Decimal("5500.0000"))
        self.assertEqual(self.product.status, Product.Status.ACTIVE)

        destination_product = self._destination_product()
        destination_product.refresh_from_db()
        self.assertEqual(destination_product.status, Product.Status.REMOVED)
        self.assertEqual(movement_state(destination_product)["quantity"], Decimal("0.0000"))

    def test_reverse_negates_the_non_cash_issuance(self):
        self.op.reverse(officer=self.officer)

        txs = self.op.get_all_transactions().filter(
            type=TransactionType.STOCK_TRANSFER_ISSUANCE
        )
        self.assertEqual(txs.count(), 2)
        counter = txs.get(reversal_of__isnull=False)
        original = txs.get(reversal_of__isnull=True)
        self.assertEqual(counter.source, original.target)
        self.assertEqual(counter.target, original.source)
        self.assertEqual(counter.amount, original.amount)

    def test_reverse_clears_payables_and_receivables(self):
        self.op.reverse(officer=self.officer)

        self.assertEqual(self.destination.payables_at(date.today()), Decimal("0.0000"))
        self.assertEqual(self.source.receivables_at(date.today()), Decimal("0.0000"))

    def test_reverse_does_not_change_fund_balances(self):
        source_before = self.source.balance
        destination_before = self.destination.balance

        self.op.reverse(officer=self.officer)

        self.source.refresh_from_db()
        self.destination.refresh_from_db()
        self.assertEqual(self.source.balance, source_before)
        self.assertEqual(self.destination.balance, destination_before)

    def test_create_then_reverse_leaves_stock_unchanged(self):
        self.op.reverse(officer=self.officer)
        self.product.refresh_from_db()
        self.assertEqual(
            movement_state(self.product)["quantity"], Decimal("5500.0000")
        )
        self.assertEqual(
            movement_state(self._destination_product())["quantity"],
            Decimal("0.0000"),
        )

    # ------------------------------------------------------------------
    # Guards
    # ------------------------------------------------------------------

    def test_cannot_reverse_already_reversed_operation(self):
        self.op.reverse(officer=self.officer)
        self.op.refresh_from_db()
        with self.assertRaises(ValidationError):
            self.op.reverse(officer=self.officer)

    def test_cannot_reverse_a_reversal(self):
        reversal = self.op.reverse(officer=self.officer)
        with self.assertRaises(ValidationError):
            reversal.reverse(officer=self.officer)

    def test_reverse_blocked_when_destination_product_moved_again(self):
        destination_product = self._destination_product()
        from apps.app_operation.models.proxies import ConsumptionOperation

        ConsumptionOperation.create(
            operation_type=OperationType.CONSUMPTION,
            source=self.destination,
            destination=self.system,
            amount=Decimal("55000.00"),
            date=date.today(),
            description="Consumed hay",
            officer=self.officer,
            amount_paid=Decimal("0.00"),
            raw_post={
                "items-TOTAL_FORMS": "1",
                "items-INITIAL_FORMS": "0",
                "items-MIN_NUM_FORMS": "0",
                "items-MAX_NUM_FORMS": "1000",
                "items-0-id": "",
                "items-0-quantity": "5500",
                "items-0-unit_price": "10",
                "items-0-description": "",
                "items-0-selected_product": str(destination_product.pk),
                "items-0-DELETE": "",
            },
            project=self.destination,
        )

        with self.assertRaises(ValidationError):
            self.op.reverse(officer=self.officer)
