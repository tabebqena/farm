"""Tests for repayment operations (loan / worker advance split)."""

import datetime
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from apps.app_base.dates import as_business_date
from apps.app_entity.models import Entity, EntityType
from apps.app_operation.balances import balances_by_date
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    LoanOperation,
    LoanRepaymentOperation,
    WorkerAdvanceRepaymentOperation,
)
from apps.app_operation.tests.base import (
    BaseOperationTestCase,
    inject_person_fund,
    make_worker,
    make_worker_advance,
)
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType


class RepaymentOperationTests(BaseOperationTestCase):
    def setUp(self):
        super().setUp()
        self.creditor = Entity.create(EntityType.PERSON, name="Repay Creditor")
        self.debtor = Entity.create(EntityType.PERSON, name="Repay Debtor")
        inject_person_fund(self.world, self.creditor, Decimal("5000.00"), self.officer)
        inject_person_fund(self.world, self.debtor, Decimal("5000.00"), self.officer)
        self.today = datetime.date.today()
        self.loan = LoanOperation(
            source=self.creditor,
            destination=self.debtor,
            amount=Decimal("1000.00"),
            operation_type=OperationType.LOAN,
            date=self.today,
            description="Loan test",
            officer=self.officer,
        )
        self.loan.save()
        self.loan.create_payment_transaction(
            amount=Decimal("1000.00"),
            officer=self.officer,
            date=self.today,
        )

    def test_loan_repayment_creates_linked_child_operation(self):
        tx = self.loan.create_repayment_transaction(
            amount=Decimal("400.00"),
            officer=self.officer,
            date=self.today,
            description="First repayment",
        )
        child = Operation.objects.cast(self.loan.repayment_operations.get())
        self.assertIsInstance(child, LoanRepaymentOperation)
        self.assertEqual(child.parent_operation_id, self.loan.pk)
        self.assertEqual(child.amount, Decimal("400.00"))
        self.assertEqual(as_business_date(child.date), self.today)
        self.assertEqual(child.source_id, self.debtor.pk)
        self.assertEqual(child.destination_id, self.creditor.pk)
        self.assertEqual(tx.document, child)
        child_types = sorted(
            child.get_all_transactions().values_list("type", flat=True)
        )
        self.assertEqual(
            child_types,
            sorted(
                [
                    TransactionType.LOAN_REPAYMENT_ISSUANCE,
                    TransactionType.LOAN_REPAYMENT,
                ]
            ),
        )
        self.assertEqual(self.loan.amount_repayed, Decimal("400.00"))

    def test_repayment_operation_appears_in_entity_list_and_balance(self):
        self.loan.create_repayment_transaction(
            amount=Decimal("400.00"),
            officer=self.officer,
            date=self.today,
        )
        child = Operation.objects.cast(self.loan.repayment_operations.get())
        self.assertEqual(
            balances_by_date(self.creditor, [self.today])[self.today],
            self.creditor.balance,
        )
        client = Client()
        client.login(username="officer", password="testpass")
        response = client.get(
            reverse("operation_list_view", kwargs={"person_pk": self.creditor.pk})
        )
        self.assertEqual(response.status_code, 200)
        listed = {item["operation"].pk for item in response.context["operations"]}
        self.assertIn(child.pk, listed)

    def test_reversing_repayment_operation_restores_parent(self):
        self.loan.create_repayment_transaction(
            amount=Decimal("400.00"),
            officer=self.officer,
            date=self.today,
        )
        child = Operation.objects.cast(self.loan.repayment_operations.get())
        child.reverse(officer=self.officer, reason="Undo repayment")
        child.refresh_from_db()
        self.assertTrue(child.is_reversed)
        self.assertEqual(child.reversed_by.date, child.date)
        self.assertEqual(self.loan.amount_repayed, Decimal("0.00"))
        self.assertFalse(self.loan.is_fully_repayed)
        # Reversal mirrors also carry the original transaction date.
        for original in child.get_all_transactions().filter(reversal_of__isnull=True):
            self.assertEqual(original.reversed_by.date, original.date)

    def test_worker_advance_repayment_creates_child_and_reverses(self):
        worker = make_worker(self.project, "Repay Worker")
        advance = make_worker_advance(
            self.project, worker, self.officer, Decimal("1000.00")
        )
        advance.create_repayment_transaction(
            amount=Decimal("300.00"),
            officer=self.officer,
            date=self.today,
        )
        child = Operation.objects.cast(advance.repayment_operations.get())
        self.assertIsInstance(child, WorkerAdvanceRepaymentOperation)
        self.assertEqual(child.parent_operation_id, advance.pk)
        self.assertEqual(child.source_id, worker.pk)
        self.assertEqual(child.destination_id, self.project.pk)
        self.assertEqual(advance.amount_repayed, Decimal("300.00"))
        child_types = sorted(
            child.get_all_transactions().values_list("type", flat=True)
        )
        self.assertIn(TransactionType.WORKER_ADVANCE_REPAYMENT, child_types)
        self.assertIn(TransactionType.WORKER_ADVANCE_REPAYMENT_ISSUANCE, child_types)
        child.reverse(officer=self.officer, reason="Undo")
        advance.refresh_from_db()
        self.assertEqual(advance.amount_repayed, Decimal("0.00"))


