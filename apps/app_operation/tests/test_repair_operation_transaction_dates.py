"""Tests for the operation AUTO transaction date repair command."""

import datetime
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.app_base.dates import BUSINESS_TZ
from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.tests.general import make_user
from apps.app_operation.balances import balances_by_date
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CashInjectionOperation


class RepairOperationTransactionDatesTests(TestCase):
    def setUp(self):
        self.officer = make_user(username="officer_repair_op_dates", is_staff=True)
        self.world = Entity.create(EntityType.WORLD)
        self.person = Entity.create(
            EntityType.PERSON,
            name="Repair Op Dates Person",
            start_date=datetime.date(2020, 1, 1),
        )
        self.day = datetime.date(2024, 1, 10)
        self.operation = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.datetime(2024, 1, 10, 3, 0, tzinfo=BUSINESS_TZ),
        )
        # Simulate legacy date edit: operation date changed but AUTO txs stayed.
        for tx in self.operation.get_all_transactions():
            tx.date = datetime.datetime(2024, 1, 11, 3, 0, tzinfo=BUSINESS_TZ)
            tx.save(update_fields=["date"])
        self.next_day = datetime.date(2024, 1, 11)

    def test_dry_run_reports_without_changes(self):
        out = StringIO()
        call_command(
            "repair_operation_transaction_dates",
            "--dry-run",
            "--entity-id",
            str(self.person.pk),
            stdout=out,
        )
        self.assertIn("transaction_fixes=2", out.getvalue())
        self.assertEqual(
            balances_by_date(self.person, [self.day])[self.day],
            Decimal("0.0000"),
        )
        self.assertEqual(
            balances_by_date(self.person, [self.next_day])[self.next_day],
            Decimal("100.0000"),
        )

    def test_apply_aligns_auto_transactions_to_operation_date(self):
        out = StringIO()
        call_command(
            "repair_operation_transaction_dates",
            "--apply",
            "--entity-id",
            str(self.person.pk),
            stdout=out,
        )
        self.assertIn("applied: transaction_fixes=2", out.getvalue())
        tx_dates = {
            tx.date for tx in self.operation.get_all_transactions()
        }
        self.assertEqual(tx_dates, {self.operation.date})
        self.assertEqual(
            balances_by_date(self.person, [self.day])[self.day],
            Decimal("100.0000"),
        )
        self.assertEqual(
            balances_by_date(self.person, [self.next_day])[self.next_day],
            Decimal("100.0000"),
        )
