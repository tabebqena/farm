"""Focused tests for the individual transaction-reversal policy."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import Client, SimpleTestCase
from django.urls import reverse

from apps.app_adjustment.models import Adjustment, AdjustmentType
from apps.app_entity.models import Entity, EntityType, StakeholderRole
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CashInjectionOperation,
    ExpenseOperation,
    LoanOperation,
    PurchaseOperation,
    SaleOperation,
)
from apps.app_operation.tests.base import (
    BaseOperationTestCase,
    make_person,
    make_stakeholder,
    make_worker,
    make_worker_advance,
)
from apps.app_settlement.models import ObligationSettlement, SettlementKind
from apps.app_transaction.models import Transaction
from apps.app_transaction.reversal_policy import (
    is_individually_reversible,
    transaction_reversal_block,
)
from apps.app_transaction.transaction_type import TransactionType


class PolicyClassificationTests(SimpleTestCase):
    """Policy ordering and default-deny rules, without database fixtures."""

    def _tx(self, tx_type, document=None, *, reversed_=False, reversal=False):
        return SimpleNamespace(
            type=tx_type,
            document=document,
            is_reversed=reversed_,
            is_reversal=reversal,
        )

    def _operation(self, implicit=(), *, reversed_=False):
        return SimpleNamespace(
            _implicit_reversable_transaction_types=implicit,
            is_reversed=reversed_,
        )

    def test_state_guards_come_first(self):
        block = transaction_reversal_block(
            self._tx(TransactionType.SALE_COLLECTION, reversed_=True)
        )
        self.assertEqual(block.code, "already_reversed")

        block = transaction_reversal_block(
            self._tx(TransactionType.SALE_COLLECTION, reversal=True)
        )
        self.assertEqual(block.code, "is_reversal")

    def test_adjustment_type_is_blocked_before_parent_resolution(self):
        op = self._operation()
        doc = SimpleNamespace(operation=op)
        tx = self._tx(TransactionType.PURCHASE_ADJUSTMENT_INCREASE, doc)

        block = transaction_reversal_block(tx)

        self.assertEqual(block.code, "adjustment_owned")
        self.assertIn("adjustment", block.message.lower())

    def test_write_off_type_is_blocked_before_parent_resolution(self):
        op = self._operation()
        doc = SimpleNamespace(operation=op)
        tx = self._tx(TransactionType.SALE_BAD_DEBT_WRITE_OFF, doc)

        block = transaction_reversal_block(tx)

        self.assertEqual(block.code, "write_off_owned")

    def test_issuance_locked_while_operation_live(self):
        op = self._operation()
        tx = self._tx(
            TransactionType.LOAN_ISSUANCE,
            SimpleNamespace(operation=op),
        )

        block = transaction_reversal_block(tx)

        self.assertEqual(block.code, "operation_creation_locked")

    def test_creation_event_allowed_when_operation_already_reversed(self):
        op = self._operation(reversed_=True)
        tx = self._tx(
            TransactionType.LOAN_ISSUANCE,
            SimpleNamespace(operation=op),
        )

        self.assertIsNone(transaction_reversal_block(tx))
        self.assertTrue(is_individually_reversible(tx))

    def test_world_purchase_payment_locked_by_implicit_type(self):
        op = self._operation(implicit=(TransactionType.PURCHASE_PAYMENT,))
        tx = self._tx(
            TransactionType.PURCHASE_PAYMENT,
            SimpleNamespace(operation=op),
        )

        block = transaction_reversal_block(tx)

        self.assertEqual(block.code, "operation_creation_locked")

    def test_worker_advance_repayment_allowed_when_parent_is_live(self):
        op = self._operation(
            implicit=(
                TransactionType.WORKER_ADVANCE_ISSUANCE,
                TransactionType.WORKER_ADVANCE_PAYMENT,
            )
        )
        tx = self._tx(
            TransactionType.WORKER_ADVANCE_REPAYMENT,
            SimpleNamespace(operation=op),
        )

        self.assertIsNone(transaction_reversal_block(tx))

    def test_unknown_type_defaults_to_deny(self):
        block = transaction_reversal_block(self._tx("UNKNOWN_LEGACY_TYPE"))

        self.assertEqual(block.code, "not_individually_reversible")


class ReversalPolicyOperationTests(BaseOperationTestCase):
    """Model-level enforcement against real operations and transactions."""

    def _loan(self, amount=Decimal("500.00")):
        borrower = make_person("Loan Borrower")
        op = LoanOperation(
            source=self.project,
            destination=borrower,
            amount=amount,
            operation_type=OperationType.LOAN,
            date=date.today(),
            description="Policy test loan",
            officer=self.officer,
        )
        op.save()
        return op, borrower

    def _worker_advance(self, amount=Decimal("500.00")):
        worker = make_worker(self.project, "Policy Worker")
        return make_worker_advance(
            self.project, worker, self.officer, amount
        ), worker

    def test_normal_issuance_blocked_but_operation_reversal_succeeds(self):
        loan, _ = self._loan()
        issuance = loan.get_all_transactions().get(
            type=TransactionType.LOAN_ISSUANCE
        )

        exact = transaction_reversal_block(issuance)
        self.assertEqual(exact.code, "operation_creation_locked")
        with self.assertRaises(ValidationError):
            issuance.reverse(self.officer, reason="individual attempt")

        loan.reverse(officer=self.officer)
        issuance.refresh_from_db()
        self.assertTrue(issuance.is_reversed)

    def test_one_shot_issuance_and_payment_blocked_operation_reversal_succeeds(self):
        person = make_person("Cash Receiver")
        op = CashInjectionOperation(
            source=self.world,
            destination=person,
            amount=Decimal("100.00"),
            operation_type=OperationType.CASH_INJECTION,
            date=date.today(),
            description="Policy one-shot",
            officer=self.officer,
        )
        op.save()
        txs = list(op.get_all_transactions())
        self.assertEqual(len(txs), 2)
        for tx in txs:
            self.assertEqual(
                transaction_reversal_block(tx).code, "operation_creation_locked"
            )
            with self.assertRaises(ValidationError):
                tx.reverse(self.officer, reason="individual attempt")

        op.reverse(officer=self.officer)
        for tx in txs:
            tx.refresh_from_db()
            self.assertTrue(tx.is_reversed)

    def test_world_purchase_payment_blocked_individually(self):
        op = PurchaseOperation(
            source=self.project,
            destination=self.world,
            amount=Decimal("100.00"),
            operation_type=OperationType.PURCHASE,
            date=date.today(),
            description="World purchase",
            officer=self.officer,
        )
        op.save()
        op.process_payment(
            amount_paid=Decimal("100.00"),
            officer=self.officer,
            date=date.today(),
        )
        payment = op.get_all_transactions().get(
            type=TransactionType.PURCHASE_PAYMENT
        )

        self.assertEqual(
            transaction_reversal_block(payment).code,
            "operation_creation_locked",
        )

    def test_normal_purchase_payment_allowed_individually(self):
        vendor = Entity.create(
            EntityType.PROJECT, name="Normal Vendor", is_vendor=True
        )
        make_stakeholder(self.project, vendor, role=StakeholderRole.VENDOR)
        op = PurchaseOperation(
            source=self.project,
            destination=vendor,
            amount=Decimal("100.00"),
            operation_type=OperationType.PURCHASE,
            date=date.today(),
            description="Vendor purchase",
            officer=self.officer,
        )
        op.save()
        op.process_payment(
            amount_paid=Decimal("100.00"),
            officer=self.officer,
            date=date.today(),
        )
        payment = op.get_all_transactions().get(
            type=TransactionType.PURCHASE_PAYMENT
        )

        self.assertIsNone(transaction_reversal_block(payment))
        reversal = payment.reverse(self.officer, reason="paid twice")
        self.assertTrue(reversal.is_reversal)

    def test_sale_collection_allowed_individually(self):
        client = Entity.create(
            EntityType.PERSON, name="Sale Client", is_client=True
        )
        make_stakeholder(self.project, client, role=StakeholderRole.CLIENT)
        op = SaleOperation(
            source=client,
            destination=self.project,
            amount=Decimal("100.00"),
            operation_type=OperationType.SALE,
            date=date.today(),
            description="Credit sale",
            officer=self.officer,
        )
        op.save()
        op.create_payment_transaction(
            amount=Decimal("100.00"),
            officer=self.officer,
            date=date.today(),
        )
        collection = op.get_all_transactions().get(
            type=TransactionType.SALE_COLLECTION
        )

        self.assertIsNone(transaction_reversal_block(collection))
        collection.reverse(self.officer, reason="collected in error")

    def test_expense_payment_allowed_individually(self):
        from apps.app_entity.models.category import FinancialCategory

        category, _ = FinancialCategory.objects.get_or_create(
            name="Policy Test Category", aspect="Policy Test"
        )
        op = ExpenseOperation(
            source=self.project,
            destination=self.world,
            amount=Decimal("100.00"),
            operation_type=OperationType.EXPENSE,
            date=date.today(),
            description="Expense",
            officer=self.officer,
            category=category,
        )
        op.save()
        op.create_payment_transaction(
            amount=Decimal("100.00"),
            officer=self.officer,
            date=date.today(),
        )
        payment = op.get_all_transactions().get(
            type=TransactionType.EXPENSE_PAYMENT
        )

        self.assertIsNone(transaction_reversal_block(payment))
        payment.reverse(self.officer, reason="paid in error")

    def test_loan_payment_and_repayment_allowed_issuance_blocked(self):
        op, borrower = self._loan()
        op.create_payment_transaction(
            amount=Decimal("500.00"),
            officer=self.officer,
            date=date.today(),
        )
        op.create_repayment_transaction(
            amount=Decimal("100.00"),
            officer=self.officer,
            date=date.today(),
        )
        issuance = op.get_all_transactions().get(
            type=TransactionType.LOAN_ISSUANCE
        )
        payment = op.get_all_transactions().get(type=TransactionType.LOAN_PAYMENT)
        repayment = op.get_all_transactions().get(
            type=TransactionType.LOAN_REPAYMENT
        )

        self.assertEqual(
            transaction_reversal_block(issuance).code,
            "operation_creation_locked",
        )
        self.assertIsNone(transaction_reversal_block(payment))
        self.assertIsNone(transaction_reversal_block(repayment))
        payment.reverse(self.officer, reason="disbursed in error")
        repayment.reverse(self.officer, reason="repaid in error")

    def test_worker_advance_repayment_allowed_but_creation_pair_locked(self):
        op, _worker = self._worker_advance()
        op.create_repayment_transaction(
            amount=Decimal("100.00"),
            officer=self.officer,
            date=date.today(),
        )
        issuance = op.get_all_transactions().get(
            type=TransactionType.WORKER_ADVANCE_ISSUANCE
        )
        payment = op.get_all_transactions().get(
            type=TransactionType.WORKER_ADVANCE_PAYMENT
        )
        repayment = op.get_all_transactions().get(
            type=TransactionType.WORKER_ADVANCE_REPAYMENT
        )

        for tx in (issuance, payment):
            self.assertEqual(
                transaction_reversal_block(tx).code,
                "operation_creation_locked",
            )
        self.assertIsNone(transaction_reversal_block(repayment))
        repayment.reverse(self.officer, reason="repayment entered twice")

        op.reverse(officer=self.officer)
        issuance.refresh_from_db()
        payment.refresh_from_db()
        self.assertTrue(issuance.is_reversed)
        self.assertTrue(payment.is_reversed)

    def test_adjustment_transaction_blocked_but_adjustment_reversal_succeeds(self):
        vendor = Entity.create(
            EntityType.PROJECT, name="Adjustment Vendor", is_vendor=True
        )
        make_stakeholder(self.project, vendor, role=StakeholderRole.VENDOR)
        purchase = PurchaseOperation(
            source=self.project,
            destination=vendor,
            amount=Decimal("1000.00"),
            operation_type=OperationType.PURCHASE,
            date=date.today(),
            description="Purchase for adjustment",
            officer=self.officer,
        )
        purchase.save()
        adjustment = Adjustment(
            operation=purchase,
            type=AdjustmentType.PURCHASE_RETURN,
            amount=Decimal("100.00"),
            reason="returned goods",
            date=date.today(),
            officer=self.officer,
        )
        adjustment.save()
        adjustment_tx = adjustment.get_all_transactions().get()

        self.assertEqual(
            transaction_reversal_block(adjustment_tx).code, "adjustment_owned"
        )
        with self.assertRaises(ValidationError):
            adjustment_tx.reverse(self.officer, reason="individual attempt")

        adjustment.reverse(officer=self.officer)
        adjustment_tx.refresh_from_db()
        self.assertTrue(adjustment_tx.is_reversed)

    def test_write_off_transaction_blocked_but_settlement_reversal_succeeds(self):
        client = Entity.create(
            EntityType.PERSON, name="Writing Off Client", is_client=True
        )
        make_stakeholder(self.project, client, role=StakeholderRole.CLIENT)
        sale = SaleOperation(
            source=client,
            destination=self.project,
            amount=Decimal("500.00"),
            operation_type=OperationType.SALE,
            date=date.today(),
            description="Unpaid sale",
            officer=self.officer,
        )
        sale.save()
        settlement = ObligationSettlement(
            operation=sale,
            kind=SettlementKind.SALE_BAD_DEBT_WRITE_OFF,
            amount=Decimal("500.00"),
            reason="defaulted",
            date=date.today(),
            officer=self.officer,
        )
        settlement.save()
        write_off_tx = settlement.get_all_transactions().get()

        self.assertEqual(
            transaction_reversal_block(write_off_tx).code, "write_off_owned"
        )
        with self.assertRaises(ValidationError):
            write_off_tx.reverse(self.officer, reason="individual attempt")

        settlement.reverse(officer=self.officer, reason="debt recovered")
        write_off_tx.refresh_from_db()
        self.assertTrue(write_off_tx.is_reversed)

    def test_already_reversed_and_reversal_mirror_are_blocked(self):
        client = Entity.create(
            EntityType.PERSON, name="Mirror Client", is_client=True
        )
        make_stakeholder(self.project, client, role=StakeholderRole.CLIENT)
        op = SaleOperation(
            source=client,
            destination=self.project,
            amount=Decimal("100.00"),
            operation_type=OperationType.SALE,
            date=date.today(),
            description="Sale",
            officer=self.officer,
        )
        op.save()
        op.create_payment_transaction(
            amount=Decimal("100.00"),
            officer=self.officer,
            date=date.today(),
        )
        original = op.get_all_transactions().get(
            type=TransactionType.SALE_COLLECTION
        )
        mirror = original.reverse(self.officer, reason="test")

        self.assertEqual(
            transaction_reversal_block(original).code, "already_reversed"
        )
        self.assertEqual(
            transaction_reversal_block(mirror).code, "is_reversal"
        )
        with self.assertRaises(ValidationError):
            original.reverse(self.officer, reason="again")
        with self.assertRaises(ValidationError):
            mirror.reverse(self.officer, reason="mirror")


class ReversalPolicyViewTests(BaseOperationTestCase):
    """Transaction detail/reverse views delegate to the same policy."""

    def setUp(self):
        super().setUp()
        self.client = Client()
        self.client.force_login(self.officer)

    def _loan_with_payment(self):
        borrower = make_person("View Borrower")
        op = LoanOperation(
            source=self.project,
            destination=borrower,
            amount=Decimal("500.00"),
            operation_type=OperationType.LOAN,
            date=date.today(),
            description="View policy loan",
            officer=self.officer,
        )
        op.save()
        op.create_payment_transaction(
            amount=Decimal("500.00"),
            officer=self.officer,
            date=date.today(),
        )
        return op

    def test_blocked_detail_hides_reverse_and_shows_policy_message(self):
        op = self._loan_with_payment()
        issuance = op.get_all_transactions().get(
            type=TransactionType.LOAN_ISSUANCE
        )

        response = self.client.get(
            reverse("transaction_detail", kwargs={"transaction_pk": issuance.pk})
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_reverse"])
        self.assertEqual(
            response.context["reversal_block"].code,
            "operation_creation_locked",
        )
        self.assertContains(response, "Reverse the entire operation instead")

    def test_blocked_post_creates_no_reversal_row(self):
        op = self._loan_with_payment()
        issuance = op.get_all_transactions().get(
            type=TransactionType.LOAN_ISSUANCE
        )
        before = Transaction.objects.count()

        response = self.client.post(
            reverse("transaction_reverse_view", kwargs={"pk": issuance.pk}),
            {"reversal_reason": "try individual reversal"},
        )

        self.assertRedirects(
            response,
            reverse("transaction_detail", kwargs={"transaction_pk": issuance.pk}),
        )
        self.assertEqual(Transaction.objects.count(), before)
        issuance.refresh_from_db()
        self.assertFalse(issuance.is_reversed)

    def test_allowed_post_reverses_normally(self):
        op = self._loan_with_payment()
        payment = op.get_all_transactions().get(
            type=TransactionType.LOAN_PAYMENT
        )
        before = Transaction.objects.count()

        response = self.client.post(
            reverse("transaction_reverse_view", kwargs={"pk": payment.pk}),
            {"reversal_reason": "disbursed twice"},
        )

        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": op.pk}),
        )
        self.assertEqual(Transaction.objects.count(), before + 1)
        payment.refresh_from_db()
        self.assertTrue(payment.is_reversed)