class MigrateRepaymentOperationsCommandTests(BaseOperationTestCase):
    def setUp(self):
        super().setUp()
        self.creditor = Entity.create(EntityType.PERSON, name="Legacy Creditor")
        self.debtor = Entity.create(EntityType.PERSON, name="Legacy Debtor")
        inject_person_fund(self.world, self.creditor, Decimal("5000.00"), self.officer)
        inject_person_fund(self.world, self.debtor, Decimal("5000.00"), self.officer)
        self.today = datetime.date.today()
        self.loan = LoanOperation(
            source=self.creditor,
            destination=self.debtor,
            amount=Decimal("1000.00"),
            operation_type=OperationType.LOAN,
            date=self.today,
            description="Legacy loan",
            officer=self.officer,
        )
        self.loan.save()
        self.loan.create_payment_transaction(
            amount=Decimal("1000.00"),
            officer=self.officer,
            date=self.today,
        )
        # Legacy direct repayment transaction on the parent operation.
        self.legacy_tx = Transaction.create(
            source=self.debtor,
            target=self.creditor,
            document=self.loan,
            tx_type=TransactionType.LOAN_REPAYMENT,
            amount=Decimal("400.00"),
            officer=self.officer,
            date=self.today,
        )
        self.assertEqual(self.loan.amount_repayed, Decimal("400.00"))

    def test_dry_run_reports_without_creating_child(self):
        out = StringIO()
        call_command(
            "migrate_repayment_operations",
            "--dry-run",
            "--entity-id",
            str(self.creditor.pk),
            stdout=out,
        )
        self.assertIn("migrated=1", out.getvalue())
        self.assertEqual(self.loan.repayment_operations.count(), 0)
        self.assertEqual(self.loan.amount_repayed, Decimal("400.00"))

    def test_apply_converts_legacy_repayment_and_is_idempotent(self):
        out = StringIO()
        call_command(
            "migrate_repayment_operations",
            "--apply",
            "--entity-id",
            str(self.creditor.pk),
            stdout=out,
        )
        self.assertIn("applied: migrated=1", out.getvalue())
        self.assertEqual(self.loan.repayment_operations.count(), 1)
        self.assertEqual(self.loan.amount_repayed, Decimal("400.00"))
        self.legacy_tx.refresh_from_db()
        self.assertTrue(self.legacy_tx.is_reversed)

        # Second run creates no duplicate child.
        out2 = StringIO()
        call_command(
            "migrate_repayment_operations",
            "--apply",
            "--entity-id",
            str(self.creditor.pk),
            stdout=out2,
        )
        self.assertIn("migrated=0", out2.getvalue())
        self.assertEqual(self.loan.repayment_operations.count(), 1)
