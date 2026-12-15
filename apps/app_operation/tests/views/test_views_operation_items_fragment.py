"""Tests for the lazy "Show Items" fragment and list affordances.

The operation lists must not load invoice items / expense lines before a
click: button visibility is type-based (``Operation.has_line_items``) and
the rows are fetched by ``OperationItemsFragmentView`` on demand. These
tests pin both halves of that contract, plus the inline description
expand rendered on both lists.
"""

import datetime
from decimal import Decimal

from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_entity.models.category import FinancialCategory
from apps.app_inventory.tests.general import (
    make_invoice_item,
    make_operation,
    make_product_template,
    make_project_entity,
    make_user,
)
from apps.app_operation.models.expense_line import ExpenseLine
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CashInjectionOperation,
    ExpenseOperation,
)


class OperationItemsFragmentTest(TestCase):
    """GET tests for the on-demand items fragment endpoint."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_items", is_staff=True)
        self.client.login(username="officer_items", password="testpass")

        self.project = make_project_entity("Items Farm")
        self.vendor = Entity.create(
            EntityType.PERSON, "Items Vendor", is_vendor=True, is_client=True
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.world = Entity.create(EntityType.WORLD)
        self.template = make_product_template("Calves")

    def _fragment_url(self, op):
        return reverse("operation_items_fragment", kwargs={"pk": op.pk})

    def _make_purchase(self, amount=Decimal("500.00")):
        return make_operation(
            self.project, self.vendor, self.officer, amount=amount
        )

    def _make_expense(self):
        return make_operation(
            self.project,
            self.world,
            self.officer,
            ExpenseOperation,
            OperationType.EXPENSE,
            amount=Decimal("20.00"),
        )

    def test_purchase_invoice_items_fragment(self):
        """A purchase fragment lists its (adjusted) invoice items."""
        purchase = self._make_purchase()
        item = make_invoice_item(
            purchase, self.template, Decimal("5.00"), Decimal("100.00")
        )
        item.description = "First lot of calves"
        item.save()

        response = self.client.get(self._fragment_url(purchase))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response, "app_operation/snippets/detail/items_modal_body.html"
        )
        self.assertNotContains(response, "<html")
        self.assertContains(response, "Calves")
        self.assertContains(response, "First lot of calves")
        self.assertContains(response, "500.00")
        self.assertTrue(response.context["has_invoice"])
        self.assertEqual(list(response.context["items"]), [item])
        self.assertIsNone(response.context["expense_lines"])

    def test_purchase_items_reflect_item_adjustments(self):
        """Adjusted quantity/price from active item adjustments are shown."""
        from apps.app_adjustment.models import (
            InvoiceItemAdjustment,
            InvoiceItemAdjustmentLine,
            InvoiceItemAdjustmentType,
        )

        purchase = self._make_purchase()
        item = make_invoice_item(
            purchase, self.template, Decimal("5.00"), Decimal("100.00")
        )
        adjustment = InvoiceItemAdjustment.objects.create(
            operation=purchase,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            reason="test",
            date=datetime.date.today(),
            officer=self.officer,
        )
        InvoiceItemAdjustmentLine.objects.create(
            adjustment=adjustment,
            invoice_item=item,
            new_quantity=Decimal("3.00"),
        )

        response = self.client.get(self._fragment_url(purchase))

        self.assertEqual(response.status_code, 200)
        shown = list(response.context["items"])
        self.assertEqual(shown[0].adjusted_quantity, Decimal("3.00"))
        self.assertEqual(shown[0].adjusted_total_price, Decimal("300.00"))
        self.assertContains(response, "300.00")

    def test_reversed_purchase_still_shows_items(self):
        """Reversed operations keep their items readable via the fragment."""
        purchase = self._make_purchase()
        make_invoice_item(
            purchase, self.template, Decimal("5.00"), Decimal("100.00")
        )
        purchase.reverse(officer=self.officer)

        response = self.client.get(self._fragment_url(purchase))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Calves")

    def test_purchase_without_items_shows_empty_state(self):
        """An invoice operation with no items renders the empty state."""
        purchase = self._make_purchase()

        response = self.client.get(self._fragment_url(purchase))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No items.")
        self.assertEqual(list(response.context["items"]), [])

    def test_expense_lines_fragment(self):
        """An expense fragment lists its expense lines with categories."""
        expense = self._make_expense()
        category = FinancialCategory.objects.create(
            name="Vet Category", aspect="Medications"
        )
        line = ExpenseLine.objects.create(
            operation=expense,
            description="vet visit",
            category=category,
            amount=Decimal("20.00"),
        )

        response = self.client.get(self._fragment_url(expense))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "vet visit")
        self.assertContains(response, "Vet Category")
        self.assertFalse(response.context["has_invoice"])
        self.assertEqual(list(response.context["expense_lines"]), [line])
        self.assertIsNone(response.context["items"])

    def test_expense_without_lines_shows_empty_state(self):
        """An expense with no lines renders the expense empty state."""
        expense = self._make_expense()

        response = self.client.get(self._fragment_url(expense))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No expense lines.")

    def test_ineligible_type_shows_empty_state(self):
        """Types without lines render the generic empty state, not an error."""
        cash = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.vendor,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )

        response = self.client.get(self._fragment_url(cash))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No items.")
        self.assertIsNone(response.context["items"])
        self.assertIsNone(response.context["expense_lines"])

    def test_unknown_operation_is_404(self):
        """A missing operation pk is a 404."""
        response = self.client.get(
            reverse("operation_items_fragment", kwargs={"pk": 99999})
        )

        self.assertEqual(response.status_code, 404)


class OperationItemsListAffordancesTest(TestCase):
    """List-page tests: Show Items buttons, lazy loading, description toggle."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_items_list", is_staff=True)
        self.client.login(username="officer_items_list", password="testpass")

        self.project = make_project_entity("List Items Farm")
        self.vendor = Entity.create(
            EntityType.PERSON, "List Vendor", is_vendor=True, is_client=True
        )
        Stakeholder.objects.create(
            parent=self.project,
            target=self.vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        self.world = Entity.create(EntityType.WORLD)

    def _make_cash_injection(self, description=""):
        # Cash injections must target a Person; self.vendor is that person,
        # and both the purchase (destination) and the cash injection land
        # in the vendor's entity operation list.
        return CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.vendor,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
            description=description,
        )

    def _entity_list_url(self):
        return reverse("operation_list_view", kwargs={"person_pk": self.vendor.pk})

    def test_has_line_items_flag_by_type(self):
        """has_line_items is type-based: invoice ops + expense only."""
        purchase = make_operation(self.project, self.vendor, self.officer)
        expense = make_operation(
            self.project,
            self.world,
            self.officer,
            ExpenseOperation,
            OperationType.EXPENSE,
            amount=Decimal("20.00"),
        )
        cash = self._make_cash_injection()

        self.assertTrue(purchase.has_line_items)
        self.assertTrue(expense.has_line_items)
        self.assertFalse(cash.has_line_items)

    def test_entity_list_shows_items_button_only_for_line_types(self):
        """Purchase rows carry the lazy fragment URL; cash rows do not."""
        purchase = make_operation(self.project, self.vendor, self.officer)
        cash = self._make_cash_injection()

        response = self.client.get(self._entity_list_url())

        self.assertEqual(response.status_code, 200)
        purchase_url = reverse(
            "operation_items_fragment", kwargs={"pk": purchase.pk}
        )
        cash_url = reverse("operation_items_fragment", kwargs={"pk": cash.pk})
        self.assertContains(response, f'data-operation-items-url="{purchase_url}"')
        self.assertNotContains(response, f'data-operation-items-url="{cash_url}"')
        self.assertContains(response, "Show Items")

    def test_all_operations_list_shows_items_button(self):
        """The global list carries the same button and modal."""
        purchase = make_operation(self.project, self.vendor, self.officer)

        response = self.client.get(reverse("all_operations_list_view"))

        self.assertEqual(response.status_code, 200)
        purchase_url = reverse(
            "operation_items_fragment", kwargs={"pk": purchase.pk}
        )
        self.assertContains(response, f'data-operation-items-url="{purchase_url}"')
        self.assertContains(response, 'id="operationItemsModal"')

    def test_entity_list_loads_no_item_rows_before_click(self):
        """Rendering the list must not query invoice-item/expense-line tables."""
        purchase = make_operation(self.project, self.vendor, self.officer)
        template = make_product_template("Lazy Calves")
        make_invoice_item(
            purchase, template, Decimal("5.00"), Decimal("100.00")
        )
        self._make_cash_injection()

        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(self._entity_list_url())

        self.assertEqual(response.status_code, 200)
        sql = "\n".join(query["sql"].lower() for query in captured.captured_queries)
        self.assertNotIn("invoiceitem", sql)
        self.assertNotIn("expenseline", sql)
        self.assertNotIn("invoiceitemadjustment", sql)

    def test_long_description_renders_expand_toggle(self):
        """A >60-char description renders both short and full spans + toggle."""
        long_text = "x" * 100
        self._make_cash_injection(description=long_text)

        response = self.client.get(self._entity_list_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "operation-description-toggle")
        self.assertContains(response, "operation-description-full")
        self.assertContains(response, long_text)

    def test_short_description_renders_plain_text(self):
        """A short description has nothing to expand — plain text only."""
        self._make_cash_injection(description="tiny note")

        response = self.client.get(self._entity_list_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "tiny note")
        self.assertNotContains(response, "operation-description-toggle")
