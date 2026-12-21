"""Tests for end-of-day cash balances (``balances_by_date``).

The helper prices the entity operation list's optional end-of-day balance
extra: the entity's cash balance at the end of each displayed day, replayed
over the full payment ledger in (date, pk) order — independent of any list
filtering or pagination.
"""

import datetime
from decimal import Decimal

from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.tests.general import make_user
from apps.app_operation.balances import balances_by_date
from apps.app_operation.models.operation_type import OperationType
from apps.app_base.dates import as_business_date
from apps.app_transaction.transaction_type import TransactionType
from apps.app_operation.models.proxies import (
    CashInjectionOperation,
    CashWithdrawalOperation,
    LoanOperation,
)


class BalancesByDateTest(TestCase):
    def setUp(self):
        self.officer = make_user(username="officer_balances", is_staff=True)
        self.world = Entity.create(EntityType.WORLD)
        self.person = Entity.create(
            EntityType.PERSON,
            name="Balance Person",
            start_date=datetime.date(2020, 1, 1),
        )

    def injection(self, amount, date):
        return CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal(amount),
            date=date,
        )

    def test_balances_follow_cash_days_in_ledger_order(self):
        self.injection("100.00", datetime.date(2024, 1, 1))
        self.injection("50.00", datetime.date(2024, 1, 3))
        withdrawal = CashWithdrawalOperation.objects.create(
            source=self.person,
            destination=self.world,
            officer=self.officer,
            operation_type=OperationType.CASH_WITHDRAWAL,
            amount=Decimal("30.00"),
            date=datetime.date(2024, 1, 5),
        )

        balances = balances_by_date(
            self.person,
            [
                datetime.date(2024, 1, 5),
                datetime.date(2024, 1, 1),
                datetime.date(2024, 1, 4),  # gap day: balance carries over
                datetime.date(2024, 1, 3),
            ],
        )

        self.assertEqual(
            balances,
            {
                datetime.date(2024, 1, 1): Decimal("100.0000"),
                datetime.date(2024, 1, 3): Decimal("150.0000"),
                datetime.date(2024, 1, 4): Decimal("150.0000"),
                datetime.date(2024, 1, 5): Decimal("120.0000"),
            },
        )
        # The latest day's balance is the entity's current cash balance.
        self.assertEqual(
            balances[as_business_date(withdrawal.date)], self.person.balance
        )

    def test_same_day_operations_collapse_to_one_end_of_day_balance(self):
        """Two same-day injections produce a single end-of-day value."""
        self.injection("100.00", datetime.date(2024, 2, 1))
        self.injection("25.00", datetime.date(2024, 2, 1))

        balances = balances_by_date(self.person, [datetime.date(2024, 2, 1)])

        self.assertEqual(
            balances, {datetime.date(2024, 2, 1): Decimal("125.0000")}
        )

    def test_day_without_cash_movement_keeps_previous_balance(self):
        borrower = Entity.create(
            EntityType.PERSON,
            name="Balance Borrower",
            start_date=datetime.date(2020, 1, 1),
        )
        self.injection("100.00", datetime.date(2024, 1, 1))
        # No disbursement at creation: the loan itself moves no cash yet.
        LoanOperation.objects.create(
            source=self.person,
            destination=borrower,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("999.00"),
            date=datetime.date(2024, 1, 2),
            description="Undisbursed loan",
        )
        LoanOperation.objects.create(
            source=self.person,
            destination=borrower,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("10.00"),
            date=datetime.date(2023, 12, 31),
            description="Loan before any cash",
        )

        balances = balances_by_date(
            self.person,
            [
                datetime.date(2023, 12, 31),
                datetime.date(2024, 1, 1),
                datetime.date(2024, 1, 2),
            ],
        )

        self.assertEqual(balances[datetime.date(2023, 12, 31)], Decimal("0.0000"))
        self.assertEqual(balances[datetime.date(2024, 1, 1)], Decimal("100.0000"))
        self.assertEqual(balances[datetime.date(2024, 1, 2)], Decimal("100.0000"))

    def test_manual_payment_lands_on_its_own_date(self):
        """A later disbursement does not rewrite the loan date's balance."""
        borrower = Entity.create(
            EntityType.PERSON,
            name="Balance Borrower",
            start_date=datetime.date(2020, 1, 1),
        )
        self.injection("100.00", datetime.date(2023, 12, 31))
        loan = LoanOperation.objects.create(
            source=self.person,
            destination=borrower,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("80.00"),
            date=datetime.date(2024, 1, 1),
            description="Loan disbursed later",
        )
        loan.create_payment_transaction(
            amount=Decimal("80.00"),
            officer=self.officer,
            date=datetime.date(2024, 1, 4),
        )

        balances = balances_by_date(
            self.person,
            [datetime.date(2024, 1, 1), datetime.date(2024, 1, 4)],
        )

        # Jan 1: loan created but not yet disbursed -> still 100.
        # Jan 4: the disbursement leaves the fund -> 20.
        self.assertEqual(balances[datetime.date(2024, 1, 1)], Decimal("100.0000"))
        self.assertEqual(balances[datetime.date(2024, 1, 4)], Decimal("20.0000"))

    def test_reversed_and_reversal_dates(self):
        original = self.injection("100.00", datetime.date(2024, 1, 1))
        # Real reversals are dated today; their mirror transactions land
        # today too, so today's end-of-day balance is back to 0 while the
        # original date still shows the pre-reversal 100.
        original.reverse(officer=self.officer, date=datetime.date.today())

        balances = balances_by_date(
            self.person,
            [datetime.date(2024, 1, 1), datetime.date.today()],
        )

        self.assertEqual(balances[datetime.date(2024, 1, 1)], Decimal("100.0000"))
        self.assertEqual(balances[datetime.date.today()], Decimal("0.0000"))

    def test_backdated_reversal_mirror_lands_on_reversal_date(self):
        """A reversal's mirror transaction uses the reversal date, not today."""
        original = self.injection("100.00", datetime.date(2024, 1, 1))
        reversal_date = datetime.date(2024, 1, 10)

        original.reverse(
            officer=self.officer,
            date=reversal_date,
            reason="Backdated correction",
        )

        mirror = original.get_all_transactions().get(
            type=TransactionType.CASH_INJECTION_PAYMENT,
            reversal_of__isnull=False,
        )
        self.assertEqual(as_business_date(mirror.date), reversal_date)
        self.assertIn("Backdated correction", mirror.description)

        balances = balances_by_date(
            self.person,
            [
                datetime.date(2024, 1, 1),
                datetime.date(2024, 1, 5),
                reversal_date,
            ],
        )

        self.assertEqual(balances[datetime.date(2024, 1, 1)], Decimal("100.0000"))
        self.assertEqual(balances[datetime.date(2024, 1, 5)], Decimal("100.0000"))
        self.assertEqual(balances[reversal_date], Decimal("0.0000"))

    def test_reversal_cannot_precede_original_operation(self):
        """An operation reversal cannot be dated before the original operation."""
        from django.core.exceptions import ValidationError

        original = self.injection("100.00", datetime.date(2024, 1, 10))
        with self.assertRaises(ValidationError):
            original.reverse(
                officer=self.officer,
                date=datetime.date(2024, 1, 9),
                reason="Too early",
            )
        original.refresh_from_db()
        self.assertFalse(original.is_reversed)
        self.assertEqual(
            original.get_all_transactions().filter(reversal_of__isnull=False).count(),
            0,
        )
        self.assertEqual(
            balances_by_date(self.person, [datetime.date(2024, 1, 10)])[
                datetime.date(2024, 1, 10)
            ],
            Decimal("100.0000"),
        )

    def test_reversal_cannot_precede_original_same_day_timestamp(self):
        """Same-day reversal must not be earlier than the original timestamp."""
        from django.core.exceptions import ValidationError

        from apps.app_base.dates import BUSINESS_TZ

        original = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.datetime(2024, 1, 10, 3, 0, tzinfo=BUSINESS_TZ),
        )
        with self.assertRaises(ValidationError):
            original.reverse(
                officer=self.officer,
                date=datetime.date(2024, 1, 10),
                reason="Midnight is before 3am",
            )
        original.refresh_from_db()
        self.assertFalse(original.is_reversed)

    def test_empty_dates_returns_empty_dict(self):
        self.assertEqual(balances_by_date(self.person, []), {})
