from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CapitalValuationOperation,
    SaleOperation,
    CashInjectionOperation,
)
from apps.app_operation.tests.base import assert_tx_types
from apps.app_transaction.transaction_type import TransactionType
from apps.app_operation.tests.helpers import (
    _inject_project,
    _make_client_entity,
    _make_client_stakeholder,
    _make_officer,
    _make_person_entity,
    _make_project_entity,
    _seed_client_fund,
    setup_sale_world,
)


User = get_user_model()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# SaleCreateTest
# ---------------------------------------------------------------------------


class SaleCreateTest(TestCase):
    """
    Tests for sale operation creation: validation, issuance transaction, and
    fund behaviour.

    On save, only a SALE_ISSUANCE transaction is created (receivable record).
    SALE_ISSUANCE is a non-cash transaction — it does NOT affect fund balances.
    Cash movement only happens later via create_payment_transaction() (collection).
    """

    def setUp(self):
        setup_sale_world(self, project_name="Test Farm Project")

    def _make_op(self, **kwargs):
        defaults = dict(
            source=self.client_entity,
            destination=self.project_entity,
            amount=Decimal("1000.00"),
            operation_type=OperationType.SALE,
            date=date.today(),
            description="Test sale",
            officer=self.officer,
        )
        defaults.update(kwargs)
        return SaleOperation(**defaults)

    # ------------------------------------------------------------------
    # Happy path — issuance only on creation
    # ------------------------------------------------------------------

    def test_save_creates_exactly_one_issuance_transaction(self):
        op = self._make_op()
        op.save()

        assert_tx_types(self, op, {TransactionType.SALE_ISSUANCE: 1})

    def test_no_collection_transaction_created_on_save(self):
        op = self._make_op()
        op.save()

        assert_tx_types(self, op, {TransactionType.SALE_ISSUANCE: 1})

    def test_issuance_transaction_direction_is_client_to_project(self):
        op = self._make_op()
        op.save()

        tx = op.get_all_transactions().get(type=TransactionType.SALE_ISSUANCE)
        self.assertEqual(tx.source, self.client_entity)
        self.assertEqual(tx.target, self.project_entity)

    def test_issuance_transaction_amount_matches_operation(self):
        op = self._make_op(amount=Decimal("750.00"))
        op.save()

        tx = op.get_all_transactions().get(type=TransactionType.SALE_ISSUANCE)
        self.assertEqual(tx.amount, Decimal("750.00"))

    def test_project_fund_balance_unchanged_after_save(self):
        """SALE_ISSUANCE is non-cash; it does not affect fund balances."""
        balance_before = self.project_entity.balance

        op = self._make_op(amount=Decimal("800.00"))
        op.save()

        self.project_entity.refresh_from_db()
        self.assertEqual(self.project_entity.balance, balance_before)

    def test_client_fund_balance_unchanged_after_save(self):
        """SALE_ISSUANCE is non-cash; it does not affect fund balances."""
        balance_before = self.client_entity.balance

        op = self._make_op(amount=Decimal("800.00"))
        op.save()

        self.client_entity.refresh_from_db()
        self.assertEqual(self.client_entity.balance, balance_before)

    def test_amount_remaining_to_settle_equals_full_amount_after_creation(self):
        op = self._make_op(amount=Decimal("1200.00"))
        op.save()

        self.assertEqual(op.amount_remaining_to_settle, Decimal("1200.00"))

    def test_is_not_fully_settled_after_creation(self):
        op = self._make_op()
        op.save()

        self.assertFalse(op.is_fully_settled)

    # ------------------------------------------------------------------
    # SE4 — payables / receivables at creation
    # ------------------------------------------------------------------

    def test_create_project_receivables_increase(self):
        """SALE_ISSUANCE makes the project owed by the client."""
        op = self._make_op(amount=Decimal("1000.00"))
        op.save()

        self.assertEqual(self.project_entity.receivables, Decimal("1000.00"))

    def test_create_client_payables_increase(self):
        """SALE_ISSUANCE makes the client owe the project."""
        op = self._make_op(amount=Decimal("1000.00"))
        op.save()

        self.assertEqual(self.client_entity.payables, Decimal("1000.00"))

    def test_create_project_payables_unchanged(self):
        op = self._make_op()
        op.save()

        self.assertEqual(self.project_entity.payables, Decimal("0.00"))

    def test_create_client_receivables_unchanged(self):
        op = self._make_op()
        op.save()

        self.assertEqual(self.client_entity.receivables, Decimal("0.00"))

    # ------------------------------------------------------------------
    # Source validation — must be a client entity
    # ------------------------------------------------------------------

    def test_source_must_be_a_client_entity(self):
        non_client = _make_person_entity("Not A Client")
        op = self._make_op(source=non_client)
        with self.assertRaises(ValidationError):
            op.save()

    def test_source_project_entity_raises_validation_error(self):
        other_project = _make_project_entity("Some Project")
        op = self._make_op(source=other_project)
        with self.assertRaises(ValidationError):
            op.save()

    def test_source_must_be_active(self):
        self.client_entity.active = False
        self.client_entity.save()

        op = self._make_op()
        with self.assertRaises(ValidationError):
            op.save()

    def test_source_fund_must_be_active(self):
        self.client_entity.active = False
        self.client_entity.save()

        op = self._make_op()
        with self.assertRaises(ValidationError):
            op.save()

    # ------------------------------------------------------------------
    # Destination validation — must be a project entity
    # ------------------------------------------------------------------

    def test_destination_must_be_a_project_entity(self):
        non_project = _make_person_entity("Not A Project")
        op = self._make_op(destination=non_project)
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_must_be_active_stakeholder_project(self):
        unregistered_project = _make_project_entity("Unregistered Project")
        # is a project but no Stakeholder relationship with this client
        op = self._make_op(destination=unregistered_project)
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_with_inactive_stakeholder_raises_validation_error(self):
        inactive_project = _make_project_entity("Inactive Relationship Project")
        _make_client_stakeholder(inactive_project, self.client_entity, active=False)

        op = self._make_op(destination=inactive_project)
        with self.assertRaises(ValidationError):
            op.save()

    # ------------------------------------------------------------------
    # Amount validation
    # ------------------------------------------------------------------

    def test_amount_zero_raises_validation_error(self):
        op = self._make_op(amount=Decimal("0.00"))
        with self.assertRaises(ValidationError):
            op.save()

    def test_amount_negative_raises_validation_error(self):
        op = self._make_op(amount=Decimal("-500.00"))
        with self.assertRaises(ValidationError):
            op.save()

    # ------------------------------------------------------------------
    # Officer validation
    # ------------------------------------------------------------------

    def test_officer_user_must_be_staff(self):
        non_staff_user = User.objects.create_user(
            username="non_staff", password="testpass", is_staff=False
        )
        op = self._make_op(officer=non_staff_user)
        with self.assertRaises(ValidationError):
            op.save()

    def test_officer_must_be_active(self):
        self.officer.is_active = False
        self.officer.save()

        op = self._make_op()
        with self.assertRaises(ValidationError):
            op.save()

    # ------------------------------------------------------------------
    # Immutability
    # ------------------------------------------------------------------

    def test_source_is_immutable_after_save(self):
        op = self._make_op()
        op.save()

        other_client = _make_client_entity("Other Client")
        _make_client_stakeholder(self.project_entity, other_client)
        op.source = other_client
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_is_immutable_after_save(self):
        op = self._make_op()
        op.save()

        other_project = _make_project_entity("Other Project")
        _make_client_stakeholder(other_project, self.client_entity)
        op.destination = other_project
        with self.assertRaises(ValidationError):
            op.save()

    def test_amount_is_immutable_after_save(self):
        op = self._make_op()
        op.save()

        op.amount = Decimal("9999.00")
        with self.assertRaises(ValidationError):
            op.save()


# ---------------------------------------------------------------------------
# SaleCollectionTest
# ---------------------------------------------------------------------------
