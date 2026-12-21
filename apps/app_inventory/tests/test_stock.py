"""Stock query tests for ``apps.app_inventory.stock`` — the movement-based
replacement for the removed ``ProductLedgerEntry`` table.

The stock module answers "what's physically available (qty, value)" and
"what's inbound / outbound" directly from ``InventoryMovementLine`` (the
physical events) plus ``InvoiceItem`` (contract obligations and capital).
"""
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    ProductCapitalValuation,
    ProductTemplate,
)
from apps.app_inventory.stock import (
    capital_delta,
    inventory_value,
    movement_state,
    pending_items,
    portfolio,
    remaining_quantity,
)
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
from apps.app_operation.models.proxies import (
    CapitalValuationOperation,
    ConsumptionOperation,
    DeathOperation,
    PurchaseOperation,
    SaleOperation,
)


def _feed_template(name="Feed Mix"):
    return ProductTemplate.objects.create(
        name=name,
        nature=ProductTemplate.Nature.FEED,
        sub_category="Feed",
        default_unit="Kg",
        minimum_quantity=Decimal("1.00"),
    )


class StockMovementStateTest(TestCase):
    """movement_state() — net physical presence derived from movement lines."""

    def setUp(self):
        self.officer = make_user()
        self.system = Entity.create(EntityType.SYSTEM)
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        self.project = make_project_entity("Farm")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.client = make_entity(EntityType.PERSON, "Client", is_client=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.client,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        self.template = make_commodity_template("Calves")
        self.template.entities.add(self.project)
        self.product = make_product(self.template, entity=self.project)

    def _movement(
        self,
        product,
        proxy_class,
        op_type,
        source,
        destination,
        qty,
        price,
        when=None,
    ):
        """Create an op + invoice item + movement line for *product*."""
        op = make_operation(
            source,
            destination,
            self.officer,
            proxy_class,
            op_type,
            amount=(qty * price).quantize(Decimal("0.01")),
        )
        item = make_invoice_item(op, product.product_template, qty, price)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=when or date.today(),
            officer=self.officer,
        )
        return op, item

    def test_state_zeros_without_movements(self):
        state = movement_state(self.product, as_of=date.today())
        self.assertEqual(state["quantity"], Decimal("0.00"))
        self.assertEqual(state["value"], Decimal("0.00"))

    def test_consumption_valued_at_purchase_price(self):
        """100 kg @ $2 then consume 30 kg leaves 70 kg / $140."""
        feed = _feed_template()
        feed.entities.add(self.project)
        product = make_product(feed, Decimal("2.00"), 100, entity=self.project)
        self._movement(
            product, PurchaseOperation, OperationType.PURCHASE,
            self.project, self.vendor, Decimal("100.00"), Decimal("2.00"),
        )
        self._movement(
            product, ConsumptionOperation, OperationType.CONSUMPTION,
            self.project, self.system, Decimal("30.00"), Decimal("2.00"),
        )
        state = movement_state(product, as_of=date.today())
        self.assertEqual(state["quantity"], Decimal("70.00"))
        self.assertEqual(state["value"], Decimal("140.00"))

    def test_state_as_of_before_movement_is_zero(self):
        """A movement dated today must not count for an as_of of yesterday."""
        self._movement(
            self.product, PurchaseOperation, OperationType.PURCHASE,
            self.project, self.vendor, Decimal("10.00"), Decimal("50.00"),
        )
        state = movement_state(self.product, as_of=date.today() - timedelta(days=1))
        self.assertEqual(state["quantity"], Decimal("0.00"))

    def test_reversed_movement_is_excluded(self):
        """A reversed receipt nets back to zero (the reversal line and its
        reversed original are both excluded from the stock queries)."""
        op, _item = self._movement(
            self.product, PurchaseOperation, OperationType.PURCHASE,
            self.project, self.vendor, Decimal("10.00"), Decimal("50.00"),
        )
        op.movement_lines.first().reverse(self.officer)
        state = movement_state(self.product, as_of=date.today())
        self.assertEqual(state["quantity"], Decimal("0.00"))
        self.assertEqual(state["value"], Decimal("0.00"))

    def test_sale_dispatch_reduces_seller_stock(self):
        """A sale dispatches goods from the seller's stock (net −)."""
        self._movement(
            self.product, PurchaseOperation, OperationType.PURCHASE,
            self.project, self.vendor, Decimal("10.00"), Decimal("50.00"),
        )
        self._movement(
            self.product, SaleOperation, OperationType.SALE,
            self.client, self.project, Decimal("4.00"), Decimal("80.00"),
        )
        state = movement_state(self.product, as_of=date.today())
        self.assertEqual(state["quantity"], Decimal("6.00"))

    def test_sale_buyer_receipt_increases_buyer_stock(self):
        """An internal-client sale gives the buyer's copy a net + receipt."""
        buyer_product = make_product(self.template, entity=self.client, quantity=1)
        self._movement(
            buyer_product, SaleOperation, OperationType.SALE,
            self.client, self.project, Decimal("4.00"), Decimal("80.00"),
        )
        state = movement_state(buyer_product, as_of=date.today())
        self.assertEqual(state["quantity"], Decimal("4.00"))


