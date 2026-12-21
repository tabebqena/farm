"""Tests for the shared operation-line contract and uniform line-change service."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_adjustment.models import (
    Adjustment,
    AdjustmentType,
    InvoiceItemAdjustment,
    InvoiceItemAdjustmentType,
)
from apps.app_adjustment.services import apply_line_changes
from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)
from apps.app_inventory.models import InvoiceItem
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import ExpenseOperation

from .item_adjustment_helpers import (
    link_vendor,
    make_commodity_template,
    make_invoice_with_item,
    make_officer,
    make_project,
    make_purchase_op,
    make_vendor,
)


def _make_category(project, name="Fuel"):
    cat, _ = FinancialCategory.objects.get_or_create(name=name, aspect="Supplies")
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
        data[f"lines-{i}-description"] = row["description"]
        data[f"lines-{i}-category"] = str(row["category"].pk)
        data[f"lines-{i}-amount"] = str(row["amount"])
    return data


class LineContractTestBase(TestCase):
    def setUp(self):
        self.officer = make_officer("contract_officer")
        self.project = make_project("Contract Farm")
        self.vendor = make_vendor("Contract Vendor")
        link_vendor(self.project, self.vendor)
        self.world = Entity.create(EntityType.WORLD)
        self.fuel = _make_category(self.project, "Fuel")
        self.feed = _make_category(self.project, "Feed")

        self.purchase = make_purchase_op(
            self.project, self.vendor, self.officer, Decimal("1000.00")
        )
        self.template = make_commodity_template()
        self.item = make_invoice_with_item(
            self.purchase, self.template, Decimal("10"), Decimal("100.00")
        )

        rows = [
            {"description": "Fuel", "category": self.fuel, "amount": "100.00"},
        ]
        self.expense = ExpenseOperation.create(
            operation_type=OperationType.EXPENSE,
            source=self.project,
            destination=self.world,
            amount=Decimal("100.00"),
            date=date.today(),
            description="Contract expense",
            officer=self.officer,
            raw_post=_lines_post(rows),
            project=self.project,
        )
        self.expense_line = self.expense.expense_lines.get()


class LineContractTests(LineContractTestBase):
    def test_invoice_item_contract_values_and_aliases(self):
        self.assertTrue(self.item.is_product_line)
        self.assertFalse(self.item.is_category_line)
        self.assertEqual(self.item.total_price, Decimal("1000.00"))
        self.assertEqual(self.item.effective_quantity, Decimal("10"))
        self.assertEqual(self.item.effective_unit_price, Decimal("100.00"))
        self.assertEqual(self.item.effective_amount, Decimal("1000.00"))
        self.assertFalse(self.item.has_adjustments)
        self.assertEqual(self.item.adjustment_rows().count(), 0)

        InvoiceItemAdjustment.apply_changes(
            self.purchase,
            [
                {
                    "item": self.item,
                    "new_quantity": None,
                    "new_unit_price": Decimal("90.00"),
                }
            ],
            reason="price fix",
            date=date.today(),
            officer=self.officer,
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.effective_quantity, Decimal("10"))
        self.assertEqual(self.item.effective_unit_price, Decimal("90.00"))
        self.assertEqual(self.item.effective_amount, Decimal("900.00"))
        self.assertTrue(self.item.has_adjustments)
        self.assertEqual(self.item.adjustment_rows().count(), 1)

    def test_expense_line_contract_values_and_aliases(self):
        line = self.expense_line
        self.assertTrue(line.is_category_line)
        self.assertFalse(line.is_product_line)
        self.assertEqual(line.quantity, Decimal("1.00"))
        self.assertEqual(line.unit_price, Decimal("100.00"))
        self.assertEqual(line.total_price, Decimal("100.00"))
        self.assertEqual(line.effective_quantity, Decimal("1.00"))
        self.assertEqual(line.effective_unit_price, Decimal("100.00"))
        self.assertEqual(line.effective_amount, Decimal("100.00"))
        self.assertFalse(line.has_adjustments)
        self.assertEqual(line.adjustment_rows().count(), 0)

        apply_line_changes(
            self.expense,
            [{"action": "edit", "line": line, "amount": Decimal("120.00")}],
            officer=self.officer,
            date=date.today(),
        )
        line.refresh_from_db()
        self.assertEqual(line.effective_quantity, Decimal("1.00"))
        self.assertEqual(line.effective_unit_price, Decimal("120.00"))
        self.assertEqual(line.effective_amount, Decimal("120.00"))
        self.assertTrue(line.has_adjustments)
        self.assertEqual(line.adjustment_rows().count(), 1)

        apply_line_changes(
            self.expense,
            [{"action": "remove", "line": line}],
            officer=self.officer,
            date=date.today(),
        )
        line.refresh_from_db()
        self.assertEqual(line.effective_amount, Decimal("0.00"))
        self.assertEqual(line.effective_quantity, Decimal("0.00"))
        self.assertEqual(line.effective_unit_price, Decimal("0.00"))

    def test_adjustment_line_adjustment_property_covers_all_cases(self):
        header = Adjustment(
            operation=self.purchase,
            type=AdjustmentType.PURCHASE_DISCOUNT,
            amount=Decimal("5.00"),
            reason="discount",
            date=date.today(),
            officer=self.officer,
        )
        header.full_clean()
        header.save()
        self.assertIsNone(header.line_adjustment)

        item_row = InvoiceItemAdjustment.apply_changes(
            self.purchase,
            [
                {
                    "item": self.item,
                    "new_quantity": None,
                    "new_unit_price": Decimal("90.00"),
                }
            ],
            date=date.today(),
            officer=self.officer,
        )[0]
        self.assertEqual(item_row.adjustment.line_adjustment, item_row)

        expense_row = apply_line_changes(
            self.expense,
            [
                {
                    "action": "add",
                    "description": "Feed",
                    "category": self.feed,
                    "amount": Decimal("25.00"),
                }
            ],
            officer=self.officer,
            date=date.today(),
        )[0]
        self.assertEqual(expense_row.adjustment.line_adjustment, expense_row)

    def test_derive_adjustment_type_rejects_unsupported_operation(self):
        row = InvoiceItemAdjustment(
            operation=self.expense,
            invoice_item=self.item,
            type=InvoiceItemAdjustmentType.PURCHASE_ITEM_DECREASE,
            new_unit_price=Decimal("90.00"),
            date=date.today(),
            officer=self.officer,
        )
        with self.assertRaises(ValidationError):
            row._derive_adjustment_type(True)

    def test_shared_batch_number_mixin_peek_and_explicit_sync(self):
        self.assertEqual(InvoiceItem.next_batch_number(self.purchase), 2)
        self.assertEqual(
            self.expense_line.__class__.next_batch_number(self.expense), 2
        )
        second = InvoiceItem.objects.create(
            operation=self.purchase,
            product_template=self.template,
            description="explicit batch",
            quantity=Decimal("1"),
            unit_price=Decimal("10.00"),
            batch_number=5,
        )
        self.assertEqual(second.batch_number, 5)
        self.assertEqual(InvoiceItem.next_batch_number(self.purchase), 6)

        # The batch hook is a no-op for an unsaved line without a parent op.
        InvoiceItem(batch_number=None)._prepare_batch_number()


class UniformLineChangeServiceTests(LineContractTestBase):
    def test_expense_uniform_changes_cover_add_edit_remove_aliases(self):
        rows = apply_line_changes(
            self.expense,
            [
                {
                    "action": "add",
                    "description": "Feed",
                    "category": self.feed,
                    "amount": Decimal("50.00"),
                }
            ],
            officer=self.officer,
            reason="add feed",
            date=date.today(),
        )
        self.assertEqual(len(rows), 1)
        added = self.expense.expense_lines.get(description="Feed")
        self.assertEqual(added.effective_amount, Decimal("50.00"))

        apply_line_changes(
            self.expense,
            [
                {
                    "action": "edit",
                    "line": self.expense_line,
                    "amount": Decimal("120.00"),
                }
            ],
            officer=self.officer,
            date=date.today(),
        )
        self.expense_line.refresh_from_db()
        self.assertEqual(self.expense_line.effective_amount, Decimal("120.00"))

        apply_line_changes(
            self.expense,
            [
                {
                    "action": "edit",
                    "expense_line": self.expense_line,
                    "new_unit_price": Decimal("130.00"),
                }
            ],
            officer=self.officer,
            date=date.today(),
        )
        self.expense_line.refresh_from_db()
        self.assertEqual(self.expense_line.effective_amount, Decimal("130.00"))

        rows = apply_line_changes(
            self.expense,
            [
                {
                    "action": "add",
                    "description": "Medicine",
                    "category": self.feed,
                    "new_quantity": Decimal("2"),
                    "new_unit_price": Decimal("15.00"),
                }
            ],
            officer=self.officer,
            date=date.today(),
        )
        medicine = self.expense.expense_lines.get(description="Medicine")
        self.assertEqual(medicine.effective_amount, Decimal("30.00"))
        self.assertEqual(rows[0].new_amount, Decimal("30.00"))

        apply_line_changes(
            self.expense,
            [{"action": "remove", "line": self.expense_line}],
            officer=self.officer,
            date=date.today(),
        )
        self.expense_line.refresh_from_db()
        self.assertEqual(self.expense_line.effective_amount, Decimal("0.00"))

        with self.assertRaises(ValidationError):
            apply_line_changes(
                self.expense,
                [{"action": "bogus"}],
                officer=self.officer,
                date=date.today(),
            )

    def test_purchase_uniform_changes_cover_add_edit_remove(self):
        rows = apply_line_changes(
            self.purchase,
            [
                {
                    "action": "add",
                    "product_template": self.template,
                    "description": "Added lot",
                    "new_quantity": Decimal("2"),
                    "new_unit_price": Decimal("50.00"),
                }
            ],
            officer=self.officer,
            reason="add line",
            date=date.today(),
        )
        self.assertEqual(len(rows), 1)
        added = self.purchase.items.get(description="Added lot")
        self.assertEqual(added.effective_amount, Decimal("100.00"))

        apply_line_changes(
            self.purchase,
            [
                {
                    "action": "edit",
                    "line": added,
                    "new_quantity": Decimal("3"),
                    "new_unit_price": Decimal("60.00"),
                }
            ],
            officer=self.officer,
            date=date.today(),
        )
        added.refresh_from_db()
        self.assertEqual(added.effective_quantity, Decimal("3"))
        self.assertEqual(added.effective_unit_price, Decimal("60.00"))
        self.assertEqual(added.effective_amount, Decimal("180.00"))

        apply_line_changes(
            self.purchase,
            [{"action": "remove", "line": added}],
            officer=self.officer,
            date=date.today(),
        )
        added.refresh_from_db()
        self.assertEqual(added.effective_quantity, Decimal("0"))
        self.assertEqual(added.effective_amount, Decimal("0.00"))

        with self.assertRaises(ValidationError):
            apply_line_changes(
                self.purchase,
                [{"action": "bogus"}],
                officer=self.officer,
                date=date.today(),
            )

    def test_uniform_service_rejects_non_adjustable_operation_type(self):
        fake = SimpleNamespace(operation_type=OperationType.LOAN)
        with self.assertRaises(ValidationError):
            apply_line_changes(fake, [], officer=self.officer)

    def test_uniform_service_rejects_existing_change_without_line(self):
        with self.assertRaises(ValidationError):
            apply_line_changes(
                self.expense,
                [{"action": "edit", "amount": Decimal("10.00")}],
                officer=self.officer,
                date=date.today(),
            )
