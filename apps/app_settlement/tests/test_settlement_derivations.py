"""Derivation tests: balances, obligations, P&L, balance sheet and reversals."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.tests.base import make_worker, make_worker_advance
from apps.app_report import reporting
from apps.app_settlement.tests.test_settlement_creation import (
    SettlementTestBase,
    make_disbursed_loan,
)
from apps.app_transaction.transaction_type import TransactionType


class SaleWriteOffDerivationsTest(SettlementTestBase):
    """The write-off extinguishes the receivable and lands as a P&L loss."""

    def test_profit_loss_keeps_gross_income_and_adds_bad_debt_cost(self):
        before = self.project.profit_loss()
        self._write_off(amount=Decimal("600.00"))

        # The sale income stays intact; the write-off is a separate 600 loss.
        self.assertEqual(self.project.profit_loss(), before - Decimal("600.00"))

    def test_income_statement_shows_separate_bad_debt_line(self):
        self._write_off(amount=Decimal("600.00"))
        period = self.project.financial_periods.get(end_date__isnull=True)

        statement = reporting.income_statement(period)
        # Gross sale income is untouched; the loss is its own cost line.
        self.assertEqual(
            statement["income"][TransactionType.SALE_ISSUANCE], Decimal("1000.00")
        )
        self.assertEqual(
            statement["costs"][TransactionType.SALE_BAD_DEBT_WRITE_OFF],
            Decimal("600.00"),
        )
        self.assertEqual(statement["costs_total"], Decimal("600.00"))

    def test_balance_sheet_reflects_the_loss_and_reconciles(self):
        self._write_off(amount=Decimal("600.00"))
        period = self.project.financial_periods.get(end_date__isnull=True)

        sheet = reporting.balance_sheet(period)
        self.assertEqual(sheet["receivables"], Decimal("400.00"))
        self.assertEqual(
            sheet["assets"], sheet["cash"] + sheet["receivables"] + sheet["inventory"]
        )
        self.assertEqual(sheet["equity"], sheet["assets"] - sheet["liabilities"])

    def test_collection_is_capped_by_the_write_off(self):
        self._write_off(amount=Decimal("600.00"))

        with self.assertRaises(ValidationError):
            self.sale.create_payment_transaction(
                amount=Decimal("500.00"), officer=self.officer, date=date.today()
            )

        self.sale.create_payment_transaction(
            amount=Decimal("400.00"), officer=self.officer, date=date.today()
        )

    def test_full_write_off_marks_the_sale_fully_settled(self):
        self._write_off(amount=Decimal("1000.00"))
        self.sale.refresh_from_db()

        self.assertTrue(self.sale.is_fully_settled)
        self.assertEqual(self.sale.amount_remaining_to_settle, Decimal("0.00"))
        with self.assertRaises(ValidationError):
            self.sale.create_payment_transaction(
                amount=Decimal("1.00"), officer=self.officer, date=date.today()
            )

    def test_operation_reverse_blocked_until_the_write_off_is_reversed(self):
        settlement = self._write_off(amount=Decimal("600.00"))

        with self.assertRaises(ValidationError):
            self.sale.reverse(officer=self.officer)

        settlement.reverse(officer=self.officer, reason="Debt recovered")
        self.sale.refresh_from_db()
        self.sale.reverse(officer=self.officer)
        self.sale.refresh_from_db()
        self.assertTrue(self.sale.is_reversed)

    def test_reversing_the_write_off_restores_the_receivable(self):
        before = self.project.profit_loss()
        settlement = self._write_off(amount=Decimal("600.00"))

        settlement.reverse(officer=self.officer, reason="Debt recovered")

        self.sale.refresh_from_db()
        self.assertEqual(self.project.receivables, Decimal("1000.0000"))
        self.assertEqual(self.client_entity.payables, Decimal("1000.0000"))
        self.assertEqual(self.sale.written_off_amount, Decimal("0.00"))
        self.assertEqual(self.project.profit_loss(), before)

        # Original + counter transaction; the pair nets to zero.
        txs = settlement.get_all_transactions()
        self.assertEqual(txs.count(), 2)
        counter = txs.get(reversal_of__isnull=False)
        self.assertEqual(counter.source, self.client_entity)
        self.assertEqual(counter.target, self.project)


class WorkerAdvanceWriteOffDerivationsTest(SettlementTestBase):
    """Worker advance: the receivable and the period asset disappear."""

    amount = Decimal("1000.00")

    def setUp(self):
        super().setUp()
        self.worker = make_worker(self.project, "Ali Worker")
        self.advance = make_worker_advance(
            self.project, self.worker, self.officer, self.amount
        )

    def test_write_off_clears_receivable_and_period_asset(self):
        self._write_off(
            operation=self.advance, amount=Decimal("1000.00"), reason="Worker left"
        )

        self.assertEqual(self.worker.payables, Decimal("0.0000"))

        # The advance receivable is gone; only the (unpaid) sale receivable in
        # the shared fixture remains.
        self.assertEqual(self.project.receivables, Decimal("1000.0000"))
        period = self.project.financial_periods.get(end_date__isnull=True)
        self.assertEqual(period.outstanding_worker_advance_paid, Decimal("0.00"))

    def test_worker_received_obligation_cleared_on_the_worker_period(self):
        self._write_off(
            operation=self.advance, amount=Decimal("1000.00"), reason="Worker left"
        )

        worker_period = self.worker.financial_periods.get(end_date__isnull=True)
        self.assertEqual(
            worker_period.outstanding_worker_advance_received, Decimal("0.00")
        )

    def test_recovery_is_capped_by_the_remainder(self):
        self._write_off(
            operation=self.advance, amount=Decimal("700.00"), reason="Worker left"
        )

        with self.assertRaises(ValidationError):
            self.advance.create_repayment_transaction(
                amount=Decimal("400.00"), officer=self.officer, date=date.today()
            )

        self.advance.create_repayment_transaction(
            amount=Decimal("300.00"), officer=self.officer, date=date.today()
        )
        self.advance.refresh_from_db()
        self.assertTrue(self.advance.is_fully_repayed)

    def test_reversing_the_write_off_restores_the_period_asset(self):
        settlement = self._write_off(
            operation=self.advance, amount=Decimal("1000.00"), reason="Worker left"
        )
        period = self.project.financial_periods.get(end_date__isnull=True)
        self.assertEqual(period.outstanding_worker_advance_paid, Decimal("0.00"))

        settlement.reverse(officer=self.officer, reason="Advance recovered")

        self.assertEqual(
            period.outstanding_worker_advance_paid, Decimal("1000.00")
        )
        worker_period = self.worker.financial_periods.get(end_date__isnull=True)
        self.assertEqual(
            worker_period.outstanding_worker_advance_received, Decimal("1000.00")
        )

    def test_partial_write_off_is_a_cost_for_the_project(self):
        before = self.project.profit_loss()
        self._write_off(
            operation=self.advance, amount=Decimal("250.00"), reason="Worker left"
        )

        # An advance produces no income; the write-off is a realized 250 loss.
        self.assertEqual(self.project.profit_loss(), before - Decimal("250.00"))


class LoanWriteOffDerivationsTest(SettlementTestBase):
    """Loan forgiveness: the receivable/period asset disappear; repayment caps."""

    amount = Decimal("1000.00")

    def setUp(self):
        super().setUp()
        self.debtor = Entity.create(EntityType.PERSON, name="Debtor Person")
        self.loan = make_disbursed_loan(
            self.project, self.debtor, self.officer, self.amount
        )

    def _forgive(self, amount):
        return self._write_off(
            operation=self.loan, amount=amount, reason="Debtor defaulted"
        )

    def test_write_off_clears_obligations_and_period_metrics(self):
        self._forgive(Decimal("800.00"))

        # Debtor owes only the unforgiven 200.
        self.assertEqual(self.debtor.payables, Decimal("200.0000"))
        # Project: sale receivable 1000 (shared fixture) + loan remainder 200.
        self.assertEqual(self.project.receivables, Decimal("1200.0000"))

        project_period = self.project.financial_periods.get(end_date__isnull=True)
        self.assertEqual(
            project_period.outstanding_loan_credited, Decimal("200.00")
        )
        debtor_period = self.debtor.financial_periods.get(end_date__isnull=True)
        self.assertEqual(debtor_period.outstanding_loan_received, Decimal("200.00"))

    def test_forgiveness_is_a_cost_line_for_the_project_creditor(self):
        before = self.project.profit_loss()
        self._forgive(Decimal("800.00"))

        self.assertEqual(self.project.profit_loss(), before - Decimal("800.00"))
        period = self.project.financial_periods.get(end_date__isnull=True)
        statement = reporting.income_statement(period)
        self.assertEqual(
            statement["costs"][TransactionType.LOAN_BAD_DEBT_WRITE_OFF],
            Decimal("800.00"),
        )

    def test_repayment_is_capped_by_the_unforgiven_remainder(self):
        self._forgive(Decimal("700.00"))

        with self.assertRaises(ValidationError):
            self.loan.create_repayment_transaction(
                amount=Decimal("400.00"), officer=self.officer, date=date.today()
            )

        self.loan.create_repayment_transaction(
            amount=Decimal("300.00"), officer=self.officer, date=date.today()
        )
        self.loan.refresh_from_db()
        self.assertTrue(self.loan.is_fully_repayed)
        self.assertEqual(self.loan.amount_remaining_to_repay, Decimal("0.00"))

    def test_loan_reverse_blocked_until_the_write_off_is_reversed(self):
        self._forgive(Decimal("800.00"))

        with self.assertRaises(ValidationError):
            self.loan.reverse(officer=self.officer)

    def test_reversing_the_forgiveness_restores_the_obligation(self):
        before = self.project.profit_loss()
        settlement = self._forgive(Decimal("800.00"))

        settlement.reverse(officer=self.officer, reason="Debt recovered")

        self.loan.refresh_from_db()
        self.assertEqual(self.loan.written_off_amount, Decimal("0.00"))
        self.assertEqual(self.loan.amount_remaining_to_repay, Decimal("1000.00"))
        self.assertEqual(self.debtor.payables, Decimal("1000.0000"))
        self.assertEqual(self.project.receivables, Decimal("2000.0000"))
        self.assertEqual(self.project.profit_loss(), before)

        project_period = self.project.financial_periods.get(end_date__isnull=True)
        self.assertEqual(
            project_period.outstanding_loan_credited, Decimal("1000.00")
        )
