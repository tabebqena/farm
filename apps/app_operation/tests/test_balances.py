"""Tests for post-operation cash balances (``balances_after_operations``).

The helper prices the entity operation list's optional "balance after"
extra: the entity's cash balance immediately after each operation's
creation payment, replayed over the full payment ledger in (date, pk)
order — independent of any list filtering or pagination.
"""

import datetime
from decimal import Decimal

from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.tests.general import make_user
from apps.app_operation.balances import balances_after_operations
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CashInjectionOperation,
    CashWithdrawalOperation,
    LoanOperation,
)


class BalancesAfterOperationsTest(TestCase):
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

    def test_balances_follow_cash_operations_in_ledger_order(self):
        first = self.injection("100.00", datetime.date(2024, 1, 1))
        second = self.injection("50.00", datetime.date(2024, 1, 3))
        withdrawal = CashWithdrawalOperation.objects.create(
            source=self.person,
            destination=self.world,
            officer=self.officer,
            operation_type=OperationType.CASH_WITHDRAWAL,
            amount=Decimal("30.00"),
            date=datetime.date(2024, 1, 5),
        )

        balances = balances_after_operations(
            self.person, [withdrawal, second, first]
        )

        self.assertEqual(balances[first.pk], Decimal("100.0000"))
        self.assertEqual(balances[second.pk], Decimal("150.0000"))
        self.assertEqual(balances[withdrawal.pk], Decimal("120.0000"))
        # The last balance is the entity's current cash balance.
        self.assertEqual(balances[withdrawal.pk], self.person.balance)

    def test_same_day_operations_anchor_at_their_own_payment(self):
        """Two same-day injections price sequentially, not end-of-day."""
        morning = self.injection("100.00", datetime.date(2024, 2, 1))
        afternoon = self.injection("25.00", datetime.date(2024, 2, 1))

        balances = balances_after_operations(self.person, [morning, afternoon])

        self.assertEqual(balances[morning.pk], Decimal("100.0000"))
        self.assertEqual(balances[afternoon.pk], Decimal("125.0000"))

    def test_operation_without_creation_payment_uses_that_days_balance(self):
        """A non-cash operation shows the balance as of its date."""
        borrower = Entity.create(
            EntityType.PERSON,
            name="Balance Borrower",
            start_date=datetime.date(2020, 1, 1),
        )
        funding = self.injection("100.00", datetime.date(2024, 1, 1))
        # No disbursement at creation: the loan itself moves no cash yet.
        loan = LoanOperation.objects.create(
            source=self.person,
            destination=borrower,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("999.00"),
            date=datetime.date(2024, 1, 2),
            description="Undisbursed loan",
        )
        early_loan = LoanOperation.objects.create(
            source=self.person,
            destination=borrower,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("10.00"),
            date=datetime.date(2023, 12, 31),
            description="Loan before any cash",
        )

        balances = balances_after_operations(
            self.person, [funding, loan, early_loan]
        )

        self.assertEqual(balances[funding.pk], Decimal("100.0000"))
        self.assertEqual(balances[loan.pk], Decimal("100.0000"))
        self.assertEqual(balances[early_loan.pk], Decimal("0.0000"))

    def test_reversed_and_reversal_rows_keep_their_point_in_history(self):
        original = self.injection("100.00", datetime.date(2024, 1, 1))
        # Real reversals are dated today; their mirror transactions land
        # today too, so the reversal row's end-of-day balance is back to 0.
        original.reverse(officer=self.officer, date=datetime.date.today())
        reversal = Operation.objects.get(reversal_of=original)

        balances = balances_after_operations(self.person, [original, reversal])

        # After the original payment the balance was 100; after the
        # reversal operation it is back to 0.
        self.assertEqual(balances[original.pk], Decimal("100.0000"))
        self.assertEqual(balances[reversal.pk], Decimal("0.0000"))

    def test_empty_operations_returns_empty_dict(self):
        self.assertEqual(balances_after_operations(self.person, []), {})