class StockPortfolioTest(TestCase):
    """portfolio() / inventory_value() — physical availability per entity."""

    def setUp(self):
        self.officer = make_user()
        self.system = Entity.create(EntityType.SYSTEM)
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        self.project = make_project_entity("Farm")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.client = make_entity(EntityType.PERSON, "Client", is_client=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.client,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        self.template = make_product_template()
        self.template.entities.add(self.project)
        self.feed = _feed_template("Feed Mix")
        self.feed.entities.add(self.project)
        self.other_template = make_commodity_template("Sheep")
        self.other_template.entities.add(self.project)

    def _receive(self, product, qty, price):
        op = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=(qty * price).quantize(Decimal("0.01")),
        )
        item = make_invoice_item(op, product.product_template, qty, price)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return product

    def test_portfolio_excludes_zero_quantity_products(self):
        """Only products with a positive net presence appear in the portfolio."""
        received = self._receive(
            make_product(self.other_template, Decimal("80.00"), 3, self.project),
            Decimal("3.00"),
            Decimal("80.00"),
        )
        unmoved = make_product(self.template, Decimal("100.00"), 5, self.project)
        rows = portfolio(self.project, as_of=date.today())
        product_ids = {row["product_id"] for row in rows}
        self.assertIn(received.pk, product_ids)
        self.assertNotIn(unmoved.pk, product_ids)

    def test_portfolio_and_value_after_death_consumption_sale(self):
        """Written-off stock nets to zero; only on-hand stock remains in the
        portfolio and in the inventory value."""
        dead = self._receive(
            make_product(self.template, Decimal("100.00"), 10, self.project),
            Decimal("10.00"),
            Decimal("100.00"),
        )
        consumed = self._receive(
            make_product(self.feed, Decimal("200.00"), 5, self.project),
            Decimal("5.00"),
            Decimal("200.00"),
        )
        sold = self._receive(
            make_product(self.other_template, Decimal("50.00"), 3, self.project),
            Decimal("3.00"),
            Decimal("50.00"),
        )
        available = self._receive(
            make_product(self.other_template, Decimal("25.00"), 7, self.project),
            Decimal("7.00"),
            Decimal("25.00"),
        )

        # Outbound events — the project writes stock off to the system.
        def _outbound(product, proxy, op_type, qty, source, destination):
            op = make_operation(
                source,
                destination,
                self.officer,
                proxy,
                op_type,
                amount=(qty * product.unit_price).quantize(Decimal("0.01")),
            )
            item = make_invoice_item(op, product.product_template, qty, product.unit_price)
            InventoryMovementLine.objects.create(
                operation=op,
                invoice_item=item,
                product=product,
                quantity=qty,
                date=date.today(),
                officer=self.officer,
            )

        from apps.app_operation.models.proxies import DeathOperation

        _outbound(dead, DeathOperation, OperationType.DEATH, Decimal("10.00"), self.project, self.system)
        _outbound(consumed, ConsumptionOperation, OperationType.CONSUMPTION, Decimal("5.00"), self.project, self.system)
        _outbound(sold, SaleOperation, OperationType.SALE, Decimal("3.00"), self.client, self.project)

        rows = portfolio(self.project, as_of=date.today())
        product_ids = {row["product_id"] for row in rows}
        self.assertIn(available.pk, product_ids)
        self.assertNotIn(dead.pk, product_ids)
        self.assertNotIn(consumed.pk, product_ids)
        self.assertNotIn(sold.pk, product_ids)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["quantity"], Decimal("7.00"))
        self.assertEqual(rows[0]["value"], Decimal("175.00"))
        self.assertEqual(inventory_value(self.project, as_of=date.today()), Decimal("175.00"))


