"""View tests for adding / editing / removing expense lines after creation."""

from datetime import date
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_adjustment.models import ExpenseLineAdjustment
from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)
from apps.app_inventory.tests.general import make_user
from apps.app_operation.models.expense_line import ExpenseLine
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CapitalValuationOperation,
    ExpenseOperation,
)
from apps.app_operation.tests.views.test_views_get_operation_create_view import (
    _inject_funds,
)


def _make_category(project, name="Fuel"):
    cat, _ = FinancialCategory.objects.get_or_create(name=name, aspect="Supplies")
    FinancialCategoriesEntitiesRelations.objects.get_or_create(
        entity=project, category=cat, defaults={"max_limit": Decimal("0.00")}
    )
    return cat


class ExpenseLineAdjustmentViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="exp_line_view_officer", is_staff=True)
        self.client.login(username="exp_line_view_officer", password="testpass")
        self.system = Entity.create(EntityType.SYSTEM)
        self.world = Entity.create(EntityType.WORLD)
        self.project = Entity.create(
            EntityType.PROJECT, name="View Project", is_internal=True
        )
        _inject_funds(self.project, Decimal("1000.00"), self.officer)
        self.category = _make_category(self.project, "Fuel")
        self.category2 = _make_category(self.project, "Feed")
        self.op = ExpenseOperation.create(
            operation_type=OperationType.EXPENSE,
            source=self.project,
            destination=self.world,
            amount=Decimal("100.00"),
            date=date.today(),
            description="Expense to edit",
            officer=self.officer,
            raw_post={
                "lines-TOTAL_FORMS": "1",
                "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0",
                "lines-MAX_NUM_FORMS": "1000",
                "lines-0-description": "Fuel",
                "lines-0-category": str(self.category.pk),
                "lines-0-amount": "100.00",
            },
            project=self.project,
        )
        self.line = self.op.expense_lines.get()
        self.detail_url = reverse("operation_detail_view", kwargs={"pk": self.op.pk})

    def test_add_line_view_get_and_post(self):
        url = reverse("expense_line_add", kwargs={"pk": self.op.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Add Expense Line")
        self.assertContains(response, self.category2.name)

        response = self.client.post(
            url,
            {
                "description": "Feed",
                "category": str(self.category2.pk),
                "amount": "50.00",
                "date": date.today().isoformat(),
                "reason": "Missed bill",
            },
        )
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        added = ExpenseLine.objects.get(operation=self.op, description="Feed")
        self.assertEqual(added.effective_amount, Decimal("50.00"))
        self.assertTrue(
            ExpenseLineAdjustment.objects.filter(
                operation=self.op, expense_line=added
            ).exists()
        )
        self.assertEqual(self.op.effective_amount, Decimal("150.00"))

    def test_add_line_view_rejects_invalid_input(self):
        url = reverse("expense_line_add", kwargs={"pk": self.op.pk})
        response = self.client.post(
            url,
            {
                "description": "Feed",
                "category": "",
                "amount": "50.00",
                "date": date.today().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required")
        self.assertFalse(
            ExpenseLine.objects.filter(operation=self.op, description="Feed").exists()
        )

    def test_edit_view_get_and_post(self):
        url = reverse(
            "expense_line_edit",
            kwargs={"pk": self.op.pk, "line_pk": self.line.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Edit Expense Line Amount")
        self.assertContains(response, self.line.description)

        response = self.client.post(
            url,
            {
                "amount": "120.00",
                "date": date.today().isoformat(),
                "reason": "Price fix",
            },
        )
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.line.refresh_from_db()
        self.assertEqual(self.line.effective_amount, Decimal("120.00"))
        self.assertEqual(self.op.effective_amount, Decimal("120.00"))

    def test_edit_view_rejects_same_amount(self):
        url = reverse(
            "expense_line_edit",
            kwargs={"pk": self.op.pk, "line_pk": self.line.pk},
        )
        response = self.client.post(
            url,
            {
                "amount": "100.00",
                "date": date.today().isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "must differ")

    def test_remove_view_get_and_post(self):
        url = reverse(
            "expense_line_remove",
            kwargs={"pk": self.op.pk, "line_pk": self.line.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Remove Expense Line")

        response = self.client.post(
            url,
            {"date": date.today().isoformat(), "reason": "Duplicate"},
        )
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        self.line.refresh_from_db()
        self.assertEqual(self.line.effective_amount, Decimal("0.00"))
        self.assertEqual(self.op.effective_amount, Decimal("0.00"))

        # A removed line cannot be edited or removed again: redirect to detail.
        response = self.client.get(url)
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)
        edit_url = reverse(
            "expense_line_edit",
            kwargs={"pk": self.op.pk, "line_pk": self.line.pk},
        )
        response = self.client.get(edit_url)
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)

    def test_views_guard_non_expense_and_reversed_operations(self):
        other_op = CapitalValuationOperation(
            source=self.system,
            destination=self.project,
            amount=Decimal("5.00"),
            operation_type=OperationType.CAPITAL_GAIN,
            date=date.today(),
            description="Other op",
            officer=self.officer,
        )
        other_op.save()
        url = reverse("expense_line_add", kwargs={"pk": other_op.pk})
        response = self.client.get(url)
        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": other_op.pk}),
            fetch_redirect_response=False,
        )

        self.op.reverse(self.officer, date.today(), "cancel")
        url = reverse("expense_line_add", kwargs={"pk": self.op.pk})
        response = self.client.get(url)
        self.assertRedirects(response, self.detail_url, fetch_redirect_response=False)

    def test_detail_page_shows_effective_amounts_and_actions(self):
        ExpenseLineAdjustment.edit_amount(
            self.op,
            self.line,
            Decimal("120.00"),
            officer=self.officer,
            date=date.today(),
        )
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("120.00", content)
        self.assertIn(reverse("expense_line_add", kwargs={"pk": self.op.pk}), content)
        self.assertIn(
            reverse(
                "expense_line_edit",
                kwargs={"pk": self.op.pk, "line_pk": self.line.pk},
            ),
            content,
        )
        self.assertIn(
            reverse(
                "expense_line_remove",
                kwargs={"pk": self.op.pk, "line_pk": self.line.pk},
            ),
            content,
        )

    def test_reverse_earlier_expense_adjustment_blocked(self):
        edit_url = reverse(
            "expense_line_edit",
            kwargs={"pk": self.op.pk, "line_pk": self.line.pk},
        )
        self.client.post(
            edit_url,
            {
                "amount": "120.00",
                "date": date.today().isoformat(),
                "reason": "First correction",
            },
        )
        self.client.post(
            edit_url,
            {
                "amount": "90.00",
                "date": date.today().isoformat(),
                "reason": "Second correction",
            },
        )
        rows = list(
            ExpenseLineAdjustment.objects.filter(
                operation=self.op,
                expense_line=self.line,
                reversal_of__isnull=True,
            ).order_by("pk")
        )
        self.assertEqual(len(rows), 2)

        self.assertTrue(rows[0].is_reversed)
        self.assertFalse(rows[0].is_active)
        response = self.client.post(
            reverse(
                "reverse_expense_line_adjustment",
                kwargs={"expense_line_adjustment_id": rows[0].pk},
            ),
            {"reversal_reason": "Undo older"},
        )
        self.assertEqual(response.status_code, 302)
        rows[0].refresh_from_db()
        self.assertTrue(rows[0].is_reversed)
        self.line.refresh_from_db()
        self.op.refresh_from_db()
        self.assertEqual(self.line.effective_amount, Decimal("90.00"))
        self.assertEqual(self.op.effective_amount, Decimal("90.00"))

    def test_items_fragment_uses_effective_amounts(self):
        ExpenseLineAdjustment.remove_line(
            self.op,
            self.line,
            officer=self.officer,
            date=date.today(),
        )
        response = self.client.get(
            reverse("operation_items_fragment", kwargs={"pk": self.op.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "REMOVED")
