from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CashInjectionOperation,
    InternalTransferOperation,
)
from apps.app_operation.tests.base import assert_tx_types
from apps.app_transaction.transaction_type import TransactionType
from apps.app_base.dates import as_business_date

User = get_user_model()


def _make_officer(username="officer"):
    return User.objects.create_user(
        username=username, password="testpass", is_staff=True
    )


def _make_internal_person(name):
    person = Entity.create(EntityType.PERSON, name=name, is_internal=True)
    return person


def _inject(world_entity, dest_entity, amount, officer):
    CashInjectionOperation(
        source=world_entity,
        destination=dest_entity,
        amount=amount,
        operation_type=OperationType.CASH_INJECTION,
        date=date.today(),
        description="Seed balance",
        officer=officer,
    ).save()


class InternalTransferCreateTest(TestCase):
    def setUp(self):
        self.world_entity = Entity.create(EntityType.WORLD)
        self.officer = _make_officer()
        self.source_entity = _make_internal_person("Source Person")
        self.dest_entity = _make_internal_person("Destination Person")

        # Seed source fund so it has sufficient balance for most tests
        _inject(self.world_entity, self.source_entity, Decimal("2000.00"), self.officer)

    def _make_op(self, **kwargs):
        defaults = dict(
            source=self.source_entity,
            destination=self.dest_entity,
            amount=Decimal("500.00"),
            operation_type=OperationType.INTERNAL_TRANSFER,
            date=date.today(),
            description="Test internal transfer",
            officer=self.officer,
        )
        defaults.update(kwargs)
        return InternalTransferOperation(**defaults)

    # ------------------------------------------------------------------
    # Happy path
    # ------------------------------------------------------------------

    def test_creates_issuance_and_payment_transactions(self):
        op = self._make_op()
        op.save()

        self.assertIsNotNone(op.pk)
        assert_tx_types(
            self,
            op,
            {
                TransactionType.INTERNAL_TRANSFER_ISSUANCE: 1,
                TransactionType.INTERNAL_TRANSFER_PAYMENT: 1,
            },
        )

    def test_transaction_funds_are_correct(self):
        op = self._make_op()
        op.save()

        for tx in op.get_all_transactions():
            self.assertEqual(tx.source, self.source_entity)
            self.assertEqual(tx.target, self.dest_entity)

    def test_transaction_amounts_equal_operation_amount(self):
        # SC3 — both the issuance and the payment transaction carry the
        # exact operation amount (no rounding drift, no divergence).
        op = self._make_op(amount=Decimal("500.00"))
        op.save()

        for tx in op.get_all_transactions():
            self.assertEqual(tx.amount, op.amount)

    def test_is_fully_settled_immediately(self):
        op = self._make_op(amount=Decimal("500.00"))
        op.save()

        self.assertEqual(op.amount_settled, Decimal("500.00"))
        self.assertTrue(op.is_fully_settled)
        self.assertEqual(op.amount_remaining_to_settle, Decimal("0.00"))

    def test_source_balance_decreases_after_transfer(self):
        balance_before = self.source_entity.balance

        op = self._make_op(amount=Decimal("300.00"))
        op.save()

        self.source_entity.refresh_from_db()
        self.assertEqual(
            self.source_entity.balance, balance_before - Decimal("300.00")
        )

    def test_destination_balance_increases_after_transfer(self):
        balance_before = self.dest_entity.balance

        op = self._make_op(amount=Decimal("300.00"))
        op.save()

        self.dest_entity.refresh_from_db()
        self.assertEqual(
            self.dest_entity.balance, balance_before + Decimal("300.00")
        )

    # ------------------------------------------------------------------
    # Source validation
    # ------------------------------------------------------------------

    def test_non_internal_source_raises_validation_error(self):
        external = Entity.create(EntityType.PERSON, name="External Person")
        op = self._make_op(source=external)
        with self.assertRaises(ValidationError):
            op.save()

    def test_system_entity_as_source_raises_validation_error(self):
        system_entity = Entity.create(EntityType.SYSTEM)
        op = self._make_op(source=system_entity)
        with self.assertRaises(ValidationError):
            op.save()

    def test_world_entity_as_source_raises_validation_error(self):
        op = self._make_op(source=self.world_entity)
        with self.assertRaises(ValidationError):
            op.save()

    def test_source_must_be_active(self):
        self.source_entity.active = False
        self.source_entity.save()

        op = self._make_op()
        with self.assertRaises(ValidationError):
            op.save()

    def test_source_fund_must_be_active(self):
        self.source_entity.active = False
        self.source_entity.save()

        op = self._make_op()
        with self.assertRaises(ValidationError):
            op.save()

    def test_source_insufficient_balance_raises_validation_error(self):
        op = self._make_op(amount=Decimal("9999.00"))  # exceeds 2000 seeded
        with self.assertRaises(ValidationError):
            op.save()

    # ------------------------------------------------------------------
    # Destination validation
    # ------------------------------------------------------------------

    def test_non_internal_destination_raises_validation_error(self):
        external = Entity.create(
            EntityType.PERSON, is_internal=False, name="External Dest"
        )
        op = self._make_op(destination=external)
        with self.assertRaises(ValidationError):
            op.save()

    def test_system_entity_as_destination_raises_validation_error(self):
        system_entity = Entity.create(EntityType.SYSTEM)
        op = self._make_op(destination=system_entity)
        with self.assertRaises(ValidationError):
            op.save()

    def test_world_entity_as_destination_raises_validation_error(self):
        op = self._make_op(destination=self.world_entity)
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_must_be_active(self):
        self.dest_entity.active = False
        self.dest_entity.save()

        op = self._make_op()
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
        op = self._make_op(amount=Decimal("-100.00"))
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

    def test_source_is_immutable(self):
        op = self._make_op()
        op.save()

        other = _make_internal_person("Other Source")
        _inject(self.world_entity, other, Decimal("1000.00"), self.officer)
        op.source = other
        with self.assertRaises(ValidationError):
            op.save()

    def test_destination_is_immutable(self):
        op = self._make_op()
        op.save()

        other = _make_internal_person("Other Dest")
        op.destination = other
        with self.assertRaises(ValidationError):
            op.save()

    def test_amount_is_immutable(self):
        op = self._make_op()
        op.save()

        op.amount = Decimal("9999.00")
        with self.assertRaises(ValidationError):
            op.save()

    # ------------------------------------------------------------------
    # Metadata edits after creation
    # ------------------------------------------------------------------

    def test_metadata_edit_succeeds_after_source_fund_is_drained(self):
        """Editing description must not re-run the create-time balance check.

        Transferring the whole source balance leaves the source fund at zero,
        which used to make ``save()`` fail on a metadata-only change.
        """
        op = self._make_op(amount=Decimal("2000.00"))
        op.save()

        self.source_entity.refresh_from_db()
        self.assertEqual(self.source_entity.balance, Decimal("0.00"))

        op.update_metadata(description="edited after drain", date=date.today())

        op.refresh_from_db()
        self.assertEqual(op.description, "edited after drain")
        self.assertEqual(as_business_date(op.date), date.today())
        # Metadata edits never move money.
        self.source_entity.refresh_from_db()
        self.assertEqual(self.source_entity.balance, Decimal("0.00"))

    # ------------------------------------------------------------------
    # One-shot constraint
    # ------------------------------------------------------------------

    def test_one_shot_prevents_second_payment(self):
        op = self._make_op()
        op.save()

        with self.assertRaises(ValidationError):
            op.create_payment_transaction(
                amount=op.amount,
                officer=self.officer,
                date=date.today(),
            )

    # ------------------------------------------------------------------
    # check_balance_on_payment
    # ------------------------------------------------------------------

    def test_check_balance_on_payment_is_disabled(self):
        """Balance is enforced by clean() at creation; no per-payment gate needed."""
        self.assertFalse(InternalTransferOperation.check_balance_on_payment)
