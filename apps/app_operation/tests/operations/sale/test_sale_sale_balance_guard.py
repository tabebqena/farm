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
from apps.app_transaction.transaction_type import TransactionType
from apps.app_operation.tests.helpers import (
    _inject_project,
    _make_client_entity,
    _make_client_stakeholder,
    _make_officer,
    _make_person_entity,
    _make_project_entity,
    _seed_client_fund,
    make_sale_op,
    setup_sale_world,
)


User = get_user_model()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# SaleCreateTest
# ---------------------------------------------------------------------------


class SaleBalanceGuardTest(TestCase):
    """
    Tests that check_balance_on_payment=True on SaleOperation is enforced
    for internal client funds and skipped for external client funds.

    The client fund balance is seeded below the sale amount so the
    over-collection guard never fires; only the fund-balance check matters.
    """

    def setUp(self):
        setup_sale_world(
            self,
            client_name="Low-Balance Client",
            client_fund=Decimal("200.00"),
        )
        self.op = make_sale_op(self.client_entity, self.project_entity, self.officer)

    def test_check_balance_on_payment_is_enabled(self):
        """Balance is checked before each collection transaction is created."""
        self.assertTrue(SaleOperation.check_balance_on_payment)

    def test_collection_allowed_when_external_client_fund_has_insufficient_balance(
        self,
    ):
        """An external client's fund is exempt from the balance check: collection
        is allowed even when the client fund balance is below the requested amount
        (external counterparties are not balance-checked)."""
        self.op.create_payment_transaction(
            amount=Decimal("600.00"),
            officer=self.officer,
            date=date.today(),
        )
        self.client_entity.refresh_from_db()
        self.assertEqual(self.client_entity.balance, Decimal("-400.00"))

    def test_collection_blocked_when_internal_client_fund_has_insufficient_balance(
        self,
    ):
        """An internal client's fund IS balance-checked: collection is rejected
        when the fund balance is below the requested payment amount."""
        self.client_entity.is_internal = True
        self.client_entity.save()
        with self.assertRaises(ValidationError):
            self.op.create_payment_transaction(
                amount=Decimal("600.00"),
                officer=self.officer,
                date=date.today(),
            )

    def test_collection_succeeds_when_amount_within_client_fund_balance(self):
        """Partial collection that fits within the available fund balance is allowed."""
        self.op.create_payment_transaction(
            amount=Decimal("150.00"),
            officer=self.officer,
            date=date.today(),
        )
        self.client_entity.refresh_from_db()
        self.assertEqual(self.client_entity.balance, Decimal("50.00"))
