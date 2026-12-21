"""Consumption create-form selection contract.

The generic create page (``operation_create_view`` with ``op_type=consumption``)
is the multi-line aggregator: every row picks an existing product and records
its consumed quantity. For consumption the picker must:

- list only the project's **consumable** products
  (FEED/MEDICINE + ``can_be_consumed=True`` — ``accepts_operation(CONSUMPTION)``)
  that are physically on hand as of the operation date;
- show a useful option label (template name + available quantity);
- expose the max allowed quantity per option (``data-available``/``step``);
- reject over-consumption and duplicate product selection server-side.
"""

from datetime import date
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import (
    InventoryMovementLine,
    Product,
    ProductTemplate,
)
from apps.app_inventory.tests.general import (
    make_entity,
    make_invoice_item,
    make_operation,
    make_project_entity,
    make_user,
)
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import PurchaseOperation
from apps.app_base.dates import as_business_date


class ConsumptionCreateFormTestBase(TestCase):
    """Shared fixtures: consumable / excluded products owned by the project."""

    def setUp(self):
        self.client = Client()
        self.system_entity = Entity.create(EntityType.SYSTEM)
        self.officer = make_user(username="officer_consumption_form")
        self.project = make_project_entity("Consumption Farm")
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.client.login(username="officer_consumption_form", password="testpass")

        self.feed_template = self._make_template(
            "Feed Mix", ProductTemplate.Nature.FEED, "Kg"
        )
        self.medicine_template = self._make_template(
            "Vaccine", ProductTemplate.Nature.MEDICINE, "Dose"
        )
        self.animal_template = self._make_template(
            "Calves", ProductTemplate.Nature.ANIMAL, "Head"
        )
        self.non_consumable_feed = self._make_template(
            "Bedding Hay", ProductTemplate.Nature.FEED, "Kg", can_be_consumed=False
        )

        self.feed_product = self._make_moved_product(
            self.project, self.feed_template, Decimal("5.00"), Decimal("2.00")
        )
        self.medicine_product = self._make_moved_product(
            self.project, self.medicine_template, Decimal("10.00"), Decimal("3.00")
        )
        self.animal_product = self._make_moved_product(
            self.project, self.animal_template, Decimal("5.00"), Decimal("100.00")
        )
        self.non_consumable_product = self._make_moved_product(
            self.project, self.non_consumable_feed, Decimal("5.00"), Decimal("1.00")
        )
        # A consumable template with no physically received stock.
        self.zero_stock_product = Product.objects.create(
            product_template=self.feed_template,
            entity=self.project,
            unit_price=Decimal("2.00"),
            quantity=1,
        )
        # A consumable product owned by another project.
        self.other_project = make_project_entity("Other Farm")
        Stakeholder.objects.create(
            parent=self.other_project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.foreign_product = self._make_moved_product(
            self.other_project, self.feed_template, Decimal("5.00"), Decimal("2.00")
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_template(self, name, nature, unit, can_be_consumed=True):
        template = ProductTemplate.objects.create(
            name=name,
            nature=nature,
            sub_category="Feed",
            default_unit=unit,
            minimum_quantity=Decimal("1.00"),
            can_be_consumed=can_be_consumed,
        )
        template.entities.add(self.project)
        return template

    def _make_moved_product(self, entity, template, qty, price):
        """Return an ACTIVE, physically-moved product owned by *entity*."""
        purchase = make_operation(
            entity,
            self.vendor,
            self.officer,
            PurchaseOperation,
            OperationType.PURCHASE,
            amount=(qty * price).quantize(Decimal("0.01")),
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

    def _create_url(self, entity=None):
        return reverse(
            "operation_create_view",
            kwargs={"pk": (entity or self.project).pk, "op_type": "consumption"},
        )

    def _post_lines(self, lines, *, op_date=None, description="Batch consumption"):
        """POST an ``items`` formset with ``(product, qty, price)`` rows."""
        data = {
            "date": (op_date or date.today()).isoformat(),
            "description": description,
            "items-TOTAL_FORMS": str(len(lines)),
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
        }
        for index, (product, qty, price) in enumerate(lines):
            data[f"items-{index}-id"] = ""
            data[f"items-{index}-quantity"] = str(qty)
            data[f"items-{index}-unit_price"] = str(price)
            data[f"items-{index}-description"] = ""
            data[f"items-{index}-selected_product"] = str(product.pk)
            data[f"items-{index}-DELETE"] = ""
        return self.client.post(self._create_url(), data)

    def _consumption_count(self):
        return Operation.objects.filter(
            operation_type=OperationType.CONSUMPTION
        ).count()


class ConsumptionCreateFormSelectionTests(ConsumptionCreateFormTestBase):
    """GET: the picker offers only consumable, on-hand project products."""

    def test_get_lists_only_consumable_on_hand_products(self):
        response = self.client.get(self._create_url())

        self.assertEqual(response.status_code, 200)
        form = response.context["formset"].forms[0]
        selectable = set(
            form.fields["selected_product"].queryset.values_list("pk", flat=True)
        )
        self.assertIn(self.feed_product.pk, selectable)
        self.assertIn(self.medicine_product.pk, selectable)
        self.assertNotIn(self.animal_product.pk, selectable)
        self.assertNotIn(self.non_consumable_product.pk, selectable)
        self.assertNotIn(self.zero_stock_product.pk, selectable)
        self.assertNotIn(self.foreign_product.pk, selectable)

    def test_option_label_shows_name_and_available_quantity(self):
        response = self.client.get(self._create_url())

        form = response.context["formset"].forms[0]
        label = str(
            form.fields["selected_product"].label_from_instance(self.feed_product)
        )
        self.assertIn("Feed Mix", label)
        self.assertIn("5.00", label)
        self.assertIn("Kg", label)
        self.assertIn("available", label)

    def test_options_expose_max_allowed_for_the_quantity_input(self):
        response = self.client.get(self._create_url())

        form = response.context["formset"].forms[0]
        html = str(form["selected_product"])
        self.assertIn('data-available="5.0000"', html)
        self.assertIn('data-step="1.0000"', html)
        self.assertIn('data-unit="Kg"', html)
        self.assertIn('data-price="2.0000"', html)

    def test_non_consumption_form_keeps_the_plain_picker(self):
        """Only the consumption picker is filtered/labelled."""
        death_url = reverse("death_create_view", kwargs={"pk": self.project.pk})
        response = self.client.get(death_url)

        form = response.context["formset"].forms[0]
        self.assertFalse(getattr(form, "enforce_availability", False))
        html = str(form["selected_product"])
        self.assertNotIn("data-available=", html)


class ConsumptionCreateFormPostTests(ConsumptionCreateFormTestBase):
    """POST: multi-line consumption with a server-enforced cap and no dupes."""

    def test_multiple_products_create_one_operation_with_one_line_each(self):
        response = self._post_lines(
            [
                (self.feed_product, Decimal("2.00"), Decimal("2.00")),
                (self.medicine_product, Decimal("4.00"), Decimal("3.00")),
            ]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._consumption_count(), 1)
        op = Operation.objects.get(operation_type=OperationType.CONSUMPTION)
        self.assertEqual(op.items.count(), 2)
        self.assertEqual(op.movement_lines.count(), 2)
        self.assertEqual(op.amount, Decimal("16.00"))
        self.assertEqual(op.get_all_transactions().count(), 0)
        self.assertEqual(as_business_date(op.date), date.today())
        self.assertEqual(op.description, "Batch consumption")

    def test_consumption_equal_to_max_allowed_is_accepted(self):
        response = self._post_lines(
            [(self.feed_product, Decimal("5.00"), Decimal("2.00"))]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._consumption_count(), 1)
        self.feed_product.refresh_from_db()
        self.assertEqual(self.feed_product.status, Product.Status.CONSUMED)

    def test_over_consumption_is_rejected(self):
        response = self._post_lines(
            [(self.feed_product, Decimal("6.00"), Decimal("2.00"))]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Insufficient stock")
        self.assertEqual(self._consumption_count(), 0)
        self.feed_product.refresh_from_db()
        self.assertEqual(self.feed_product.status, Product.Status.ACTIVE)

    def test_duplicate_product_lines_are_rejected(self):
        """The same product may not be consumed on two lines, even under the cap."""
        response = self._post_lines(
            [
                (self.feed_product, Decimal("2.00"), Decimal("2.00")),
                (self.feed_product, Decimal("3.00"), Decimal("2.00")),
            ]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already selected on another line")
        self.assertEqual(self._consumption_count(), 0)
        self.feed_product.refresh_from_db()
        self.assertEqual(self.feed_product.status, Product.Status.ACTIVE)

    def test_non_consumable_product_is_rejected(self):
        response = self._post_lines(
            [(self.animal_product, Decimal("1.00"), Decimal("100.00"))]
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._consumption_count(), 0)

    def test_zero_stock_product_is_rejected(self):
        response = self._post_lines(
            [(self.zero_stock_product, Decimal("1.00"), Decimal("2.00"))]
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._consumption_count(), 0)

    def test_foreign_product_is_rejected(self):
        response = self._post_lines(
            [(self.foreign_product, Decimal("1.00"), Decimal("2.00"))]
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._consumption_count(), 0)

    def test_quantity_not_multiple_of_minimum_is_rejected(self):
        response = self._post_lines(
            [(self.feed_product, Decimal("1.50"), Decimal("2.00"))]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "must be a multiple of the minimum increment")
        self.assertEqual(self._consumption_count(), 0)

    def test_blank_formset_is_rejected(self):
        response = self._post_lines([])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._consumption_count(), 0)
