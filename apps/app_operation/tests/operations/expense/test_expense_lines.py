from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import FinancialCategory
from apps.app_operation.models.expense_line import ExpenseLine
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CapitalValuationOperation, ExpenseOperation

User = get_user_model()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_officer(username="officer_lines"):
    return User.objects.create_user(
        username=username, password="testpass", is_staff=True
    )


def _make_project_entity(name):
    project = Entity.create(EntityType.PROJECT, name=name)
    project.save()
    return project


def _make_world_entity():
    return Entity.create(EntityType.WORLD)


def _inject_project(system_entity, dest_entity, amount, officer_user):
    """Seed a Project entity's fund via CapitalGain."""
    CapitalValuationOperation(
        source=system_entity,
        destination=dest_entity,
        amount=amount,
        operation_type=OperationType.CAPITAL_GAIN,
        date=date.today(),
        description="Seed project balance",
        officer=officer_user,
    ).save()


def _make_expense_category(parent_entity, name="Veterinary Consultation"):
    from apps.app_entity.models.category import FinancialCategoriesEntitiesRelations

    cat, _ = FinancialCategory.objects.get_or_create(name=name, aspect="Medications")
    FinancialCategoriesEntitiesRelations.objects.get_or_create(
        entity=parent_entity, category=cat, defaults={"max_limit": Decimal("0.00")}
    )
    return cat


def _lines_post(rows):
    """Build the raw POST payload for an ``ExpenseLineFormSet`` (prefix ``lines``)."""
    data = {
        "lines-TOTAL_FORMS": str(len(rows)),
        "lines-INITIAL_FORMS": "0",
        "lines-MIN_NUM_FORMS": "0",
        "lines-MAX_NUM_FORMS": "1000",
    }
    for i, row in enumerate(rows):
        data[f"lines-{i}-description"] = row.get("description", "")
        data[f"lines-{i}-category"] = str(row.get("category", ""))
        data[f"lines-{i}-amount"] = str(row.get("amount", ""))
    return data


# ---------------------------------------------------------------------------
# ExpenseLinesTest
# ---------------------------------------------------------------------------


