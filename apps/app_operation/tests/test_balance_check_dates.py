"""Balance guards must use the operation/payment date, not today's balance.

Regression suite for backdated operations: a fund that only received money
*after* the operation date must not be allowed to cover that operation, while
the balance genuinely available on the operation date still can.

Dates are relative to today so the fixture always sits inside an open
financial period created from the entity's ``start_date``.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CashWithdrawalOperation,
    CorrectionOperation,
    InternalTransferOperation,
    LoanOperation,
)

User = get_user_model()

TODAY = date.today()
START = TODAY - timedelta(days=30)
INFLOW_DATE = TODAY - timedelta(days=20)
DRAIN_DATE = TODAY - timedelta(days=15)
LATE_INFLOW_DATE = TODAY - timedelta(days=5)


class BalanceCheckDateTestBase(TestCase):
    """Seed a fund with 1,000 historical, 900 spent, then 1,000 arriving late.

    Result: balance at ``DRAIN_DATE`` is 100.00 while the current balance is
    1,100.00 — the exact shape of the reported bug.
    """

    def setUp(self):
        self.system = Entity.create(EntityType.SYSTEM)
        self.world = Entity.create(EntityType.WORLD)
        self.officer = User.objects.create_user(
            username="date_guard_officer", password="testpass", is_staff=True
        )

    # ---- fund history helpers -------------------------------------------

    def _credit(self, entity, amount, when):
        """Post a one-shot cash inflow with the correction (balance-moving) type."""
        CorrectionOperation(
            source=self.system,
            destination=entity,
            amount=amount,
            operation_type=OperationType.CORRECTION_CREDIT,
            date=when,
            description="Balance-check fixture credit",
            officer=self.officer,
        ).save()

    def _debit(self, entity, amount, when):
        """Post a one-shot cash outflow with the correction (balance-moving) type."""
        CorrectionOperation(
            source=entity,
            destination=self.system,
            amount=amount,
            operation_type=OperationType.CORRECTION_DEBIT,
            date=when,
            description="Balance-check fixture debit",
            officer=self.officer,
        ).save()

    def _seed_future_inflow(self, entity):
        """1000 in -> 900 out -> 1000 in (late). Current 1100, at DRAIN_DATE 100."""
        self._credit(entity, Decimal("1000.00"), INFLOW_DATE)
        self._debit(entity, Decimal("900.00"), DRAIN_DATE)
        self._credit(entity, Decimal("1000.00"), LATE_INFLOW_DATE)


class EntityCanPayAsOfTest(BalanceCheckDateTestBase):
    def setUp(self):
        super().setUp()
        self.person = Entity.create(
            EntityType.PERSON,
            name="Historical Person",
            is_internal=True,
            start_date=START,
        )
        self._seed_future_inflow(self.person)

    def test_default_can_pay_uses_current_balance(self):
        self.assertEqual(self.person.balance, Decimal("1100.00"))
        self.assertTrue(self.person.can_pay(Decimal("500.00")))

    def test_can_pay_as_of_uses_balance_on_that_date(self):
        """At DRAIN_DATE only 100 is available, even though 1,100 is available now."""
        self.assertFalse(
            self.person.can_pay(Decimal("500.00"), as_of=DRAIN_DATE)
        )
        # Before the drain, the full 1,000 was genuinely available.
        self.assertTrue(
            self.person.can_pay(Decimal("500.00"), as_of=INFLOW_DATE)
        )


class BackdatedCreationBalanceCheckTest(BalanceCheckDateTestBase):
    def test_create_time_guard_uses_operation_date(self):
        """Internal Transfer at DRAIN_DATE is blocked despite today's 1,100."""
        source = Entity.create(
            EntityType.PERSON,
            name="Transfer Source",
            is_internal=True,
            start_date=START,
        )
        destination = Entity.create(
            EntityType.PERSON,
            name="Transfer Destination",
            is_internal=True,
            start_date=START,
        )
        self._seed_future_inflow(source)

        op = InternalTransferOperation(
            source=source,
            destination=destination,
            amount=Decimal("500.00"),
            operation_type=OperationType.INTERNAL_TRANSFER,
            date=DRAIN_DATE,
            description="Backdated transfer",
            officer=self.officer,
        )
        with self.assertRaisesRegex(ValidationError, "as of"):
            op.save()

        # The failed create must not move any money.
        self.assertEqual(source.balance, Decimal("1100.00"))


class BackdatedPaymentBalanceCheckTest(BalanceCheckDateTestBase):
    def test_one_shot_payment_guard_uses_operation_date(self):
        """Cash withdrawal at DRAIN_DATE is blocked although today's balance covers it."""
        person = Entity.create(
            EntityType.PERSON,
            name="Withdrawer",
            is_internal=True,
            start_date=START,
        )
        self._seed_future_inflow(person)

        op = CashWithdrawalOperation(
            source=person,
            destination=self.world,
            amount=Decimal("500.00"),
            operation_type=OperationType.CASH_WITHDRAWAL,
            date=DRAIN_DATE,
            description="Backdated withdrawal",
            officer=self.officer,
        )
        with self.assertRaisesRegex(ValidationError, "as of"):
            op.save()

        self.assertEqual(person.balance, Decimal("1100.00"))

    def test_manual_payment_guard_uses_payment_date(self):
        """A backdated manual payment is checked at its own date, not today."""
        project = Entity.create(
            EntityType.PROJECT,
            name="Lending Project",
            is_internal=True,
            start_date=START,
        )
        debtor = Entity.create(EntityType.PERSON, name="Debtor", start_date=START)
        self._seed_future_inflow(project)

        op = LoanOperation(
            source=project,
            destination=debtor,
            amount=Decimal("1000.00"),
            operation_type=OperationType.LOAN,
            date=TODAY,
            description="Loan",
            officer=self.officer,
        )
        op.save()

        with self.assertRaisesRegex(ValidationError, "as of"):
            op.create_payment_transaction(
                amount=Decimal("500.00"),
                officer=self.officer,
                date=DRAIN_DATE,
            )

        # The same payment is valid on a date where the money did exist.
        op.create_payment_transaction(
            amount=Decimal("500.00"),
            officer=self.officer,
            date=INFLOW_DATE,
        )
        self.assertEqual(op.amount_settled, Decimal("500.00"))
        self.assertEqual(project.balance, Decimal("600.00"))
