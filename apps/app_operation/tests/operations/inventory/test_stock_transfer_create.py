"""Stock-transfer creation tests.

A transfer is a stock event plus a non-cash issuance: the destination records
the cost/payable, the source the income/receivable; no fund balance moves.
"""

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
from apps.app_inventory.tests.general import (
    make_entity,
    make_invoice_item,
    make_user,
)
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import StockTransferOperation
from apps.app_transaction.transaction_type import TransactionType


def make_internal_project(name):
    return Entity.create(EntityType.PROJECT, name=name, is_internal=True)


class StockTransferCreateTest(TestCase):
    def setUp(self):
        self.officer = make_user("transfer_officer")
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
        self.feed_template = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("0.01"),
        )
        self.feed_template.entities.add(self.source)
        self.feed_template.entities.add(self.destination)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_moved_product(
        self, entity=None, template=None, qty=Decimal("5500"), price=Decimal("10")
    ):
        entity = entity or self.source
        template = template or self.feed_template
        # Plain operation container: no proxy, so no issuance transaction. The
        # fixture only needs a valid PURCHASE-type parent for the movement.
        purchase = Operation.objects.create(
            source=entity,
            destination=self.vendor,
            officer=self.officer,
            operation_type=OperationType.PURCHASE,
            amount=(qty * price).quantize(Decimal("0.01")),
            date=date.today(),
        )
        item = make_invoice_item(purchase, template, qty, price)
        product = Product.objects.create(
            product_template=template,
            entity=entity,
            unit_price=price,
            quantity=int(qty),
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=purchase,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return product

    def _raw_post(self, product, qty, price, destination_tag=""):
        return {
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-id": "",
            "items-0-quantity": str(qty),
            "items-0-unit_price": str(price),
            "items-0-description": "",
            "items-0-selected_product": str(product.pk),
            "items-0-destination_unique_id": destination_tag,
            "items-0-DELETE": "",
        }

    def _transfer(self, product, qty, price, destination_tag="", **kwargs):
        return StockTransferOperation.create(
            operation_type=OperationType.STOCK_TRANSFER,
            source=self.source,
            destination=self.destination,
            amount=(qty * price).quantize(Decimal("0.01")),
            date=kwargs.pop("date", date.today()),
            description=kwargs.pop("description", "Hay transfer"),
            officer=self.officer,
            amount_paid=Decimal("0.00"),
            raw_post=self._raw_post(product, qty, price, destination_tag),
            project=self.source,
            **kwargs,
        )

    # ------------------------------------------------------------------
    # Commodity transfer
    # ------------------------------------------------------------------

    def test_transfer_moves_stock_and_value(self):
        product = self._make_moved_product()
        source_before = self.source.balance
        destination_before = self.destination.balance

        op = self._transfer(product, Decimal("5500"), Decimal("10"))

        self.assertEqual(op.operation_type, OperationType.STOCK_TRANSFER)
        self.assertEqual(op.amount, Decimal("55000.0000"))
        self.assertEqual(op.movement_lines.count(), 2)  # source out + destination in
        self.assertEqual(
            movement_state(product)["quantity"], Decimal("0.0000")
        )
        self.assertEqual(product.status, Product.Status.TRANSFERRED)

        destination_product = Product.objects.get(
            entity=self.destination, product_template=self.feed_template
        )
        self.assertEqual(destination_product.status, Product.Status.ACTIVE)
        self.assertEqual(destination_product.unit_price, Decimal("10.0000"))
        self.assertEqual(
            movement_state(destination_product)["quantity"], Decimal("5500.0000")
        )
        self.assertEqual(
            movement_state(destination_product)["value"], Decimal("55000.0000")
        )

        self.source.refresh_from_db()
        self.destination.refresh_from_db()
        self.assertEqual(self.source.balance, source_before)
        self.assertEqual(self.destination.balance, destination_before)

    def test_transfer_creates_one_non_cash_issuance(self):
        product = self._make_moved_product()
        op = self._transfer(product, Decimal("5500"), Decimal("10"))

        txs = op.get_all_transactions().filter(
            type=TransactionType.STOCK_TRANSFER_ISSUANCE
        )
        self.assertEqual(txs.count(), 1)
        tx = txs.get()
        self.assertEqual(tx.source, self.destination)
        self.assertEqual(tx.target, self.source)
        self.assertEqual(tx.amount, Decimal("55000.0000"))
        self.assertNotIn(
            TransactionType.STOCK_TRANSFER_ISSUANCE,
            TransactionType.payment_types(),
        )

    def test_transfer_recognises_destination_cost_and_source_receivable(self):
        product = self._make_moved_product()
        self._transfer(product, Decimal("5500"), Decimal("10"))

        self.assertEqual(self.destination.payables_at(date.today()), Decimal("55000.0000"))
        self.assertEqual(self.source.receivables_at(date.today()), Decimal("55000.0000"))
        self.assertEqual(self.destination.profit_loss(), Decimal("-55000.0000"))
        self.assertEqual(self.source.profit_loss(), Decimal("55000.0000"))

    def test_partial_transfer_keeps_source_active(self):
        product = self._make_moved_product(qty=Decimal("5500"), price=Decimal("10"))
        self._transfer(product, Decimal("5000"), Decimal("10"))

        product.refresh_from_db()
        self.assertEqual(product.status, Product.Status.ACTIVE)
        self.assertEqual(movement_state(product)["quantity"], Decimal("500.0000"))
        destination_product = Product.objects.get(
            entity=self.destination, product_template=self.feed_template
        )
        self.assertEqual(
            movement_state(destination_product)["quantity"], Decimal("5000.0000")
        )

    def test_consumption_after_transfer_leaves_destination_cost_in_current_result(self):
        from apps.app_report import reporting

        product = self._make_moved_product()
        self._transfer(product, Decimal("5500"), Decimal("10"))
        destination_product = Product.objects.get(
            entity=self.destination, product_template=self.feed_template
        )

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

        period = self.destination.financial_periods.first()
        result = reporting.current_result(period)
        self.assertEqual(result["realized"], Decimal("-55000.0000"))
        self.assertEqual(result["inventory_end"], Decimal("0.0000"))
        self.assertEqual(result["total"], Decimal("-55000.0000"))

    def test_amount_equals_line_totals(self):
        product = self._make_moved_product()
        op = self._transfer(product, Decimal("5500"), Decimal("10"))
        self.assertEqual(
            op.amount,
            sum(
                (item.adjusted_total_price for item in op.items.all()),
                Decimal("0.00"),
            ),
        )

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def test_source_must_be_project(self):
        person = make_entity(EntityType.PERSON, "Person Source")
        product = self._make_moved_product()
        op = StockTransferOperation(
            source=person,
            destination=self.destination,
            amount=Decimal("10"),
            operation_type=OperationType.STOCK_TRANSFER,
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_must_be_internal_project(self):
        external = Entity.create(EntityType.PROJECT, name="External Project")
        product = self._make_moved_product()
        op = StockTransferOperation(
            source=self.source,
            destination=external,
            amount=Decimal("10"),
            operation_type=OperationType.STOCK_TRANSFER,
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_must_be_a_project(self):
        person = make_entity(EntityType.PERSON, "Person Destination")
        op = StockTransferOperation(
            source=self.source,
            destination=person,
            amount=Decimal("10"),
            operation_type=OperationType.STOCK_TRANSFER,
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            op.save()

    def test_source_and_destination_must_differ(self):
        product = self._make_moved_product()
        op = StockTransferOperation(
            source=self.source,
            destination=self.source,
            amount=Decimal("10"),
            operation_type=OperationType.STOCK_TRANSFER,
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_is_required(self):
        op = StockTransferOperation(
            source=self.source,
            destination=None,
            amount=Decimal("10"),
            operation_type=OperationType.STOCK_TRANSFER,
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            op.save()

    def test_model_backstop_rejects_taken_destination_tag(self):
        from types import SimpleNamespace

        from apps.app_inventory.models import InvoiceItem

        animal_template = ProductTemplate.objects.create(
            name="Tagged Calf",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
            has_tag=True,
            minimum_quantity=Decimal("1.00"),
        )
        animal_template.entities.add(self.source)
        animal_template.entities.add(self.destination)
        animal = self._make_moved_product(
            template=animal_template, qty=Decimal("1"), price=Decimal("30000")
        )
        animal.unique_id = "CALF-1"
        animal.save()
        Product.objects.create(
            product_template=animal_template,
            entity=self.destination,
            unit_price=Decimal("30000"),
            quantity=1,
            unique_id="TAKEN",
        )
        item = InvoiceItem.objects.create(
            operation=Operation.objects.create(
                source=self.source,
                destination=self.vendor,
                officer=self.officer,
                operation_type=OperationType.PURCHASE,
                amount=Decimal("30000.00"),
                date=date.today(),
            ),
            product_template=animal_template,
            quantity=Decimal("1"),
            unit_price=Decimal("30000"),
        )
        op = StockTransferOperation(
            source=self.source,
            destination=self.destination,
            amount=Decimal("30000"),
            operation_type=OperationType.STOCK_TRANSFER,
            date=date.today(),
            officer=self.officer,
        )
        form = SimpleNamespace(
            cleaned_data={
                "selected_product": animal,
                "destination_unique_id": "TAKEN",
            },
            instance=item,
        )
        with self.assertRaises(ValidationError):
            op._build_transfer_lines(item, form, group_key=1)

    def test_model_backstop_rejects_duplicate_destination_tags(self):
        from types import SimpleNamespace

        from apps.app_inventory.models import InvoiceItem

        animal_template = ProductTemplate.objects.create(
            name="Tagged Calf",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
            has_tag=True,
            minimum_quantity=Decimal("1.00"),
        )
        animal_template.entities.add(self.source)
        animal_template.entities.add(self.destination)
        animal = self._make_moved_product(
            template=animal_template, qty=Decimal("1"), price=Decimal("30000")
        )
        item = InvoiceItem.objects.create(
            operation=Operation.objects.create(
                source=self.source,
                destination=self.vendor,
                officer=self.officer,
                operation_type=OperationType.PURCHASE,
                amount=Decimal("30000.00"),
                date=date.today(),
            ),
            product_template=animal_template,
            quantity=Decimal("1"),
            unit_price=Decimal("30000"),
        )
        op = StockTransferOperation(
            source=self.source,
            destination=self.destination,
            amount=Decimal("30000"),
            operation_type=OperationType.STOCK_TRANSFER,
            date=date.today(),
            officer=self.officer,
        )
        op._transfer_destination_tags = {"CALF-1"}
        form = SimpleNamespace(
            cleaned_data={
                "selected_product": animal,
                "destination_unique_id": "CALF-1",
            },
            instance=item,
        )
        with self.assertRaises(ValidationError):
            op._build_transfer_lines(item, form, group_key=1)

    def test_over_transfer_is_rejected(self):
        product = self._make_moved_product(qty=Decimal("10"), price=Decimal("10"))
        with self.assertRaises((ValidationError, ValueError)):
            self._transfer(product, Decimal("11"), Decimal("10"))

    def test_value_must_equal_carried_price(self):
        product = self._make_moved_product(qty=Decimal("10"), price=Decimal("10"))
        with self.assertRaises((ValidationError, ValueError)):
            self._transfer(product, Decimal("10"), Decimal("12"))

    # ------------------------------------------------------------------
    # Individual animal / destination tag
    # ------------------------------------------------------------------

    def test_individual_animal_keeps_tag_when_free(self):
        animal_template = ProductTemplate.objects.create(
            name="Tagged Calf",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
            has_tag=True,
            minimum_quantity=Decimal("1.00"),
        )
        animal_template.entities.add(self.source)
        animal_template.entities.add(self.destination)
        product = self._make_moved_product(
            template=animal_template, qty=Decimal("1"), price=Decimal("30000")
        )
        product.unique_id = "CALF-1"
        product.save()

        self._transfer(
            product, Decimal("1"), Decimal("30000"), destination_tag=""
        )

        destination_product = Product.objects.get(
            entity=self.destination, product_template=animal_template
        )
        self.assertEqual(destination_product.unique_id, "CALF-1")
        self.assertEqual(destination_product.status, Product.Status.ACTIVE)
        self.assertEqual(product.status, Product.Status.TRANSFERRED)

    def test_individual_animal_conflicting_tag_is_rejected(self):
        animal_template = ProductTemplate.objects.create(
            name="Tagged Calf",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
            has_tag=True,
            minimum_quantity=Decimal("1.00"),
        )
        animal_template.entities.add(self.source)
        animal_template.entities.add(self.destination)
        product = self._make_moved_product(
            template=animal_template, qty=Decimal("1"), price=Decimal("30000")
        )
        product.unique_id = "CALF-1"
        product.save()
        Product.objects.create(
            product_template=animal_template,
            entity=self.destination,
            unit_price=Decimal("30000"),
            quantity=1,
            unique_id="CALF-1",
        )

        with self.assertRaises((ValidationError, ValueError)):
            self._transfer(
                product, Decimal("1"), Decimal("30000"), destination_tag="CALF-1"
            )
