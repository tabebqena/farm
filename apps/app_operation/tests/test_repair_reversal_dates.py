"""Tests for the legacy reversal-date repair command."""

import datetime
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.app_base.dates import BUSINESS_TZ, as_business_date, to_utc
from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.tests.general import make_user
from apps.app_operation.balances import balances_by_date
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CashInjectionOperation
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType


class RepairReversalDatesCommandTests(TestCase):
    def setUp(self):
        self.officer = make_user(username="officer_repair_dates", is_staff=True)
        self.world = Entity.create(EntityType.WORLD)
        self.person = Entity.create(
            EntityType.PERSON,
            name="Repair Person",
            start_date=datetime.date(2020, 1, 1),
        )
        self.day = datetime.date(2024, 1, 10)
        self.original = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.datetime(
                2024, 1, 10, 3, 0, tzinfo=BUSINESS_TZ
            ),
        )
        self.reversal = self.original.reverse(
            officer=self.officer,
            date=datetime.datetime(2024, 1, 10, 4, 0, tzinfo=BUSINESS_TZ),
            reason="Legacy reversal",
        )
        self.mirror = self.original.get_all_transactions().get(
            type=TransactionType.CASH_INJECTION_PAYMENT,
            reversal_of__isnull=False,
        )
        # Simulate legacy corruption: the reversal row predates the original
        # 03:00 timestamp (midnight) and its mirror lands on the next day.
        self.reversal.date = datetime.datetime(
            2024, 1, 10, 0, 0, tzinfo=BUSINESS_TZ
        )
        self.reversal.save(update_fields=["date"])
        self.mirror.date = datetime.datetime(
            2024, 1, 11, 12, 0, tzinfo=BUSINESS_TZ
        )
        self.mirror.save(update_fields=["date"])

    def test_dry_run_reports_and_changes_nothing(self):
        before = balances_by_date(self.person, [self.day])
        self.assertEqual(before[self.day], Decimal("100.0000"))

        out = StringIO()
        call_command(
            "repair_reversal_dates",
            "--dry-run",
            "--entity-id",
            str(self.person.pk),
            stdout=out,
        )
        output = out.getvalue()
        self.assertIn("fix_document", output)
        self.assertIn("fix_transaction", output)
        self.assertIn("document_fixes=1 mirror_fixes=2", output)

        self.reversal.refresh_from_db()
        self.mirror.refresh_from_db()
        self.assertEqual(as_business_date(self.reversal.date), self.day)
        self.assertEqual(
            to_utc(self.reversal.date),
            to_utc(datetime.datetime(2024, 1, 10, 0, 0, tzinfo=BUSINESS_TZ)),
        )
        self.assertEqual(as_business_date(self.mirror.date), datetime.date(2024, 1, 11))
        self.assertEqual(
            balances_by_date(self.person, [self.day])[self.day],
            Decimal("100.0000"),
        )

    def test_apply_aligns_reversal_and_mirror_dates(self):
        out = StringIO()
        call_command(
            "repair_reversal_dates",
            "--apply",
            "--entity-id",
            str(self.person.pk),
            stdout=out,
        )
        self.assertIn("applied: document_fixes=1 mirror_fixes=2", out.getvalue())

        self.original.refresh_from_db()
        self.reversal.refresh_from_db()
        self.mirror.refresh_from_db()
        self.assertFalse(self.reversal.date < self.original.date)
        self.assertEqual(self.reversal.date, self.original.date)
        self.assertEqual(self.mirror.date, self.original.date)
        self.assertEqual(
            Transaction.objects.filter(pk=self.mirror.pk).count(), 1
        )

        balances = balances_by_date(
            self.person, [self.day, datetime.date(2024, 1, 11)]
        )
        self.assertEqual(balances[self.day], Decimal("0.0000"))
        self.assertEqual(balances[datetime.date(2024, 1, 11)], Decimal("0.0000"))
