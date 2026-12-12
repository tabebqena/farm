"""Stock Transfer create-form view tests."""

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
    make_user,
)
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import StockTransferOperation


def make_internal_project(name):
    return Entity.create(EntityType.PROJECT, name=name, is_internal=True)


class StockTransferCreateFormTestBase(TestCase):
    def setUp(self):
        self.client = Client()
        self.officer = make_user("transfer_form_officer")
        self.source = make_internal_project("Source Project")
        self.destination = make_internal_project("Destination Project")
        self.other_project = make_internal_project("Other Project")
        self.vendor = make_entity(EntityType.PERSON, "Vendor", is_vendor=True)
        Stakeholder.objects.create(
            parent=self.source,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.client.login(username="transfer_form_officer", password="testpass")

        self.feed_template = ProductTemplate.objects.create(
            name="Hay",
            nature=ProductTemplate.Nature.FEED,
            sub_category="Feed",
            default_unit="Kg",
            minimum_quantity=Decimal("0.01"),
        )
        self.feed_template.entities.add(self.source)
        self.feed_template.entities.add(self.destination)
        self.animal_template = ProductTemplate.objects.create(
            name="Tagged Calf",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
            has_tag=True,
            minimum_quantity=Decimal("1.00"),
        )
        self.animal_template.entities.add(self.source)
        self.animal_template.entities.add(self.destination)

        self.feed_product = self._make_moved_product(
            self.source, self.feed_template, Decimal("5500"), Decimal("10")
        )
        self.animal_product = self._make_moved_product(
            self.source, self.animal_template, Decimal("1"), Decimal("30000")
        )
        self.animal_product.unique_id = "CALF-1"
        self.animal_product.save()
        self.foreign_product = self._make_moved_product(
            self.other_project, self.feed_template, Decimal("100"), Decimal("10")
        )

    def _make_moved_product(self, entity, template, qty, price):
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

    def _create_url(self):
        return reverse(
            "operation_create_view",
            kwargs={"pk": self.source.pk, "op_type": "stock-transfer"},
        )

    def _post_lines(self, lines, *, op_date=None, description="Transfer"):
        data = {
            "secondary_entity": str(self.destination.pk),
            "date": (op_date or date.today()).isoformat(),
            "description": description,
            "items-TOTAL_FORMS": str(len(lines)),
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
        }
        for index, (product, qty, price, tag) in enumerate(lines):
            data[f"items-{index}-id"] = ""
            data[f"items-{index}-quantity"] = str(qty)
            data[f"items-{index}-unit_price"] = str(price)
            data[f"items-{index}-description"] = ""
            data[f"items-{index}-selected_product"] = str(product.pk)
            data[f"items-{index}-destination_unique_id"] = tag
            data[f"items-{index}-DELETE"] = ""
        return self.client.post(self._create_url(), data)

    def _transfer_count(self):
        return Operation.objects.filter(
            operation_type=OperationType.STOCK_TRANSFER
        ).count()


class StockTransferCreateFormSelectionTests(StockTransferCreateFormTestBase):
    def test_destination_picker_lists_internal_projects_excluding_source(self):
        response = self.client.get(self._create_url())

        self.assertEqual(response.status_code, 200)
        destination_ids = set(
            response.context["entities"].values_list("pk", flat=True)
        )
        self.assertIn(self.destination.pk, destination_ids)
        self.assertIn(self.other_project.pk, destination_ids)
        self.assertNotIn(self.source.pk, destination_ids)

    def test_product_picker_lists_on_hand_source_products(self):
        response = self.client.get(self._create_url())

        form = response.context["formset"].forms[0]
        selectable = set(
            form.fields["selected_product"].queryset.values_list("pk", flat=True)
        )
        self.assertIn(self.feed_product.pk, selectable)
        self.assertIn(self.animal_product.pk, selectable)
        self.assertNotIn(self.foreign_product.pk, selectable)

    def test_individual_option_exposes_source_tag(self):
        response = self.client.get(self._create_url())

        form = response.context["formset"].forms[0]
        html = str(form["selected_product"])
        self.assertIn('data-tag="CALF-1"', html)


class StockTransferCreateFormPostTests(StockTransferCreateFormTestBase):
    def test_post_creates_transfer_and_redirects(self):
        response = self._post_lines(
            [(self.feed_product, Decimal("5500"), Decimal("10"), "")]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._transfer_count(), 1)
        op = Operation.objects.get(operation_type=OperationType.STOCK_TRANSFER)
        self.assertEqual(op.amount, Decimal("55000.0000"))
        self.assertEqual(op.movement_lines.count(), 2)
        self.assertEqual(
            op.get_all_transactions().count(), 1
        )  # one non-cash issuance

    def test_over_transfer_is_rejected(self):
        response = self._post_lines(
            [(self.feed_product, Decimal("6000"), Decimal("10"), "")]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Insufficient stock")
        self.assertEqual(self._transfer_count(), 0)

    def test_duplicate_product_lines_are_rejected(self):
        response = self._post_lines(
            [
                (self.feed_product, Decimal("1000"), Decimal("10"), ""),
                (self.feed_product, Decimal("1000"), Decimal("10"), ""),
            ]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already selected on another line")
        self.assertEqual(self._transfer_count(), 0)

    def test_value_mismatch_is_rejected(self):
        response = self._post_lines(
            [(self.feed_product, Decimal("5500"), Decimal("12"), "")]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "must equal the carried value")
        self.assertEqual(self._transfer_count(), 0)

    def test_individual_over_transfer_is_rejected(self):
        response = self._post_lines(
            [(self.animal_product, Decimal("2"), Decimal("30000"), "CALF-1")]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Insufficient stock")
        self.assertEqual(self._transfer_count(), 0)

    def test_individual_missing_destination_tag_is_rejected(self):
        from apps.app_inventory.forms import InvoiceItemSelectForm

        self.animal_product.unique_id = None
        self.animal_product.save()
        form = InvoiceItemSelectForm(
            data={
                "selected_product": str(self.animal_product.pk),
                "quantity": "1",
                "unit_price": "30000",
                "destination_unique_id": "",
            },
            entity=self.source,
            destination=self.destination,
            operation_type=OperationType.STOCK_TRANSFER,
            enforce_availability=True,
            availability={self.animal_product.pk: Decimal("1")},
        )
        self.assertFalse(form.is_valid())
        self.assertIn(
            "destination tag is required",
            str(form.errors["destination_unique_id"]).lower(),
        )

    def test_individual_quantity_two_rule_rejects_even_with_availability(self):
        """The one-animal-per-line rule is enforced independently of the cap."""
        from apps.app_inventory.forms import InvoiceItemSelectForm

        form = InvoiceItemSelectForm(
            data={
                "selected_product": str(self.animal_product.pk),
                "quantity": "2",
                "unit_price": "30000",
                "destination_unique_id": "CALF-1",
            },
            entity=self.source,
            destination=self.destination,
            operation_type=OperationType.STOCK_TRANSFER,
            enforce_availability=True,
            availability={self.animal_product.pk: Decimal("5")},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("quantity 1", str(form.errors["quantity"]))

    def test_conflicting_destination_tag_is_rejected_with_suggestion(self):
        Product.objects.create(
            product_template=self.animal_template,
            entity=self.destination,
            unit_price=Decimal("30000"),
            quantity=1,
            unique_id="CALF-1",
        )

        response = self._post_lines(
            [(self.animal_product, Decimal("1"), Decimal("30000"), "CALF-1")]
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already used in the destination project")
        self.assertContains(response, "suggestion")
        self.assertEqual(self._transfer_count(), 0)

    def test_new_destination_tag_is_accepted(self):
        response = self._post_lines(
            [(self.animal_product, Decimal("1"), Decimal("30000"), "CALF-2")]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._transfer_count(), 1)
        destination_product = Product.objects.get(
            entity=self.destination, product_template=self.animal_template
        )
        self.assertEqual(destination_product.unique_id, "CALF-2")

    def test_read_only_user_cannot_create_transfer(self):
        reader = make_user("transfer_reader", is_staff=False)
        self.client.logout()
        self.client.login(username="transfer_reader", password="testpass")
        response = self._post_lines(
            [(self.feed_product, Decimal("5500"), Decimal("10"), "")]
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._transfer_count(), 0)