class StockPendingItemsTest(TestCase):
    """pending_items() — inbound / outbound contract obligations."""

    def setUp(self):
        self.officer = make_user()
        self.system = Entity.create(EntityType.SYSTEM)
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        self.project = make_project_entity("Farm")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.client = make_entity(EntityType.PERSON, "Client", is_client=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.client,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        self.template = make_commodity_template("Calves")
        self.template.entities.add(self.project)

    def test_pending_inbound_for_unreceived_purchase(self):
        op = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("500.00"),
        )
        item = make_invoice_item(op, self.template, Decimal("5.00"), Decimal("100.00"))
        rows = pending_items(entity=self.project, as_of=date.today())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], item.pk)
        self.assertEqual(rows[0]["issued_qty"], Decimal("5.00"))
        self.assertEqual(rows[0]["pending_qty"], Decimal("5.00"))

    def test_no_pending_for_received_purchase(self):
        op = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("500.00"),
        )
        item = make_invoice_item(op, self.template, Decimal("5.00"), Decimal("100.00"))
        product = make_product(self.template, entity=self.project, quantity=5)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=Decimal("5.00"),
            date=date.today(),
            officer=self.officer,
        )
        self.assertEqual(pending_items(entity=self.project, as_of=date.today()), [])

    def test_pending_outbound_for_undelivered_sale(self):
        op = make_operation(
            self.client,
            self.project,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=Decimal("500.00"),
        )
        make_invoice_item(op, self.template, Decimal("5.00"), Decimal("100.00"))
        rows = pending_items(entity=self.project, as_of=date.today())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["issued_qty"], Decimal("-5.00"))
        self.assertEqual(rows[0]["pending_qty"], Decimal("-5.00"))

    def test_vendor_side_of_purchase_is_not_pending(self):
        """Only the inventory side (the buyer) is owed a receipt; the vendor's
        stock page must not report the buyer's purchase as its own pending."""
        op = make_operation(
            self.project,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("500.00"),
        )
        make_invoice_item(op, self.template, Decimal("5.00"), Decimal("100.00"))

        self.assertEqual(pending_items(entity=self.vendor, as_of=date.today()), [])

    def test_delivered_internal_sale_is_not_pending_on_either_side(self):
        """An internal-client sale writes the seller dispatch (−) and the buyer
        receipt (+) on the same invoice item; once delivered neither entity has
        a pending obligation (the buyer is not a dispatch side)."""
        buyer = Entity.create(
            EntityType.PERSON,
            name="Internal Buyer",
            is_client=True,
            is_internal=True,
            active=True,
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=buyer,
            active=True,
            role=StakeholderRole.CLIENT,
        )

        op = make_operation(
            buyer,
            self.project,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=Decimal("500.00"),
        )
        item = make_invoice_item(op, self.template, Decimal("5.00"), Decimal("100.00"))
        seller_product = make_product(self.template, entity=self.project, quantity=5)
        buyer_product = make_product(self.template, entity=buyer, quantity=5)
        for product in (seller_product, buyer_product):
            InventoryMovementLine.objects.create(
                operation=op,
                invoice_item=item,
                product=product,
                quantity=Decimal("5.00"),
                date=date.today(),
                officer=self.officer,
            )

        self.assertEqual(pending_items(entity=self.project, as_of=date.today()), [])
        self.assertEqual(pending_items(entity=buyer, as_of=date.today()), [])


