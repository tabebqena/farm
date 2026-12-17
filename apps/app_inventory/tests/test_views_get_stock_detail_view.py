"""GET request tests for app_inventory views.

Tests that ensure authorized users can make GET requests to pages without errors.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db import connection
from django.test import Client, TestCase
from django.utils import timezone
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    Product,
    ProductTemplate,
)
from apps.app_inventory.tests.general import (
    make_invoice_item,
    make_operation,
    make_product_template,
    make_user,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    ConsumptionOperation,
    PurchaseOperation,
    SaleOperation,
)


class StockDetailViewTest(TestCase):
    """Test GET request to stock detail view."""

    _vendor_seq = 0

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_stock", is_staff=True)
        self.entity = Entity.create(EntityType.PROJECT, name="Farm")

    def _make_present_product(
        self, template, unique_id=None, qty=Decimal("5.00"), price=Decimal("20.00")
    ):
        """Create a physically present product (purchased + moved) for self.entity."""
        StockDetailViewTest._vendor_seq += 1
        vendor = Entity.create(
            EntityType.PERSON,
            name=f"Vendor-{StockDetailViewTest._vendor_seq}",
            is_vendor=True,
        )
        Stakeholder.objects.create(
            parent=self.entity,
            target=vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        op = make_operation(
            self.entity,
            vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=(qty * price).quantize(Decimal("0.01")),
        )
        item = make_invoice_item(op, template, qty, price)
        product = Product.objects.create(
            product_template=template,
            entity=self.entity,
            unit_price=price,
            quantity=int(qty),
            unique_id=unique_id,
        )
        product.invoice_items.add(item)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=date.today(),
            officer=self.officer,
        )
        return product

    def test_authorized_user_can_load_stock_detail(self):
        """Test that logged-in user can view stock detail."""
        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("entity", response.context)

    def test_stock_detail_with_products(self):
        """Test that stock detail view loads with products."""
        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("entity", response.context)

    def test_internal_client_receipt_appears_in_buyer_stock(self):
        """An internal-client sale puts the received product into the buyer's
        live stock (direction-aware stock_detail)."""
        self.client.login(username="officer_stock", password="testpass")
        template = ProductTemplate.objects.create(
            name="Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            tracking_mode=ProductTemplate.TrackingMode.COMMODITY,
            default_unit="Kg",
            minimum_quantity=Decimal("0.01"),
        )
        template.entities.add(self.entity)
        seller_product = self._make_present_product(template, qty=Decimal("4.00"))

        internal_client = Entity.create(
            EntityType.PERSON,
            name="Internal Buyer",
            is_client=True,
            is_internal=True,
            active=True,
        )
        Stakeholder.objects.create(
            parent=self.entity,
            target=internal_client,
            role=StakeholderRole.CLIENT,
            active=True,
        )
        SaleOperation.create_from_session(
            project=self.entity,
            session_data={
                "date": date.today().isoformat(),
                "client_id": internal_client.pk,
                "description": "Transfer",
                "total_amount": "400.00",
                "amount_paid": "0",
                "items": [
                    {
                        "product_id": seller_product.pk,
                        "description": "",
                        "quantity": "4.00",
                        "unit_price": "100.00",
                    }
                ],
            },
            officer=self.officer,
        )

        url = reverse("stock_detail", kwargs={"entity_pk": internal_client.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        present_ids = [
            row["product"].pk
            for row in response.context["physically_present_products"]
        ]
        buyer_clone = Product.objects.get(
            entity=internal_client, product_template=template
        )
        self.assertIn(buyer_clone.pk, present_ids)

    def test_reversed_birth_product_not_in_live_stock(self):
        """After a BIRTH is reversed, the born product leaves the live stock.

        No ``?tab=live`` is required anymore — live (physically present) is the
        default and only view.
        """
        from apps.app_operation.models.proxies import BirthOperation

        # A birth's source is the System entity; the newborn belongs to the
        # project (destination), so it appears in the project's stock live tab.
        system = Entity.create(EntityType.SYSTEM)
        template = ProductTemplate.objects.create(
            name="Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        template.entities.add(self.entity)

        raw_post = {
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-id": "",
            "items-0-product_template": str(template.pk),
            "items-0-quantity": "1",
            "items-0-unit_price": "100.00",
            "items-0-description": "",
            "items-0-unique_id": "",
            "items-0-DELETE": "",
        }
        op = BirthOperation.create(
            operation_type=OperationType.BIRTH,
            source=system,
            destination=self.entity,
            amount=Decimal("100.00"),
            date=date.today(),
            description="Test birth",
            officer=self.officer,
            amount_paid=Decimal("0.00"),
            raw_post=raw_post,
            project=self.entity,
        )
        product = op.movement_lines.first().product
        self.assertEqual(product.entity_id, self.entity.pk)

        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url)
        self.assertIn(product, response.context["products"])

        op.reverse(officer=self.officer, reason="test reversal")

        response = self.client.get(url)
        self.assertNotIn(product, response.context["products"])
        self.assertEqual(product.status, Product.Status.REMOVED)

    def test_stock_detail_has_pagination_and_search_context(self):
        """The reworked page exposes pagination and per-product card context."""
        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("page_obj", response.context)
        self.assertIn("paginator", response.context)
        self.assertIn("physically_present_products", response.context)
        self.assertIn("search_query", response.context)
        self.assertIn("obligated_outbound_qty", response.context)

    def _make_dated_feed(self):
        """Feed bought 10 days ago and fully consumed today (nothing live now)."""
        past = timezone.make_aware(
            datetime.combine(date.today() - timedelta(days=30), datetime.min.time())
        )
        self.entity.start_date = past
        self.entity.save()
        template = ProductTemplate.objects.create(
            name="Dated Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("0.01"),
        )
        template.entities.add(self.entity)
        StockDetailViewTest._vendor_seq += 1
        vendor = Entity.create(
            EntityType.PERSON,
            name=f"Dated Vendor-{StockDetailViewTest._vendor_seq}",
            is_vendor=True,
        )
        vendor.start_date = past
        vendor.save()
        Stakeholder.objects.create(
            parent=self.entity, target=vendor, active=True,
            role=StakeholderRole.VENDOR,
        )
        purchase_op = make_operation(
            self.entity, vendor, self.officer,
            PurchaseOperation, OperationType.PURCHASE, amount=Decimal("500.00"),
        )
        purchase_item = make_invoice_item(
            purchase_op, template, Decimal("5.00"), Decimal("100.00")
        )
        product = Product.objects.create(
            product_template=template, entity=self.entity,
            unit_price=Decimal("100.00"), quantity=5,
        )
        product.invoice_items.add(purchase_item)
        InventoryMovementLine.objects.create(
            operation=purchase_op, invoice_item=purchase_item, product=product,
            quantity=Decimal("5.00"), date=date.today() - timedelta(days=10),
            officer=self.officer,
        )
        system = Entity.create(EntityType.SYSTEM)
        consumption_op = make_operation(
            self.entity, system, self.officer,
            ConsumptionOperation, OperationType.CONSUMPTION, amount=Decimal("500.00"),
        )
        consumption_item = make_invoice_item(
            consumption_op, template, Decimal("5.00"), Decimal("100.00")
        )
        product.invoice_items.add(consumption_item)
        InventoryMovementLine.objects.create(
            operation=consumption_op, invoice_item=consumption_item, product=product,
            quantity=Decimal("5.00"), date=date.today(), officer=self.officer,
        )
        return product

    def test_as_of_snapshot_shows_stock_before_consumption_readonly(self):
        """?as_of= yesterday shows the feed still present, without write actions."""
        product = self._make_dated_feed()
        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})

        today_response = self.client.get(url)
        self.assertEqual(today_response.context["stock_as_of"], date.today())
        self.assertFalse(today_response.context["is_historical_stock"])
        self.assertNotIn(product, today_response.context["products"])

        yesterday = date.today() - timedelta(days=1)
        response = self.client.get(url, {"as_of": yesterday.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["stock_as_of"], yesterday)
        self.assertTrue(response.context["is_historical_stock"])
        self.assertIn(product, response.context["products"])
        entries = response.context["physically_present_products"]
        self.assertEqual(entries[0]["quantity"], Decimal("5.00"))
        self.assertContains(response, f"Historical snapshot as of {yesterday.isoformat()}")
        # Read-only: no quick-consume (or other write) actions on a past date.
        self.assertNotContains(response, "Consume from stock")
        self.assertNotContains(
            response, reverse("quick_consume", kwargs={"entity_pk": self.entity.pk})
        )

    def test_as_of_invalid_and_future_fall_back_to_today(self):
        """Unparseable or future ?as_of= values show live stock."""
        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})

        for raw in ("not-a-date", (date.today() + timedelta(days=30)).isoformat()):
            response = self.client.get(url, {"as_of": raw})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["stock_as_of"], date.today())
            self.assertFalse(response.context["is_historical_stock"])

    def test_physically_present_animal_renders_own_card(self):
        """An individually-tracked animal gets its own card with its tag/ID."""
        template = ProductTemplate.objects.create(
            name="Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        template.entities.add(self.entity)
        product = self._make_present_product(
            template, unique_id="CALF-001", qty=Decimal("1.00"), price=Decimal("100.00")
        )

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "CALF-001")
        entries = response.context["physically_present_products"]
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["is_animal"])
        self.assertEqual(entries[0]["product"].pk, product.pk)

    def test_physically_present_commodity_renders_quantity_and_unit(self):
        """A commodity product card shows its ledger quantity and unit."""
        template = ProductTemplate.objects.create(
            name="Starter Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("1.00"),
        )
        template.entities.add(self.entity)
        self._make_present_product(template, unique_id="FEED-001")

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Starter Feed")
        self.assertContains(response, "Kg")
        entries = response.context["physically_present_products"]
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0]["is_animal"])
        self.assertEqual(entries[0]["quantity"], Decimal("5.00"))

    def test_stock_detail_search_filters_products(self):
        """Searching by tag narrows the physically present products."""
        animal = ProductTemplate.objects.create(
            name="Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        animal.entities.add(self.entity)
        feed = ProductTemplate.objects.create(
            name="Starter Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("1.00"),
        )
        feed.entities.add(self.entity)
        animal_product = self._make_present_product(
            animal, unique_id="CALF-001", qty=Decimal("1.00")
        )
        feed_product = self._make_present_product(feed, unique_id="FEED-001")

        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url, {"q": "CALF"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["search_query"], "CALF")
        product_ids = [p.pk for p in response.context["products"]]
        self.assertIn(animal_product.pk, product_ids)
        self.assertNotIn(feed_product.pk, product_ids)

    def test_template_filter_narrows_present_products(self):
        """Selecting a template shows only that template's stock."""
        animal = ProductTemplate.objects.create(
            name="Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        animal.entities.add(self.entity)
        feed = ProductTemplate.objects.create(
            name="Starter Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("1.00"),
        )
        feed.entities.add(self.entity)
        animal_product = self._make_present_product(
            animal, unique_id="CALF-001", qty=Decimal("1.00")
        )
        feed_product = self._make_present_product(feed, unique_id="FEED-001")

        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url, {"template": animal.pk})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_template"], animal)
        product_ids = [p.pk for p in response.context["products"]]
        self.assertIn(animal_product.pk, product_ids)
        self.assertNotIn(feed_product.pk, product_ids)
        self.assertContains(response, "CALF-001")
        self.assertNotContains(response, "FEED-001")

    def test_template_filter_lists_only_templates_with_present_stock(self):
        """The filter button offers the templates that actually have stock."""
        with_stock = self._feed_template(name="Starter Feed")
        self._make_present_product(with_stock)
        empty = ProductTemplate.objects.create(
            name="Empty Template",
            nature=ProductTemplate.Nature.MEDICINE,
            sub_category="Medicine",
            default_unit="Unit",
            minimum_quantity=Decimal("1.00"),
        )
        empty.entities.add(self.entity)

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )

        filter_templates = list(response.context["templates"])
        self.assertIn(with_stock, filter_templates)
        self.assertNotIn(empty, filter_templates)
        self.assertContains(response, "Filter by template")

    def test_template_filter_with_search_keeps_both_filters(self):
        """Template + text search combine, and pagination keeps both."""
        animal = ProductTemplate.objects.create(
            name="Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
        )
        animal.entities.add(self.entity)
        self._make_present_product(animal, unique_id="CALF-001", qty=Decimal("1.00"))
        self._make_present_product(animal, unique_id="CALF-002", qty=Decimal("1.00"))

        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url, {"template": animal.pk, "q": "CALF-002"})

        product_ids = [p.pk for p in response.context["products"]]
        self.assertEqual(len(product_ids), 1)
        self.assertEqual(response.context["products"][0].unique_id, "CALF-002")
        filter_query = response.context["filter_query"]
        self.assertIn(f"template={animal.pk}", filter_query)
        self.assertIn("q=CALF-002", filter_query)

    def test_unknown_template_filter_param_is_ignored(self):
        """A template id not assigned to the entity falls back to full stock."""
        template = self._feed_template()
        product = self._make_present_product(template)

        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})

        for bad_value in ("not-a-number", "999999"):
            response = self.client.get(url, {"template": bad_value})
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.context["selected_template"])
            self.assertIn(product.pk, [p.pk for p in response.context["products"]])

    def test_template_filter_empty_state_message(self):
        """A template with no matching search shows the template empty state."""
        template = self._feed_template()
        self._make_present_product(template)

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk}),
            {"template": template.pk, "q": "does-not-exist"},
        )

        self.assertContains(response, "No products match your search.")

    def test_obligated_inbound_text_not_shown(self):
        """Obligated Inbound is not physically present — it never appears."""
        # Create an inbound obligation (purchase issued but not yet moved).
        template = ProductTemplate.objects.create(
            name="Starter Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("1.00"),
        )
        template.entities.add(self.entity)
        vendor = Entity.create(EntityType.PERSON, name="Vendor", is_vendor=True)
        Stakeholder.objects.create(
            parent=self.entity,
            target=vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        op = make_operation(
            self.entity,
            vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=Decimal("100.00"),
        )
        make_invoice_item(op, template, Decimal("5.00"), Decimal("20.00"))
        # The unpaid purchase is an obligation without movement.

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Obligated Inbound")

    def test_obligated_outbound_warning_appears_when_present(self):
        """The Obligated Outbound warning renders only when there is an
        obligation."""
        client = Entity.create(EntityType.PERSON, name="Client", is_client=True)
        Stakeholder.objects.create(
            parent=self.entity,
            target=client,
            active=True,
            role=StakeholderRole.CLIENT,
        )
        template = ProductTemplate.objects.create(
            name="Starter Feed",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("1.00"),
        )
        template.entities.add(self.entity)
        op = make_operation(
            client,
            self.entity,
            self.officer,
            SaleOperation,
            OperationType.SALE,
            amount=Decimal("100.00"),
        )
        make_invoice_item(op, template, Decimal("5.00"), Decimal("20.00"))
        # The sale is an outbound obligation without movement.

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "committed for outbound delivery")

    def test_obligated_outbound_warning_absent_when_no_obligation(self):
        """No warning when there is no obligated outbound."""
        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "committed for outbound delivery")

    def _make_consumption(self, product, qty, when=None):
        """Record an outbound consumption movement for *product*."""
        system = Entity.objects.filter(entity_type=EntityType.SYSTEM).first()
        if system is None:
            system = Entity.create(EntityType.SYSTEM)
        op = make_operation(
            self.entity,
            system,
            self.officer,
            ConsumptionOperation,
            OperationType.CONSUMPTION,
            amount=(qty * product.unit_price).quantize(Decimal("0.01")),
        )
        item = make_invoice_item(op, product.product_template, qty, product.unit_price)
        InventoryMovementLine.objects.create(
            operation=op,
            invoice_item=item,
            product=product,
            quantity=qty,
            date=when or date.today(),
            officer=self.officer,
        )
        return op

    def _feed_template(self, name="Starter Feed"):
        template = ProductTemplate.objects.create(
            name=name,
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("1.00"),
        )
        template.entities.add(self.entity)
        return template

    def test_quantity_is_movement_based_not_nominal(self):
        """The page shows the physically present quantity, not the nominal
        ``Product.quantity`` minted at receipt (no contradictory numbers)."""
        template = self._feed_template()
        product = self._make_present_product(
            template, qty=Decimal("100.00"), price=Decimal("2.00")
        )
        self._make_consumption(product, Decimal("30.00"))

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )

        entries = response.context["physically_present_products"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["quantity"], Decimal("70.00"))
        self.assertEqual(entries[0]["value"], Decimal("140.00"))

    def test_future_movement_does_not_hide_present_stock(self):
        """A future-dated dispatch must not remove stock that is on hand today."""
        template = self._feed_template()
        product = self._make_present_product(
            template, qty=Decimal("5.00"), price=Decimal("2.00")
        )
        self._make_consumption(
            product, Decimal("5.00"), when=date.today() + timedelta(days=5)
        )

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        )

        self.assertIn(product.pk, [p.pk for p in response.context["products"]])
        entries = response.context["physically_present_products"]
        self.assertEqual(entries[0]["quantity"], Decimal("5.00"))

    def test_search_without_matches_uses_search_empty_state(self):
        """A search with no results must not claim the entity has no stock."""
        template = self._feed_template()
        self._make_present_product(template)

        self.client.login(username="officer_stock", password="testpass")
        response = self.client.get(
            reverse("stock_detail", kwargs={"entity_pk": self.entity.pk}),
            {"q": "does-not-exist"},
        )

        self.assertContains(response, "No products match your search.")
        self.assertNotContains(response, "No physically present stock for this entity.")

    def test_cards_are_paginated_with_the_page(self):
        """Only one page of products is rendered (cards are paginated too)."""
        template = self._feed_template()
        for _ in range(26):
            self._make_present_product(template)

        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})

        first = self.client.get(url)
        self.assertEqual(len(first.context["physically_present_products"]), 25)
        second = self.client.get(url, {"page": 2})
        self.assertEqual(len(second.context["physically_present_products"]), 1)

    def test_page_query_count_is_bounded(self):
        """The page cost is fixed, not proportional to the entity's products."""
        template = self._feed_template()
        for _ in range(5):
            self._make_present_product(template)

        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(queries), 20)

    def test_nonexistent_entity_stock_returns_404(self):
        """Test that requesting stock for non-existent entity returns 404."""
        self.client.login(username="officer_stock", password="testpass")
        url = reverse("stock_detail", kwargs={"entity_pk": 99999})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 404)

    def test_unauthenticated_user_redirected_from_stock(self):
        """Test that unauthenticated users are redirected from stock detail."""
        url = reverse("stock_detail", kwargs={"entity_pk": self.entity.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
