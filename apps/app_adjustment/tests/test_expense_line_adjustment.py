"""Tests for :class:`ExpenseLineAdjustment` and the line-change service.

Covers add / amount-edit / remove deltas, the linked accounting Adjustment and
transaction direction, effective amounts, atomic multi-line batches, reversal
and validation guards.
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.forms import AccountingAdjustmentForm
from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    ExpenseLineAdjustment,
    ExpenseLineAdjustmentKind,
)
from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)
from apps.app_operation.models.expense_line import ExpenseLine
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import ExpenseOperation
from apps.app_operation.tests.base import assert_tx_types
from apps.app_transaction.transaction_type import TransactionType
from apps.app_report.reporting import _expenses_by_category

User = get_user_model()


def _make_officer(username="exp_line_officer"):
    return User.objects.create_user(
        username=username, password="testpass", is_staff=True
    )


def _make_world_entity():
    return Entity.create(EntityType.WORLD)


def _make_project_entity(name="Expense Line Farm"):
    project = Entity.create(EntityType.PROJECT, name=name)
    project.save()
    return project


def _make_category(project, name):
    cat, _ = FinancialCategory.objects.get_or_create(name=name, aspect="Medications")
    FinancialCategoriesEntitiesRelations.objects.get_or_create(
        entity=project, category=cat, defaults={"max_limit": Decimal("0.00")}
    )
    return cat


def _lines_post(rows):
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


class ExpenseLineAdjustmentTestBase(TestCase):
    def setUp(self):
        self.officer = _make_officer()
        self.project = _make_project_entity()
        self.world = _make_world_entity()
        self.fuel = _make_category(self.project, "Fuel")
        self.feed = _make_category(self.project, "Feed")
        self.unlinked = _make_category(
            _make_project_entity("Other Project"), "Unlinked"
        )

    def _create_expense(self, rows=None, amount=None):
        rows = rows or [
            {"description": "Fuel", "category": self.fuel.pk, "amount": "100.00"}
        ]
        if amount is None:
            amount = sum(Decimal(str(row["amount"])) for row in rows)
        return ExpenseOperation.create(
            operation_type=OperationType.EXPENSE,
            source=self.project,
            destination=self.world,
            amount=Decimal(str(amount)),
            date=date.today(),
            description="Expense under test",
            officer=self.officer,
            raw_post=_lines_post(rows),
            project=self.project,
        )


class ExpenseLineAdjustmentModelTests(ExpenseLineAdjustmentTestBase):
    def test_adjustment_type_helpers_include_expense_line_corrections(self):
        self.assertTrue(
            AdjustmentType.is_item_correction(
                AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE
            )
        )
        self.assertTrue(
            AdjustmentType.is_item_correction(
                AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE
            )
        )
        self.assertTrue(
            AdjustmentType.is_reduction(
                AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE
            )
        )
        self.assertFalse(
            AdjustmentType.is_reduction(
                AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE
            )
        )
        choices = [
            value
            for value, _label in AccountingAdjustmentForm(
                operation_type=OperationType.EXPENSE
            ).fields["type"].choices
        ]
        self.assertNotIn(AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE, choices)
        self.assertNotIn(AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE, choices)

    def test_clean_rejects_inconsistent_kind_amounts(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        row = ExpenseLineAdjustment(
            operation=op,
            expense_line=line,
            kind=ExpenseLineAdjustmentKind.ADDED,
            previous_amount=Decimal("10.00"),
            new_amount=Decimal("20.00"),
            delta=Decimal("10.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

        row = ExpenseLineAdjustment(
            operation=op,
            expense_line=line,
            kind=ExpenseLineAdjustmentKind.EDITED,
            previous_amount=Decimal("100.00"),
            new_amount=Decimal("100.00"),
            delta=Decimal("0.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

        row = ExpenseLineAdjustment(
            operation=op,
            expense_line=line,
            kind=ExpenseLineAdjustmentKind.REMOVED,
            previous_amount=Decimal("100.00"),
            new_amount=Decimal("5.00"),
            delta=Decimal("-100.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.full_clean()

    def test_finalize_rejects_double_finalize_and_zero_delta(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        row = ExpenseLineAdjustment.add_line(
            op,
            description="Feed",
            category=self.feed,
            amount=Decimal("25.00"),
            officer=self.officer,
            date=date.today(),
        )
        with self.assertRaises(ValidationError):
            row.finalize()

        unsaved = ExpenseLineAdjustment(
            operation=op,
            expense_line=line,
            kind=ExpenseLineAdjustmentKind.EDITED,
            previous_amount=Decimal("100.00"),
            new_amount=Decimal("100.00"),
            delta=Decimal("0.00"),
            date=date.today(),
            officer=self.officer,
        )
        # Bypass model clean by setting delta after construction; finalize
        # still refuses a zero delta.
        with self.assertRaises(ValidationError):
            unsaved.finalize()

    def test_reverse_unfinalized_row_raises(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        row = ExpenseLineAdjustment.objects.create(
            operation=op,
            expense_line=line,
            kind=ExpenseLineAdjustmentKind.EDITED,
            previous_amount=Decimal("100.00"),
            new_amount=Decimal("120.00"),
            delta=Decimal("20.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row.reverse(self.officer, date.today(), "undo")

    def test_adjustment_row_is_immutable(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        row = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("120.00"),
            officer=self.officer,
            date=date.today(),
        )
        row.new_amount = Decimal("130.00")
        with self.assertRaises(ValidationError):
            row.save()


class ExpenseLineAdjustmentOperationsTests(ExpenseLineAdjustmentTestBase):
    def test_add_line_creates_line_and_increase_adjustment(self):
        op = self._create_expense()
        row = ExpenseLineAdjustment.add_line(
            op,
            description="Feed",
            category=self.feed,
            amount=Decimal("50.00"),
            officer=self.officer,
            reason="Missed feed bill",
            date=date.today(),
        )

        added = ExpenseLine.objects.get(description="Feed", operation=op)
        self.assertEqual(added.amount, Decimal("50.00"))
        self.assertEqual(added.origin, "MANUAL")
        self.assertEqual(row.kind, ExpenseLineAdjustmentKind.ADDED)
        self.assertEqual(row.previous_amount, Decimal("0.00"))
        self.assertEqual(row.new_amount, Decimal("50.00"))
        self.assertEqual(row.delta, Decimal("50.00"))
        self.assertEqual(row.batch_number, 1)
        self.assertIsNotNone(row.adjustment)
        self.assertEqual(
            row.adjustment.type, AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE
        )
        self.assertEqual(row.adjustment.amount, Decimal("50.00"))

        self.assertEqual(op.amount, Decimal("100.00"))
        self.assertEqual(op.effective_amount, Decimal("150.00"))
        self.assertEqual(added.effective_amount, Decimal("50.00"))
        self.assertEqual(self.project.payables, Decimal("150.00"))
        assert_tx_types(self, op, {TransactionType.EXPENSE_ISSUANCE: 1})
        assert_tx_types(
            self,
            row.adjustment,
            {TransactionType.EXPENSE_ADJUSTMENT_INCREASE: 1},
        )

    def test_edit_amount_records_signed_delta_without_mutating_base(self):
        op = self._create_expense()
        line = op.expense_lines.get()

        up = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("120.00"),
            officer=self.officer,
            reason="Price correction",
            date=date.today(),
        )
        line.refresh_from_db()
        self.assertEqual(line.amount, Decimal("100.00"))
        self.assertEqual(line.effective_amount, Decimal("120.00"))
        self.assertEqual(up.kind, ExpenseLineAdjustmentKind.EDITED)
        self.assertEqual(up.previous_amount, Decimal("100.00"))
        self.assertEqual(up.new_amount, Decimal("120.00"))
        self.assertEqual(up.delta, Decimal("20.00"))
        self.assertEqual(
            up.adjustment.type, AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE
        )
        self.assertEqual(up.adjustment.amount, Decimal("20.00"))
        self.assertEqual(op.effective_amount, Decimal("120.00"))

        down = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("90.00"),
            officer=self.officer,
            reason="Second correction",
            date=date.today(),
        )
        line.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("90.00"))
        self.assertEqual(down.previous_amount, Decimal("120.00"))
        self.assertEqual(down.new_amount, Decimal("90.00"))
        self.assertEqual(down.delta, Decimal("-30.00"))
        self.assertEqual(
            down.adjustment.type, AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE
        )
        self.assertEqual(down.adjustment.amount, Decimal("30.00"))
        self.assertEqual(op.effective_amount, Decimal("90.00"))
        assert_tx_types(self, op, {TransactionType.EXPENSE_ISSUANCE: 1})
        assert_tx_types(
            self,
            up.adjustment,
            {TransactionType.EXPENSE_ADJUSTMENT_INCREASE: 1},
        )
        assert_tx_types(
            self,
            down.adjustment,
            {TransactionType.EXPENSE_ADJUSTMENT_DECREASE: 1},
        )

    def test_remove_line_keeps_row_and_zeroes_effective_amount(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        row = ExpenseLineAdjustment.remove_line(
            op,
            line,
            officer=self.officer,
            reason="Duplicate",
            date=date.today(),
        )

        self.assertTrue(ExpenseLine.objects.filter(pk=line.pk).exists())
        line.refresh_from_db()
        self.assertEqual(line.amount, Decimal("100.00"))
        self.assertEqual(line.effective_amount, Decimal("0.00"))
        self.assertEqual(row.kind, ExpenseLineAdjustmentKind.REMOVED)
        self.assertEqual(row.previous_amount, Decimal("100.00"))
        self.assertEqual(row.new_amount, Decimal("0.00"))
        self.assertEqual(row.delta, Decimal("-100.00"))
        self.assertEqual(
            row.adjustment.type, AdjustmentType.EXPENSE_ITEM_CORRECTION_DECREASE
        )
        self.assertEqual(op.effective_amount, Decimal("0.00"))

    def test_reverse_edit_restores_previous_effective_amount(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        row = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("120.00"),
            officer=self.officer,
            date=date.today(),
        )
        row.adjustment.reverse(
            officer=self.officer, date=date.today(), reason="Undo"
        )
        row.refresh_from_db()
        line.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertTrue(row.adjustment.is_reversed)
        self.assertEqual(line.effective_amount, Decimal("100.00"))
        self.assertEqual(op.effective_amount, Decimal("100.00"))

    def test_reverse_add_zeroes_added_line_and_restores_operation(self):
        op = self._create_expense()
        row = ExpenseLineAdjustment.add_line(
            op,
            description="Feed",
            category=self.feed,
            amount=Decimal("50.00"),
            officer=self.officer,
            date=date.today(),
        )
        added = ExpenseLine.objects.get(description="Feed", operation=op)
        row.reverse(self.officer, date.today(), "Undo add")
        row.refresh_from_db()
        added.refresh_from_db()
        self.assertTrue(row.is_reversed)
        self.assertTrue(row.adjustment.is_reversed)
        self.assertEqual(added.effective_amount, Decimal("0.00"))
        self.assertEqual(op.effective_amount, Decimal("100.00"))

    def test_apply_changes_batch_is_atomic_and_shares_batch_number(self):
        op = self._create_expense(
            rows=[
                {"description": "Fuel", "category": self.fuel.pk, "amount": "100.00"},
                {"description": "Feed", "category": self.feed.pk, "amount": "50.00"},
            ],
            amount="150.00",
        )
        fuel_line, feed_line = list(op.expense_lines.order_by("pk"))

        rows = ExpenseLineAdjustment.apply_changes(
            op,
            [
                {
                    "action": "edit",
                    "expense_line": fuel_line,
                    "amount": Decimal("120.00"),
                },
                {"action": "remove", "expense_line": feed_line},
                {
                    "action": "add",
                    "description": "Medicine",
                    "category": self.fuel,
                    "amount": Decimal("30.00"),
                },
            ],
            officer=self.officer,
            reason="Correction batch",
            date=date.today(),
        )

        self.assertEqual(len(rows), 3)
        self.assertEqual({row.batch_number for row in rows}, {1})
        self.assertTrue(all(row.adjustment_id is not None for row in rows))
        fuel_line.refresh_from_db()
        feed_line.refresh_from_db()
        added = ExpenseLine.objects.get(description="Medicine", operation=op)
        self.assertEqual(fuel_line.effective_amount, Decimal("120.00"))
        self.assertEqual(feed_line.effective_amount, Decimal("0.00"))
        self.assertEqual(added.effective_amount, Decimal("30.00"))
        self.assertEqual(op.effective_amount, Decimal("150.00"))
        self.assertEqual(
            sum(line.effective_amount for line in op.expense_lines.all()),
            op.effective_amount,
        )

    def test_apply_changes_rolls_back_all_changes_on_failure(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        before_lines = op.expense_lines.count()
        before_adjustments = Adjustment.objects.count()

        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.apply_changes(
                op,
                [
                    {
                        "action": "add",
                        "description": "Feed",
                        "category": self.feed,
                        "amount": Decimal("30.00"),
                    },
                    {
                        "action": "edit",
                        "expense_line": line,
                        "amount": Decimal("0.00"),
                    },
                ],
                officer=self.officer,
                date=date.today(),
            )

        self.assertEqual(op.expense_lines.count(), before_lines)
        self.assertEqual(Adjustment.objects.count(), before_adjustments)
        self.assertEqual(
            ExpenseLineAdjustment.objects.filter(operation=op).count(), 0
        )
        self.assertEqual(op.effective_amount, Decimal("100.00"))

    def test_guard_rejects_non_expense_and_reversed_operations(self):
        non_expense = ExpenseOperation(
            operation_type=OperationType.PURCHASE,
            source=self.project,
            destination=self.world,
            amount=Decimal("10.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment._validate_operation(non_expense)

        op = self._create_expense()
        op.reverse(self.officer, date.today(), "cancel")
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.add_line(
                op,
                description="Later",
                category=self.fuel,
                amount=Decimal("10.00"),
                officer=self.officer,
                date=date.today(),
            )

    def test_validation_guards_for_line_changes(self):
        op = self._create_expense()
        other_op = self._create_expense()
        line = op.expense_lines.get()
        other_line = other_op.expense_lines.get()

        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.edit_amount(
                op, other_line, Decimal("10.00"), officer=self.officer
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.edit_amount(
                op, line, Decimal("100.00"), officer=self.officer
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.edit_amount(
                op, line, Decimal("0.00"), officer=self.officer
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.add_line(
                op,
                description="",
                category=self.fuel,
                amount=Decimal("10.00"),
                officer=self.officer,
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.add_line(
                op,
                description="Unlinked category",
                category=self.unlinked,
                amount=Decimal("10.00"),
                officer=self.officer,
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.add_line(
                op,
                description="No amount",
                category=self.fuel,
                amount=Decimal("0.00"),
                officer=self.officer,
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.apply_changes(
                op, [], officer=self.officer
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.apply_changes(
                op, [{"action": "bogus"}], officer=self.officer
            )

        ExpenseLineAdjustment.remove_line(
            op, line, officer=self.officer, date=date.today()
        )
        line.refresh_from_db()
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.remove_line(
                op, line, officer=self.officer, date=date.today()
            )
        with self.assertRaises(ValidationError):
            ExpenseLineAdjustment.edit_amount(
                op, line, Decimal("120.00"), officer=self.officer
            )

    def test_reverse_earlier_edit_blocked_until_later_edit_reversed(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        first = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("120.00"),
            officer=self.officer,
            date=date.today(),
        )
        second = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("90.00"),
            officer=self.officer,
            date=date.today(),
        )
        self.assertEqual(op.effective_amount, Decimal("90.00"))

        with self.assertRaisesMessage(
            ValidationError, "not the latest adjustment for this expense line"
        ):
            first.reverse(self.officer, date.today(), "Undo first")

        first.refresh_from_db()
        first.adjustment.refresh_from_db()
        self.assertFalse(first.is_reversed)
        self.assertFalse(first.adjustment.is_reversed)
        self.assertEqual(Adjustment.objects.filter(operation=op).count(), 2)
        line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("90.00"))
        self.assertEqual(op.effective_amount, Decimal("90.00"))

        second.reverse(self.officer, date.today(), "Undo latest")
        line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("120.00"))
        self.assertEqual(op.effective_amount, Decimal("120.00"))

        first.reverse(self.officer, date.today(), "Undo first")
        line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("100.00"))
        self.assertEqual(op.effective_amount, Decimal("100.00"))

    def test_reverse_earlier_edit_blocked_when_line_removed(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        edit = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("120.00"),
            officer=self.officer,
            date=date.today(),
        )
        remove = ExpenseLineAdjustment.remove_line(
            op,
            line,
            officer=self.officer,
            date=date.today(),
        )

        with self.assertRaisesMessage(
            ValidationError, "not the latest adjustment for this expense line"
        ):
            edit.reverse(self.officer, date.today(), "Undo edit")

        edit.refresh_from_db()
        edit.adjustment.refresh_from_db()
        self.assertFalse(edit.is_reversed)
        self.assertFalse(edit.adjustment.is_reversed)
        line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("0.00"))
        self.assertEqual(op.effective_amount, Decimal("0.00"))

        remove.reverse(self.officer, date.today(), "Restore line")
        line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("120.00"))
        self.assertEqual(op.effective_amount, Decimal("120.00"))

        edit.reverse(self.officer, date.today(), "Undo edit")
        line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("100.00"))
        self.assertEqual(op.effective_amount, Decimal("100.00"))

    def test_direct_reversal_of_earlier_expense_adjustment_is_blocked(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        first = ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("120.00"),
            officer=self.officer,
            date=date.today(),
        )
        ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("90.00"),
            officer=self.officer,
            date=date.today(),
        )

        with self.assertRaisesMessage(
            ValidationError, "not the latest adjustment for this expense line"
        ):
            first.adjustment.reverse(
                officer=self.officer, date=date.today(), reason="direct"
            )

        first.refresh_from_db()
        first.adjustment.refresh_from_db()
        self.assertFalse(first.is_reversed)
        self.assertFalse(first.adjustment.is_reversed)
        line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("90.00"))
        self.assertEqual(op.effective_amount, Decimal("90.00"))

    def test_later_adjustment_on_other_expense_line_does_not_block(self):
        op = self._create_expense(
            rows=[
                {"description": "Fuel", "category": self.fuel.pk, "amount": "100.00"},
                {"description": "Feed", "category": self.feed.pk, "amount": "100.00"},
            ],
            amount="200.00",
        )
        fuel_line, feed_line = list(op.expense_lines.order_by("pk"))
        ExpenseLineAdjustment.edit_amount(
            op,
            fuel_line,
            Decimal("120.00"),
            officer=self.officer,
            date=date.today(),
        )
        ExpenseLineAdjustment.edit_amount(
            op,
            fuel_line,
            Decimal("90.00"),
            officer=self.officer,
            date=date.today(),
        )
        feed_edit = ExpenseLineAdjustment.edit_amount(
            op,
            feed_line,
            Decimal("80.00"),
            officer=self.officer,
            date=date.today(),
        )
        self.assertEqual(op.effective_amount, Decimal("170.00"))

        feed_edit.reverse(self.officer, date.today(), "Undo feed edit")
        feed_line.refresh_from_db()
        fuel_line.refresh_from_db()
        op.refresh_from_db()
        self.assertEqual(feed_line.effective_amount, Decimal("100.00"))
        self.assertEqual(fuel_line.effective_amount, Decimal("90.00"))
        self.assertEqual(op.effective_amount, Decimal("190.00"))

    def test_expense_category_report_uses_effective_amounts(self):
        op = self._create_expense()
        line = op.expense_lines.get()
        ExpenseLineAdjustment.edit_amount(
            op,
            line,
            Decimal("130.00"),
            officer=self.officer,
            date=date.today(),
        )
        rows = _expenses_by_category(self.project, None, None)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["label"], "Fuel")
        self.assertEqual(rows[0]["value"], Decimal("130.00"))

        ExpenseLineAdjustment.add_line(
            op,
            description="Feed",
            category=self.feed,
            amount=Decimal("20.00"),
            officer=self.officer,
            date=date.today(),
        )
        rows = _expenses_by_category(self.project, None, None)
        by_label = {row["label"]: row["value"] for row in rows}
        self.assertEqual(by_label, {"Fuel": Decimal("130.00"), "Feed": Decimal("20.00")})

        ExpenseLineAdjustment.remove_line(
            op,
            line,
            officer=self.officer,
            date=date.today(),
        )
        rows = _expenses_by_category(self.project, None, None)
        self.assertEqual(rows, [{"label": "Feed", "value": Decimal("20.00")}])