class CapitalReleaseOnDisposalTest(TestCase):
    """A capital revaluation is released proportionally as stock leaves.

    The mark is computed on ``valued_quantity``; only the share still on hand
    counts, so a sold animal carries no phantom inventory value and a half-sold
    batch keeps half of its mark. The SQL valuation path (``inventory_value``)
    must agree with the row path (``capital_delta``/``movement_state``).
    """

    def setUp(self):
        self.officer = make_user(username="cap_release_officer")
        self.system = Entity.create(EntityType.SYSTEM)
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        self.project = make_project_entity("Farm")
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.client = make_entity(EntityType.PERSON, "Client", is_client=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.client,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        self.template = make_product_template()
        self.template.entities.add(self.project)

    def _op(self, proxy, op_type, source, destination, amount, when=None):
        return proxy.objects.create(
            source=source,
            destination=destination,
            officer=self.officer,
            operation_type=op_type,
            amount=amount,
            date=when or date.today(),
        )

    def _line(self, operation, product, qty, when=None):
        item = make_invoice_item(
            operation, product.product_template, qty, product.unit_price
        )
        product.invoice_items.add(item)
        return InventoryMovementLine.objects.create(
            operation=operation,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=when or date.today(),
            officer=self.officer,
        )

    def _purchase(self, product, qty, when=None):
        op = self._op(
            PurchaseOperation,
            OperationType.PURCHASE,
            self.project,
            self.vendor,
            qty * product.unit_price,
        )
        self._line(op, product, qty, when)
        return op

    def _gain(self, product, amount, when=None):
        op = self._op(
            CapitalValuationOperation,
            OperationType.CAPITAL_GAIN,
            self.system,
            self.project,
            amount,
        )
        # The valuation row carries the effective stock date; the operation
        # itself stays inside the project's open period.
        ProductCapitalValuation.objects.create(
            operation=op,
            product=product,
            amount=amount,
            valued_quantity=product.physical_quantity,
            date=when or date.today(),
            officer=self.officer,
        )
        return op

    def _dispose(self, product, qty, price, op_type, when=None):
        if op_type == OperationType.SALE:
            source, destination = self.client, self.project
            proxy = SaleOperation
        elif op_type == OperationType.DEATH:
            source, destination = self.project, self.system
            proxy = DeathOperation
        else:
            source, destination = self.project, self.system
            proxy = ConsumptionOperation
        op = self._op(proxy, op_type, source, destination, qty * price)
        self._line(op, product, qty, when)
        return op

    def _animal(self, price=Decimal("100.00"), qty=1):
        return make_product(
            self.template, unit_price=price, quantity=qty, entity=self.project
        )

    def test_full_sale_releases_mark(self):
        product = self._animal()
        self._purchase(product, Decimal("1"))
        self._gain(product, Decimal("50.00"))
        self.assertEqual(capital_delta(product), Decimal("50.00"))
        self.assertEqual(inventory_value(self.project), Decimal("150.00"))

        self._dispose(product, Decimal("1"), Decimal("300.00"), OperationType.SALE)

        self.assertEqual(capital_delta(product), Decimal("0.00"))
        self.assertEqual(movement_state(product)["quantity"], Decimal("0.00"))
        self.assertEqual(inventory_value(self.project), Decimal("0.00"))

    def test_partial_sale_scales_mark(self):
        commodity = make_commodity_template("Feed Lot")
        commodity.entities.add(self.project)
        product = make_product(
            commodity, unit_price=Decimal("100.00"), quantity=10, entity=self.project
        )
        self._purchase(product, Decimal("10"))
        self._gain(product, Decimal("500.00"))
        self.assertEqual(inventory_value(self.project), Decimal("1500.00"))

        self._dispose(product, Decimal("5"), Decimal("150.00"), OperationType.SALE)

        self.assertEqual(remaining_quantity(product), Decimal("5.00"))
        self.assertEqual(capital_delta(product), Decimal("250.00"))
        self.assertEqual(inventory_value(self.project), Decimal("750.00"))

    def test_death_releases_mark(self):
        product = self._animal()
        self._purchase(product, Decimal("1"))
        self._gain(product, Decimal("50.00"))

        self._dispose(product, Decimal("1"), Decimal("100.00"), OperationType.DEATH)

        self.assertEqual(capital_delta(product), Decimal("0.00"))
        self.assertEqual(inventory_value(self.project), Decimal("0.00"))

    def test_consumption_releases_mark(self):
        feed = _feed_template()
        feed.entities.add(self.project)
        product = make_product(
            feed, unit_price=Decimal("2.00"), quantity=10, entity=self.project
        )
        self._purchase(product, Decimal("10"))
        self._gain(product, Decimal("4.00"))

        self._dispose(
            product, Decimal("5"), Decimal("2.00"), OperationType.CONSUMPTION
        )

        self.assertEqual(remaining_quantity(product), Decimal("5.00"))
        self.assertEqual(capital_delta(product), Decimal("2.00"))
        self.assertEqual(inventory_value(self.project), Decimal("12.00"))

    def test_as_of_before_disposal_keeps_mark(self):
        # The Jan/Feb 2026 movements predate the fixture entities' creation;
        # backdate their start dates so the entry floor allows them.
        past_start = timezone.make_aware(
            datetime.combine(date(2025, 12, 1), datetime.min.time())
        )
        for party in (self.project, self.vendor, self.client):
            party.start_date = past_start
            party.save()
        product = self._animal()
        self._purchase(product, Decimal("1"), when=date(2026, 1, 1))
        self._gain(product, Decimal("50.00"), when=date(2026, 1, 1))
        self._dispose(
            product, Decimal("1"), Decimal("300.00"), OperationType.SALE,
            when=date(2026, 2, 1),
        )

        as_of = date(2026, 1, 15)
        self.assertEqual(remaining_quantity(product, as_of=as_of), Decimal("1.00"))
        self.assertEqual(capital_delta(product, as_of=as_of), Decimal("50.00"))
        self.assertEqual(inventory_value(self.project, as_of=as_of), Decimal("150.00"))
        self.assertEqual(
            capital_delta(product, as_of=date(2026, 2, 1)), Decimal("0.00")
        )

    def test_obligated_product_keeps_mark_until_received(self):
        """No movement yet: the nominal quantity backs the mark (pre-receipt)."""
        product = self._animal()
        self._gain(product, Decimal("50.00"))

        self.assertEqual(capital_delta(product), Decimal("50.00"))
        self.assertEqual(inventory_value(self.project), Decimal("50.00"))

    def test_zero_valued_quantity_is_ignored(self):
        """A malformed/legacy row with no valued quantity carries no mark."""
        product = self._animal()
        op = self._op(
            CapitalValuationOperation,
            OperationType.CAPITAL_GAIN,
            self.system,
            self.project,
            Decimal("50.00"),
        )
        ProductCapitalValuation.objects.create(
            operation=op,
            product=product,
            amount=Decimal("50.00"),
            valued_quantity=Decimal("0"),
            officer=self.officer,
        )

        self.assertEqual(capital_delta(product), Decimal("0.00"))