class ExpenseLinesTest(TestCase):
    """Expense creation with line items (the lines formset flow)."""

    def setUp(self):
        self.system_entity = Entity.create(EntityType.SYSTEM)
        self.world_entity = _make_world_entity()
        self.officer_user = _make_officer()

        self.project_entity = _make_project_entity("Test Farm Project")
        _inject_project(
            self.system_entity,
            self.project_entity,
            Decimal("5000.00"),
            self.officer_user,
        )
        self.category = _make_expense_category(self.project_entity, name="Fuel")
        self.category2 = _make_expense_category(self.project_entity, name="Feed")

    def _create_with_lines(self, rows, amount):
        return ExpenseOperation.create(
            operation_type=OperationType.EXPENSE,
            source=self.project_entity,
            destination=self.world_entity,
            amount=Decimal(amount),
            date=date.today(),
            description="Test expense with lines",
            officer=self.officer_user,
            raw_post=_lines_post(rows),
            project=self.project_entity,
        )

    # ------------------------------------------------------------------
    # Happy path
    # ------------------------------------------------------------------

    def test_create_with_lines_creates_line_rows(self):
        op = self._create_with_lines(
            [
                {"description": "Fuel", "category": self.category.pk, "amount": "100.00"},
                {"description": "Feed", "category": self.category2.pk, "amount": "50.00"},
            ],
            "150.00",
        )

        lines = list(op.expense_lines.all())
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].description, "Fuel")
        self.assertEqual(lines[0].category, self.category)
        self.assertEqual(lines[0].amount, Decimal("100.00"))
        self.assertEqual(lines[1].description, "Feed")
        self.assertEqual(lines[1].category, self.category2)
        self.assertEqual(lines[1].amount, Decimal("50.00"))

    def test_create_with_lines_amount_matches_sum(self):
        op = self._create_with_lines(
            [
                {"description": "Fuel", "category": self.category.pk, "amount": "100.00"},
                {"description": "Feed", "category": self.category2.pk, "amount": "50.00"},
            ],
            "150.00",
        )

        self.assertEqual(op.amount, Decimal("150.00"))
        self.assertEqual(op.amount_remaining_to_settle, Decimal("150.00"))

    def test_create_with_lines_issuance_unchanged(self):
        """Lines do not change the ledger behaviour — one issuance tx is created."""
        from apps.app_operation.tests.base import assert_tx_types
        from apps.app_transaction.transaction_type import TransactionType

        op = self._create_with_lines(
            [
                {"description": "Fuel", "category": self.category.pk, "amount": "100.00"},
            ],
            "100.00",
        )

        assert_tx_types(self, op, {TransactionType.EXPENSE_ISSUANCE: 1})

    def test_expense_without_raw_post_has_no_lines(self):
        """Model-level creation without a formset (tests/admin) stays allowed."""
        op = ExpenseOperation(
            source=self.project_entity,
            destination=self.world_entity,
            amount=Decimal("10.00"),
            operation_type=OperationType.EXPENSE,
            date=date.today(),
            description="Plain expense",
            officer=self.officer_user,
        )
        op.save()
        self.assertIsNotNone(op.pk)
        self.assertEqual(op.expense_lines.count(), 0)

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def test_no_lines_rejected(self):
        with self.assertRaises(ValidationError):
            self._create_with_lines(
                [{"description": "", "category": "", "amount": ""}],
                "100.00",
            )

    def test_lines_total_must_match_operation_amount(self):
        with self.assertRaises(ValidationError):
            self._create_with_lines(
                [
                    {"description": "Fuel", "category": self.category.pk, "amount": "100.00"},
                ],
                "999.00",
            )

    def test_line_amount_must_be_positive(self):
        with self.assertRaises(ValidationError):
            self._create_with_lines(
                [
                    {"description": "Fuel", "category": self.category.pk, "amount": "0.00"},
                ],
                "100.00",
            )

    def test_line_model_amount_must_be_positive(self):
        op = ExpenseOperation(
            source=self.project_entity,
            destination=self.world_entity,
            amount=Decimal("10.00"),
            operation_type=OperationType.EXPENSE,
            date=date.today(),
            description="Plain expense",
            officer=self.officer_user,
        )
        op.save()

        line = ExpenseLine(
            operation=op,
            description="Fuel",
            category=self.category,
            amount=Decimal("0.00"),
        )
        with self.assertRaises(ValidationError):
            line.save()

    def test_line_category_required(self):
        with self.assertRaises(ValidationError):
            self._create_with_lines(
                [{"description": "Fuel", "category": "", "amount": "100.00"}],
                "100.00",
            )

    def test_line_description_required(self):
        with self.assertRaises(ValidationError):
            self._create_with_lines(
                [{"description": "", "category": self.category.pk, "amount": "100.00"}],
                "100.00",
            )

    def test_invalid_lines_roll_back_the_operation(self):
        with self.assertRaises(ValidationError):
            self._create_with_lines(
                [
                    {"description": "Fuel", "category": self.category.pk, "amount": "100.00"},
                    {"description": "Bad row", "category": "", "amount": "50.00"},
                ],
                "150.00",
            )

        self.assertEqual(
            ExpenseLine.objects.filter(operation__officer=self.officer_user).count(), 0
        )
        self.assertFalse(
            ExpenseOperation.objects.filter(
                officer=self.officer_user,
                operation_type=OperationType.EXPENSE,
            ).exists()
        )

    def test_submitted_line_id_never_reattaches_existing_line(self):
        """A ``lines-*-id`` in the payload must not re-attach an existing line
        to the new operation — a fresh line is always created and the original
        stays untouched."""
        op1 = self._create_with_lines(
            [{"description": "Fuel", "category": self.category.pk, "amount": "100.00"}],
            "100.00",
        )
        existing_line = op1.expense_lines.get()

        data = _lines_post(
            [
                {
                    "description": "Fuel again",
                    "category": self.category.pk,
                    "amount": "100.00",
                }
            ]
        )
        data["lines-0-id"] = str(existing_line.pk)

        op2 = ExpenseOperation.create(
            operation_type=OperationType.EXPENSE,
            source=self.project_entity,
            destination=self.world_entity,
            amount=Decimal("100.00"),
            date=date.today(),
            description="Second expense",
            officer=self.officer_user,
            raw_post=data,
            project=self.project_entity,
        )

        self.assertNotEqual(op1.pk, op2.pk)
        line2 = op2.expense_lines.get()
        self.assertNotEqual(line2.pk, existing_line.pk)
        self.assertEqual(line2.description, "Fuel again")
        existing_line.refresh_from_db()
        self.assertEqual(existing_line.operation_id, op1.pk)

    def test_nonzero_initial_forms_is_normalized(self):
        """Expense lines are always new rows, so a submitted
        ``lines-INITIAL_FORMS`` above 0 is reset to 0 instead of making Django
        demand primary keys for the rows."""
        data = _lines_post(
            [{"description": "Fuel", "category": self.category.pk, "amount": "100.00"}]
        )
        data["lines-INITIAL_FORMS"] = "3"

        op = ExpenseOperation.create(
            operation_type=OperationType.EXPENSE,
            source=self.project_entity,
            destination=self.world_entity,
            amount=Decimal("100.00"),
            date=date.today(),
            description="Expense after nonzero counters",
            officer=self.officer_user,
            raw_post=data,
            project=self.project_entity,
        )

        self.assertEqual(op.expense_lines.count(), 1)
        self.assertEqual(op.expense_lines.get().description, "Fuel")

    # ------------------------------------------------------------------
    # Immutability
    # ------------------------------------------------------------------

    def test_line_amount_is_immutable_after_save(self):
        op = self._create_with_lines(
            [{"description": "Fuel", "category": self.category.pk, "amount": "100.00"}],
            "100.00",
        )
        line = op.expense_lines.get()

        line.amount = Decimal("50.00")
        with self.assertRaises(ValidationError):
            line.save()

    def test_line_operation_is_immutable_after_save(self):
        op = self._create_with_lines(
            [{"description": "Fuel", "category": self.category.pk, "amount": "100.00"}],
            "100.00",
        )
        other = self._create_with_lines(
            [{"description": "Feed", "category": self.category2.pk, "amount": "10.00"}],
            "10.00",
        )
        line = op.expense_lines.get()

        line.operation = other
        with self.assertRaises(ValidationError):
            line.save()

    def test_line_description_is_editable(self):
        op = self._create_with_lines(
            [{"description": "Fuel", "category": self.category.pk, "amount": "100.00"}],
            "100.00",
        )
        line = op.expense_lines.get()

        line.description = "Diesel"
        line.save()
        line.refresh_from_db()
        self.assertEqual(line.description, "Diesel")

    # ------------------------------------------------------------------
    # Hard delete (grace window)
    # ------------------------------------------------------------------

    def test_hard_delete_removes_lines(self):
        op = self._create_with_lines(
            [
                {"description": "Fuel", "category": self.category.pk, "amount": "100.00"},
                {"description": "Feed", "category": self.category2.pk, "amount": "50.00"},
            ],
            "150.00",
        )
        op_id = op.pk

        self.assertTrue(op.hard_delete(self.officer_user))

        self.assertEqual(ExpenseLine.objects.filter(operation_id=op_id).count(), 0)
        self.assertFalse(ExpenseOperation.objects.filter(pk=op_id).exists())
