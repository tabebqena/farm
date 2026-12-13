"""Tests for bad-debt write-off (obligation settlement) creation and guards."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError

from apps.app_adjustment.forms import AccountingAdjustmentForm
from apps.app_adjustment.models import AdjustmentType
from apps.app_entity.models import Entity, EntityType, StakeholderRole
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    LoanOperation,
    PurchaseOperation,
    SaleOperation,
)
from apps.app_operation.tests.base import (
    BaseOperationTestCase,
    inject_person_fund,
    make_stakeholder,
    make_worker,
    make_worker_advance,
)
from apps.app_settlement.models import ObligationSettlement, SettlementKind
from apps.app_transaction.transaction_type import TransactionType


class SettlementTestBase(BaseOperationTestCase):
    """Canonical world plus an unpaid credit sale to a client."""

    sale_amount = Decimal("1000.00")

    def setUp(self):
        super().setUp()
        self.client_entity = Entity.create(
            EntityType.PERSON, name="Defaulting Client", is_client=True
        )
        make_stakeholder(
            self.project, self.client_entity, role=StakeholderRole.CLIENT
        )
        self.sale = self._make_sale(self.sale_amount)

    def _make_sale(self, amount):
        op = SaleOperation(
            source=self.client_entity,
            destination=self.project,
            amount=amount,
            operation_type=OperationType.SALE,
            date=date.today(),
            description="Credit sale",
            officer=self.officer,
        )
        op.save()
        return op

    def _kind_for(self, operation):
        if operation.operation_type == OperationType.SALE:
            return SettlementKind.SALE_BAD_DEBT_WRITE_OFF
        if operation.operation_type == OperationType.LOAN:
            return SettlementKind.LOAN_BAD_DEBT_WRITE_OFF
        return SettlementKind.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF

    def _write_off(
        self,
        operation=None,
        amount=Decimal("600.00"),
        reason="Client defaulted",
        date_=None,
        kind=None,
    ):
        operation = operation or self.sale
        settlement = ObligationSettlement(
            operation=operation,
            kind=kind or self._kind_for(operation),
            amount=amount,
            reason=reason,
            date=date_ or date.today(),
            officer=self.officer,
        )
        settlement.save()
        return settlement


class SaleWriteOffCreationTest(SettlementTestBase):
    """A sale write-off writes one non-cash transaction and changes no amount."""

    def test_creates_one_non_cash_write_off_transaction(self):
        settlement = self._write_off(amount=Decimal("600.00"))

        txs = settlement.get_all_transactions()
        self.assertEqual(txs.count(), 1)
        tx = txs.get()
        self.assertEqual(tx.type, TransactionType.SALE_BAD_DEBT_WRITE_OFF)
        self.assertEqual(tx.source, self.project)
        self.assertEqual(tx.target, self.client_entity)
        self.assertEqual(tx.amount, Decimal("600.0000"))
        self.assertEqual(tx.document, settlement)

    def test_declared_and_effective_amounts_unchanged(self):
        self._write_off(amount=Decimal("600.00"))

        self.sale.refresh_from_db()
        self.assertEqual(self.sale.amount, Decimal("1000.00"))
        self.assertEqual(self.sale.effective_amount, Decimal("1000.00"))

    def test_cash_balance_unchanged(self):
        before = self.project.balance
        self._write_off(amount=Decimal("600.00"))
        self.assertEqual(self.project.balance, before)

    def test_receivables_and_payables_reduced(self):
        self._write_off(amount=Decimal("600.00"))

        self.assertEqual(self.project.receivables, Decimal("400.0000"))
        self.assertEqual(self.client_entity.payables, Decimal("400.0000"))

    def test_partial_write_off_reduces_the_collectible_remainder(self):
        self._write_off(amount=Decimal("600.00"))

        self.sale.refresh_from_db()
        self.assertEqual(self.sale.written_off_amount, Decimal("600.00"))
        self.assertEqual(
            self.sale.amount_remaining_to_settle, Decimal("400.00")
        )

    def test_write_off_above_remaining_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._write_off(amount=Decimal("1000.01"))

    def test_write_off_equal_to_remaining_is_allowed(self):
        self._write_off(amount=Decimal("600.00"))
        self._write_off(amount=Decimal("400.00"))
        self.assertEqual(self.sale.written_off_amount, Decimal("1000.00"))

    def test_zero_or_negative_amount_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._write_off(amount=Decimal("0.00"))

    def test_reason_is_required(self):
        with self.assertRaises(ValidationError):
            self._write_off(amount=Decimal("100.00"), reason="")

    def test_kind_must_match_operation_type(self):
        with self.assertRaises(ValidationError):
            self._write_off(
                amount=Decimal("100.00"),
                kind=SettlementKind.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,
            )

    def test_unsupported_operation_type_is_rejected(self):
        vendor = Entity.create(
            EntityType.PERSON, name="Some Vendor", is_vendor=True
        )
        make_stakeholder(self.project, vendor, role=StakeholderRole.VENDOR)
        purchase = PurchaseOperation(
            source=self.project,
            destination=vendor,
            amount=Decimal("300.00"),
            operation_type=OperationType.PURCHASE,
            date=date.today(),
            description="Purchase",
            officer=self.officer,
        )
        purchase.save()

        with self.assertRaises(ValidationError):
            self._write_off(operation=purchase, amount=Decimal("100.00"))

    def test_write_off_on_reversed_operation_is_rejected(self):
        self.sale.reverse(officer=self.officer)
        self.sale.refresh_from_db()
        with self.assertRaises(ValidationError):
            self._write_off(amount=Decimal("100.00"))


class WorkerAdvanceWriteOffCreationTest(SettlementTestBase):
    """A worker-advance write-off writes the matching non-cash transaction."""

    amount = Decimal("1000.00")

    def setUp(self):
        super().setUp()
        self.worker = make_worker(self.project, "Ali Worker")
        self.advance = make_worker_advance(
            self.project, self.worker, self.officer, self.amount
        )

    def test_creates_worker_write_off_transaction(self):
        settlement = self._write_off(
            operation=self.advance, amount=Decimal("800.00"), reason="Worker left"
        )

        tx = settlement.get_all_transactions().get()
        self.assertEqual(tx.type, TransactionType.WORKER_ADVANCE_BAD_DEBT_WRITE_OFF)
        self.assertEqual(tx.source, self.project)
        self.assertEqual(tx.target, self.worker)

    def test_cap_is_the_disbursed_amount(self):
        with self.assertRaises(ValidationError):
            self._write_off(operation=self.advance, amount=Decimal("1000.01"))

    def test_cap_is_reduced_by_repayments(self):
        self.advance.create_repayment_transaction(
            amount=Decimal("200.00"), officer=self.officer, date=date.today()
        )
        with self.assertRaises(ValidationError):
            self._write_off(operation=self.advance, amount=Decimal("800.01"))

        self._write_off(operation=self.advance, amount=Decimal("800.00"))
        self.advance.refresh_from_db()
        self.assertEqual(self.advance.amount_remaining_to_repay, Decimal("0.00"))


def make_disbursed_loan(creditor, debtor, officer, amount, *, disburse=True):
    """A saved loan, optionally disbursed in full (the repayable amount)."""
    op = LoanOperation(
        source=creditor,
        destination=debtor,
        amount=amount,
        operation_type=OperationType.LOAN,
        date=date.today(),
        description="Test loan",
        officer=officer,
    )
    op.save()
    if disburse:
        op.create_payment_transaction(
            amount=amount, officer=officer, date=date.today()
        )
    return op


class LoanWriteOffCreationTest(SettlementTestBase):
    """Loan forgiveness: same document, creditor -> debtor, capped at disbursed."""

    amount = Decimal("1000.00")

    def setUp(self):
        super().setUp()
        self.debtor = Entity.create(EntityType.PERSON, name="Debtor Person")
        self.loan = make_disbursed_loan(
            self.project, self.debtor, self.officer, self.amount
        )

    def test_creates_loan_write_off_transaction(self):
        settlement = self._write_off(
            operation=self.loan, amount=Decimal("800.00"), reason="Debtor defaulted"
        )

        tx = settlement.get_all_transactions().get()
        self.assertEqual(tx.type, TransactionType.LOAN_BAD_DEBT_WRITE_OFF)
        self.assertEqual(tx.source, self.project)
        self.assertEqual(tx.target, self.debtor)
        self.assertEqual(tx.amount, Decimal("800.0000"))
        self.assertNotIn(
            tx.type,
            TransactionType.payment_types(),
            "a write-off must never move cash",
        )

    def test_undisbursed_loan_has_nothing_to_write_off(self):
        undisbursed = make_disbursed_loan(
            self.project, self.debtor, self.officer, self.amount, disburse=False
        )

        with self.assertRaises(ValidationError):
            self._write_off(
                operation=undisbursed,
                amount=Decimal("1.00"),
                reason="Debtor defaulted",
            )

    def test_cap_is_reduced_by_repayments(self):
        self.loan.create_repayment_transaction(
            amount=Decimal("200.00"), officer=self.officer, date=date.today()
        )

        with self.assertRaises(ValidationError):
            self._write_off(
                operation=self.loan,
                amount=Decimal("800.01"),
                reason="Debtor defaulted",
            )

        self._write_off(
            operation=self.loan, amount=Decimal("800.00"), reason="Debtor defaulted"
        )
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.amount_remaining_to_repay, Decimal("0.00"))
        self.assertTrue(self.loan.is_fully_repayed)

    def test_kind_must_match_the_loan_operation(self):
        with self.assertRaises(ValidationError):
            self._write_off(
                operation=self.loan,
                amount=Decimal("100.00"),
                reason="Debtor defaulted",
                kind=SettlementKind.SALE_BAD_DEBT_WRITE_OFF,
            )

    def test_person_creditor_project_debtor_is_allowed(self):
        """Loans allow any non-virtual pair: a person lender, a project debtor."""
        creditor = Entity.create(EntityType.PERSON, name="Person Creditor")
        inject_person_fund(self.world, creditor, Decimal("5000.00"), self.officer)
        project_debtor = Entity.create(EntityType.PROJECT, name="Debtor Project")
        loan = make_disbursed_loan(
            creditor, project_debtor, self.officer, self.amount
        )

        settlement = self._write_off(
            operation=loan,
            amount=Decimal("1000.00"),
            reason="Debtor defaulted",
        )

        tx = settlement.get_all_transactions().get()
        self.assertEqual(tx.type, TransactionType.LOAN_BAD_DEBT_WRITE_OFF)
        self.assertEqual(tx.source, creditor)
        self.assertEqual(tx.target, project_debtor)
        self.assertEqual(project_debtor.payables, Decimal("0.0000"))
        self.assertEqual(creditor.receivables, Decimal("0.0000"))


class LegacyAdjustmentFormTest(SettlementTestBase):
    """The legacy SALE_WRITE_OFF adjustment type is no longer offered."""

    def test_sale_write_off_hidden_from_adjustment_form(self):
        form = AccountingAdjustmentForm(operation_type=OperationType.SALE)
        values = {value for value, _label in form.fields["type"].choices}
        self.assertNotIn(AdjustmentType.SALE_WRITE_OFF, values)
        # The other sale reductions stay available.
        self.assertIn(AdjustmentType.SALE_DISCOUNT, values)
