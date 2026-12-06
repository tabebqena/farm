"""View tests for the expense create flow with line items.

``ExpenseCreateView`` renders the lines formset, creates the expense from one
or more lines (the operation amount is the sum), and rejects submissions with
no line at all.
"""

from datetime import date
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)
from apps.app_inventory.tests.general import make_user
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import ExpenseOperation
from apps.app_operation.tests.views.test_views_get_operation_create_view import (
    _inject_funds,
)


def _make_category(project, name="Fuel"):
    cat, _ = FinancialCategory.objects.get_or_create(name=name, aspect="Supplies")
    FinancialCategoriesEntitiesRelations.objects.get_or_create(
        entity=project, category=cat, defaults={"max_limit": Decimal("0.00")}
    )
    return cat


class ExpenseCreateViewTests(TestCase):
    """The expense create page records one expense from N line items."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="expense_officer", is_staff=True)
        self.client.login(username="expense_officer", password="testpass")
        Entity.create(EntityType.WORLD)
        self.project = Entity.create(
            EntityType.PROJECT, name="Project", is_internal=True
        )
        _inject_funds(self.project, Decimal("1000.00"), self.officer)
        self.category = _make_category(self.project)
        self.url = reverse("expense_create_view", kwargs={"pk": self.project.pk})

    def _post(self, rows, **extra):
        data = {
            "date": date.today().isoformat(),
            "description": "Grouped expenses",
            "lines-TOTAL_FORMS": str(len(rows)),
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "0",
            "lines-MAX_NUM_FORMS": "1000",
        }
        for i, row in enumerate(rows):
            data[f"lines-{i}-description"] = row.get("description", "")
            data[f"lines-{i}-category"] = str(row.get("category", ""))
            data[f"lines-{i}-amount"] = str(row.get("amount", ""))
        data.update(extra)
        return self.client.post(self.url, data)

    def test_get_renders_the_lines_formset(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Expense Lines", content)
        self.assertIn("lines-0-description", content)
        self.assertIn(self.category.name, content)

    def test_get_marks_line_category_as_searchable(self):
        """Each line category select is upgraded to the type-to-filter picker."""
        content = self.client.get(self.url).content.decode()

        self.assertIn('data-searchable="true"', content)
        self.assertIn("js/searchable-select.js", content)

    def test_get_sorts_line_categories_alphabetically(self):
        """The category dropdown lists the project's active categories A→Z."""
        _make_category(self.project, name="Zebra supplies")
        _make_category(self.project, name="Alpha supplies")

        response = self.client.get(self.url)

        queryset = response.context["formset"].forms[0].fields["category"].queryset
        names = list(queryset.values_list("name", flat=True))
        self.assertEqual(names, ["Alpha supplies", "Fuel", "Zebra supplies"])

    def test_get_is_marked_no_store(self):
        """The create page is never cached, so returning to it (e.g. the browser
        back button) renders a blank form instead of the previous submission."""
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])

    def test_get_renders_no_existing_lines_as_initial_rows(self):
        """The unbound formset must start empty.

        Regression: a plain ``modelformset_factory`` defaults its queryset to
        ``Model.objects.all()``, and an unbound model formset counts that
        queryset as initial forms — so every previously recorded expense line
        used to be rendered (with its pk) as a starting row on the create page.
        """
        line = ExpenseOperation.create(
            operation_type=OperationType.EXPENSE,
            source=self.project,
            destination=Entity.objects.get(entity_type=EntityType.WORLD),
            amount=Decimal("42.00"),
            date=date.today(),
            description="Earlier expense",
            officer=self.officer,
            raw_post={
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "lines-0-description": "Earlier line",
                "lines-0-category": str(self.category.pk),
                "lines-0-amount": "42.00",
            },
            project=self.project,
        )
        existing = line.expense_lines.get()

        content = self.client.get(self.url).content.decode()

        self.assertIn('name="lines-INITIAL_FORMS" value="0"', content)
        self.assertIn('name="lines-TOTAL_FORMS" value="1"', content)
        self.assertNotIn(f'name="lines-0-id" id="id_lines-0-id" value="{existing.pk}"', content)
        self.assertNotIn("Earlier line", content)

    def test_get_renders_source_fund_balance(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["source_entity"], self.project)
        self.assertEqual(response.context["source_balance"], self.project.balance)

    def test_post_creates_expense_with_lines(self):
        response = self._post(
            [
                {"description": "Fuel", "category": self.category.pk, "amount": "100.00"},
                {"description": "Food", "category": self.category.pk, "amount": "50.00"},
            ]
        )

        op = ExpenseOperation.objects.get(
            operation_type=OperationType.EXPENSE, description="Grouped expenses"
        )
        self.assertEqual(op.amount, Decimal("150.00"))
        self.assertEqual(op.expense_lines.count(), 2)
        self.assertEqual(op.source, self.project)
        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": op.pk}),
            fetch_redirect_response=False,
        )

    def test_post_with_no_lines_shows_error(self):
        response = self._post([{"description": "", "category": "", "amount": ""}])

        self.assertEqual(response.status_code, 200)
        self.assertIn("At least one expense line is required", response.content.decode())
        self.assertFalse(
            ExpenseOperation.objects.filter(
                operation_type=OperationType.EXPENSE
            ).exists()
        )

    def test_post_with_invalid_line_shows_error(self):
        response = self._post(
            [{"description": "Fuel", "category": "", "amount": "100.00"}]
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "Please check the expense lines", response.content.decode()
        )
        self.assertFalse(
            ExpenseOperation.objects.filter(
                operation_type=OperationType.EXPENSE
            ).exists()
        )
