"""GET request tests for app_operation views.

Tests that ensure authorized users can make GET requests to pages without errors.
"""

import datetime

from django.conf import settings
from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.tests.general import (
    make_operation,
    make_product_template,
    make_user,
)
from apps.app_operation.models.operation_type import OperationType
from apps.app_base.dates import as_business_date
from apps.app_operation.models.proxies import PurchaseOperation, SaleOperation


class OperationListViewTest(TestCase):
    """Test GET request to operation list view."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_ops", is_staff=True)
        self.person = Entity.create(
            EntityType.PERSON,
            name="Test Person",
            start_date=datetime.date(2020, 1, 1),
        )

    def test_authorized_user_can_load_operation_list(self):
        """Test that logged-in user can view operation list."""
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("operations", response.context)

    def test_operation_list_with_multiple_operations(self):
        """Test that operation list displays all operations."""
        from apps.app_operation.models.operation_type import OperationType
        from apps.app_operation.models.proxies import CashInjectionOperation
        from decimal import Decimal

        # Create some cash injection operations
        world = Entity.create(EntityType.WORLD)
        for _ in range(3):
            CashInjectionOperation.objects.create(
                source=world,
                destination=self.person,
                officer=self.officer,
                operation_type=OperationType.CASH_INJECTION,
                amount=Decimal("100.00"),
                date=__import__("datetime").date.today(),
            )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        operations = response.context["operations"]
        self.assertGreater(len(operations), 0)

    def test_operation_list_enriches_settlement_values_and_balance(self):
        """Operation list exposes balance, currency and user-friendly settlement data."""
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=__import__("datetime").date.today(),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertIn("balance", response.context)
        self.assertIn("currency", response.context)
        self.assertEqual(response.context["currency"], settings.CURRENCY_SYMBOL)
        self.assertEqual(response.context["balance"], Decimal("100.00"))

        item = response.context["operations"][0]
        for key in ("operation", "kind", "paid", "remaining", "total", "fully_settled", "percent"):
            self.assertIn(key, item)
        self.assertEqual(item["kind"], "one_shot")
        self.assertEqual(item["paid"], Decimal("100.00"))
        self.assertEqual(item["remaining"], Decimal("0.00"))
        self.assertEqual(item["total"], Decimal("100.00"))
        self.assertTrue(item["fully_settled"])
        self.assertEqual(item["percent"], 100)

    def test_operation_list_navigation_shows_entity_display_name(self):
        """Operation list navigation shows the real entity name instead of 'Entity'."""
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        related_titles = [v["title"] for v in response.context["related_views"]]
        self.assertIn("Test Person", related_titles)
        self.assertNotIn("Entity", related_titles)

    def test_operation_list_not_fully_repayed_after_repayment_reversed(self):
        """Reversing a full repayment must un-flag the loan as fully repaid in the list."""
        from decimal import Decimal
        import datetime

        from apps.app_operation.models.proxies import LoanOperation, CashInjectionOperation
        from apps.app_transaction.transaction_type import TransactionType

        world = Entity.create(EntityType.WORLD)
        creditor = Entity.create(EntityType.PERSON, name="List Creditor")
        for target in (creditor, self.person):
            CashInjectionOperation.objects.create(
                source=world,
                destination=target,
                officer=self.officer,
                operation_type=OperationType.CASH_INJECTION,
                amount=Decimal("5000.00"),
                date=datetime.date.today(),
            )
        loan = LoanOperation.objects.create(
            source=creditor,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("1000.00"),
            date=datetime.date.today(),
        )
        # Disburse the full amount so the repayment is backed by a LOAN_PAYMENT.
        loan.create_payment_transaction(
            amount=Decimal("1000.00"),
            officer=self.officer,
            date=datetime.date.today(),
        )
        loan.create_repayment_transaction(
            amount=Decimal("1000.00"),
            officer=self.officer,
            date=datetime.date.today(),
        )
        self.assertTrue(loan.is_fully_repayed)

        repayment = loan.get_all_transactions().get(
            type=TransactionType.LOAN_REPAYMENT, reversal_of__isnull=True
        )
        repayment.reverse(officer=self.officer)

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        loan_item = next(
            item
            for item in response.context["operations"]
            if item["operation"].pk == loan.pk
        )
        self.assertEqual(loan_item["kind"], "repayed")
        self.assertFalse(loan_item["fully_settled"])
        self.assertEqual(loan_item["paid"], Decimal("0.00"))
        self.assertEqual(loan_item["remaining"], Decimal("1000.00"))

    @staticmethod
    def _badge_is_checked(response, value):
        """Return whether the type badge input for *value* renders checked."""
        after_value = response.content.decode().split(
            f'value="{value}"', 1
        )[1].split(">", 1)[0]
        return "checked" in after_value

    def test_operation_list_hides_consumption_by_default(self):
        """Consumption rows are hidden until the type filter asks for them."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import ConsumptionOperation

        system = Entity.create(EntityType.SYSTEM)
        vendor = Entity.create(
            EntityType.PERSON,
            name="Consumption Vendor",
            is_vendor=True,
            start_date=datetime.date(2020, 1, 1),
        )
        project = Entity.create(
            EntityType.PROJECT,
            name="Consumption Farm",
            start_date=datetime.date(2020, 1, 1),
        )
        Stakeholder.objects.create(
            parent=project,
            target=vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        purchase = PurchaseOperation.objects.create(
            source=project,
            destination=vendor,
            officer=self.officer,
            operation_type=OperationType.PURCHASE,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )
        consumption = ConsumptionOperation.objects.create(
            source=project,
            destination=system,
            officer=self.officer,
            operation_type=OperationType.CONSUMPTION,
            amount=Decimal("25.00"),
            date=datetime.date.today(),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": project.pk})

        default_response = self.client.get(url)
        self.assertEqual(default_response.status_code, 200)
        default_pks = {
            item["operation"].pk for item in default_response.context["operations"]
        }
        self.assertEqual(default_pks, {purchase.pk})
        # Badges are on by default, except consumption, which stays selectable.
        self.assertEqual(
            set(default_response.context["filters"]["types"]),
            {OperationType.PURCHASE},
        )
        self.assertFalse(default_response.context["filters"]["types_provided"])
        self.assertTrue(self._badge_is_checked(default_response, "PURCHASE"))
        self.assertFalse(self._badge_is_checked(default_response, "CONSUMPTION"))

        selected_response = self.client.get(
            url, {"types": OperationType.CONSUMPTION}
        )
        self.assertEqual(selected_response.status_code, 200)
        selected_pks = {
            item["operation"].pk for item in selected_response.context["operations"]
        }
        self.assertEqual(selected_pks, {consumption.pk})
        self.assertTrue(self._badge_is_checked(selected_response, "CONSUMPTION"))
        self.assertFalse(self._badge_is_checked(selected_response, "PURCHASE"))

        all_off_response = self.client.get(url, {"types_filter": "1"})
        self.assertEqual(all_off_response.status_code, 200)
        self.assertEqual(all_off_response.context["operations"], [])
        self.assertContains(all_off_response, "No operations found for this person.")

    def test_operation_list_hides_reversed_and_reversal_by_default(self):
        """Reversed originals and reversal rows are hidden unless requested."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        active_op = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )
        reversed_op = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("50.00"),
            date=datetime.date.today(),
        )
        reversal = reversed_op.reverse(officer=self.officer)

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})

        default_response = self.client.get(url)
        self.assertEqual(default_response.status_code, 200)
        self.assertEqual(
            {item["operation"].pk for item in default_response.context["operations"]},
            {active_op.pk},
        )
        self.assertFalse(default_response.context["filters"]["show_reversed"])
        self.assertContains(default_response, 'name="show_reversed"')
        self.assertNotContains(default_response, 'name="show_reversed" value="1" checked')

        included_response = self.client.get(url, {"show_reversed": "1"})
        self.assertEqual(included_response.status_code, 200)
        self.assertEqual(
            {item["operation"].pk for item in included_response.context["operations"]},
            {active_op.pk, reversed_op.pk, reversal.pk},
        )
        self.assertTrue(included_response.context["filters"]["show_reversed"])
        self.assertContains(
            included_response, 'name="show_reversed" value="1" checked'
        )

    def test_operation_list_filters_by_date_range(self):
        """The list only shows operations inside the requested date range."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        old_op = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date(2024, 1, 15),
        )
        new_op = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date(2024, 6, 10),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url, {"date_from": "2024-06-01", "date_to": "2024-06-30"})

        self.assertEqual(response.status_code, 200)
        listed_pks = [item["operation"].pk for item in response.context["operations"]]
        self.assertIn(new_op.pk, listed_pks)
        self.assertNotIn(old_op.pk, listed_pks)

    def test_operation_list_filters_by_multiple_operation_types(self):
        """The list accepts multiple selected operation types."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import (
            CashInjectionOperation,
            LoanOperation,
        )

        world = Entity.create(EntityType.WORLD)
        creditor = Entity.create(EntityType.PERSON, name="Multiple Filter Creditor")
        injection = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )
        loan = LoanOperation.objects.create(
            source=creditor,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(
            url,
            {"types": [OperationType.CASH_INJECTION, OperationType.LOAN]},
        )

        self.assertEqual(response.status_code, 200)
        listed_pks = {item["operation"].pk for item in response.context["operations"]}
        self.assertEqual(listed_pks, {injection.pk, loan.pk})
        # Exactly the two type badges are checkboxes named "types" (the
        # gear menu's display switch is a third, unrelated checkbox).
        self.assertContains(response, 'name="types"', count=2)
        self.assertContains(response, 'value="LOAN"')
        self.assertContains(response, 'value="CASH_INJECTION"')
        self.assertEqual(
            set(response.context["filters"]["types"]),
            {OperationType.CASH_INJECTION, OperationType.LOAN},
        )

    def test_operation_list_filters_by_counterparty(self):
        """The list only shows operations with the selected counterparty."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import (
            CashInjectionOperation,
            CashWithdrawalOperation,
            LoanOperation,
        )

        world = Entity.create(EntityType.WORLD)
        creditor = Entity.create(
            EntityType.PERSON,
            name="Counterparty Creditor",
            start_date=datetime.date(2020, 1, 1),
        )
        injection = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )
        withdrawal = CashWithdrawalOperation.objects.create(
            source=self.person,
            destination=world,
            officer=self.officer,
            operation_type=OperationType.CASH_WITHDRAWAL,
            amount=Decimal("40.00"),
            date=datetime.date.today(),
        )
        loan = LoanOperation.objects.create(
            source=creditor,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.LOAN,
            amount=Decimal("500.00"),
            date=datetime.date.today(),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})

        # Incoming counterparty: only the loan rows remain.
        response = self.client.get(url, {"counterparty": creditor.pk})
        self.assertEqual(response.status_code, 200)
        listed_pks = {item["operation"].pk for item in response.context["operations"]}
        self.assertEqual(listed_pks, {loan.pk})
        self.assertEqual(response.context["filters"]["counterparty"], creditor.pk)
        self.assertEqual(
            response.context["filters"]["counterparty_label"],
            "Counterparty Creditor",
        )
        # The choices are the other sides of this entity's operations; the
        # entity itself is never offered as its own counterparty.
        choice_ids = {
            choice["id"] for choice in response.context["counterparty_choices"]
        }
        self.assertEqual(choice_ids, {world.pk, creditor.pk})
        self.assertContains(response, 'name="counterparty"')
        self.assertContains(response, "All counterparties")

        # Outgoing counterparty: matching works on either side.
        world_response = self.client.get(url, {"counterparty": world.pk})
        self.assertEqual(world_response.status_code, 200)
        listed_pks = {
            item["operation"].pk for item in world_response.context["operations"]
        }
        self.assertEqual(listed_pks, {injection.pk, withdrawal.pk})

        # Unknown or malformed ids are ignored instead of raising.
        for bogus in ("not-an-id", "99999"):
            bogus_response = self.client.get(url, {"counterparty": bogus})
            self.assertEqual(bogus_response.status_code, 200)
            listed_pks = {
                item["operation"].pk
                for item in bogus_response.context["operations"]
            }
            self.assertEqual(
                listed_pks, {injection.pk, withdrawal.pk, loan.pk}, bogus
            )
            self.assertIsNone(bogus_response.context["filters"]["counterparty"])

    def test_operation_list_filters_by_amount(self):
        """The list only shows operations whose amount matches >, = or <."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        ops = {}
        for amount in ("100.00", "250.00", "1000.00"):
            ops[amount] = CashInjectionOperation.objects.create(
                source=world,
                destination=self.person,
                officer=self.officer,
                operation_type=OperationType.CASH_INJECTION,
                amount=Decimal(amount),
                date=datetime.date.today(),
            )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})

        def listed(**params):
            response = self.client.get(url, params)
            self.assertEqual(response.status_code, 200)
            return response, {
                item["operation"].pk for item in response.context["operations"]
            }

        response, pks = listed(amount_op="gt", amount="250")
        self.assertEqual(pks, {ops["1000.00"].pk})
        self.assertEqual(response.context["filters"]["amount_op"], "gt")
        self.assertEqual(response.context["filters"]["amount"], Decimal("250.0000"))

        _, pks = listed(amount_op="eq", amount="250")
        self.assertEqual(pks, {ops["250.00"].pk})

        _, pks = listed(amount_op="lt", amount="250")
        self.assertEqual(pks, {ops["100.00"].pk})

        # An incomplete or invalid amount filter is ignored, not an error.
        all_pks = set(ops[amount].pk for amount in ops)
        for params in (
            {"amount_op": "gt", "amount": "not-a-number"},
            {"amount": "250"},
            {"amount_op": "gte", "amount": "250"},
            {"amount_op": "gt"},
        ):
            _, pks = listed(**params)
            self.assertEqual(pks, all_pks, params)

        response, _ = listed(amount_op="gt", amount="250")
        self.assertContains(response, 'name="amount_op"')
        self.assertContains(response, 'name="amount"')
        self.assertContains(response, 'value="gt"')
        self.assertContains(response, 'value="eq"')
        self.assertContains(response, 'value="lt"')

    def test_operation_list_filters_by_effective_amount(self):
        """Amount filtering compares the displayed, adjustment-aware amount."""
        import datetime
        from decimal import Decimal

        from apps.app_adjustment.models import Adjustment, AdjustmentType
        from apps.app_operation.models.proxies import (
            CapitalValuationOperation,
            PurchaseOperation,
        )

        system = Entity.create(EntityType.SYSTEM)
        project = Entity.create(
            EntityType.PROJECT,
            name="Amount Farm",
            start_date=datetime.date(2020, 1, 1),
        )
        vendor = Entity.create(
            EntityType.PERSON,
            name="Amount Vendor",
            is_vendor=True,
            start_date=datetime.date(2020, 1, 1),
        )
        Stakeholder.objects.create(
            parent=project,
            target=vendor,
            active=True,
            role=StakeholderRole.VENDOR,
        )
        seed = CapitalValuationOperation.objects.create(
            source=system,
            destination=project,
            officer=self.officer,
            operation_type=OperationType.CAPITAL_GAIN,
            amount=Decimal("5000.00"),
            date=datetime.date.today(),
            description="Seed balance",
        )
        purchase = PurchaseOperation.objects.create(
            source=project,
            destination=vendor,
            officer=self.officer,
            operation_type=OperationType.PURCHASE,
            amount=Decimal("1000.00"),
            date=datetime.date.today(),
            description="Farm purchase",
        )
        # Stored 1000, displayed (effective) 1000 - 100 + 50 = 950.
        Adjustment.objects.create(
            operation=purchase,
            type=AdjustmentType.PURCHASE_ADJUSTMENT_DECREASE,
            amount=Decimal("50.00"),
            reason="net decrease",
            date=datetime.date.today(),
            officer=self.officer,
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": project.pk})

        def listed(**params):
            response = self.client.get(url, params)
            self.assertEqual(response.status_code, 200)
            return {
                item["operation"].pk for item in response.context["operations"]
            }

        # The displayed 950 matches; the stored 1000 does not.
        self.assertEqual(listed(amount_op="eq", amount="950"), {purchase.pk})
        self.assertEqual(listed(amount_op="eq", amount="1000"), set())
        self.assertEqual(listed(amount_op="lt", amount="1000"), {purchase.pk})
        self.assertEqual(
            listed(amount_op="gt", amount="900"), {purchase.pk, seed.pk}
        )

    def test_operation_list_filters_by_description_similarity(self):
        """The list keeps rows whose description is similar to the query."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)

        def make_op(description):
            return CashInjectionOperation.objects.create(
                source=world,
                destination=self.person,
                officer=self.officer,
                operation_type=OperationType.CASH_INJECTION,
                amount=Decimal("100.00"),
                date=datetime.date.today(),
                description=description,
            )

        feed_op = make_op("Feed purchase for cattle")
        salary_op = make_op("Monthly salary payment")
        invoice_op = make_op("Invoice for medicine delivery")
        arabic_op = make_op("شراء علف ماشية اليوم")

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})

        def listed(query):
            response = self.client.get(url, {"description": query})
            self.assertEqual(response.status_code, 200)
            return response, {
                item["operation"].pk for item in response.context["operations"]
            }

        response, pks = listed("feed purchse")  # typo tolerated
        self.assertEqual(pks, {feed_op.pk})
        self.assertEqual(response.context["filters"]["description"], "feed purchse")
        self.assertContains(response, 'name="description"')

        _, pks = listed("invoce")
        self.assertEqual(pks, {invoice_op.pk})

        _, pks = listed("علف ماشيه")  # ه/ة spelling variant tolerated
        self.assertEqual(pks, {arabic_op.pk})

        _, pks = listed("zzzzqq")
        self.assertEqual(pks, set())

        # A blank query is no filter at all.
        _, pks = listed("   ")
        self.assertEqual(
            pks, {feed_op.pk, salary_op.pk, invoice_op.pk, arabic_op.pk}
        )

    def test_operation_list_renders_day_balance_extra_in_gear_menu(self):
        """The gear menu toggles one hidden end-of-day balance per day."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import (
            CashInjectionOperation,
            CashWithdrawalOperation,
        )

        world = Entity.create(EntityType.WORLD)
        first = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date(2024, 1, 1),
        )
        same_day = CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("25.00"),
            date=datetime.date(2024, 1, 1),
        )
        second = CashWithdrawalOperation.objects.create(
            source=self.person,
            destination=world,
            officer=self.officer,
            operation_type=OperationType.CASH_WITHDRAWAL,
            amount=Decimal("30.00"),
            date=datetime.date(2024, 1, 5),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        # Stamped only on each day's last rendered row (rows render
        # newest-first, so Jan 1's bottom card is its earliest operation):
        # Jan 5 -> 95, Jan 1 (after both injections) -> 125; the other
        # Jan 1 row carries no per-operation balance anymore.
        balances = {
            item["operation"].pk: item["day_balance"]
            for item in response.context["operations"]
        }
        self.assertEqual(
            balances,
            {
                first.pk: Decimal("125.0000"),
                same_day.pk: None,
                second.pk: Decimal("95.0000"),
            },
        )

        # Gear menu with the (unstored) show-balance switch.
        self.assertContains(response, "bi-gear")
        self.assertContains(response, 'id="show-balance-toggle"')
        self.assertContains(response, "Show end-of-day balance")
        self.assertContains(response, "operation-balance-toggle.js")
        # The switch is a display-only control: it carries no form field
        # name, so nothing about it is submitted or stored.
        self.assertNotContains(response, 'name="show_balance"')

        # Fixed presentation below the cards: hidden by default, small and
        # muted (never the Amount column's bold coloured styling), once per
        # day rather than once per operation.
        self.assertContains(response, "balance-after-extra d-none", count=2)
        self.assertContains(response, "End-of-day balance:", count=2)
        self.assertContains(response, "balance-after-value", count=2)
        self.assertNotContains(response, "Balance after:")

    def test_day_balance_with_reversed_and_reversal_rows(self):
        """End-of-day balances stay full-ledger whether void rows are shown."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        jan1 = datetime.date(2024, 1, 1)
        jan10 = datetime.date(2024, 1, 10)

        def inject(amount, day):
            return CashInjectionOperation.objects.create(
                source=world,
                destination=self.person,
                officer=self.officer,
                operation_type=OperationType.CASH_INJECTION,
                amount=Decimal(amount),
                date=day,
            )

        inject("100.00", jan1)
        reversed_op = inject("50.00", jan1)
        inject("25.00", jan10)
        reversed_op.reverse(officer=self.officer, date=jan10)

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})

        def balances_for(query):
            response = self.client.get(url, query)
            self.assertEqual(response.status_code, 200)
            return {
                as_business_date(item["operation"].date): item["day_balance"]
                for item in response.context["operations"]
                if item.get("day_balance") is not None
            }

        expected = {
            jan1: Decimal("150.0000"),
            jan10: Decimal("125.0000"),
        }
        self.assertEqual(balances_for({}), expected)
        self.assertEqual(balances_for({"show_reversed": "1"}), expected)

    def test_operation_list_ignores_invalid_date_filter(self):
        """An unparseable date is ignored instead of raising an error."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url, {"date_from": "not-a-date"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["operations"]), 1)

    def test_operation_list_annotates_period_headers(self):
        """Rows starting a new year, month or day carry separator flags."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        dates = [
            datetime.date(2023, 12, 31),
            datetime.date(2024, 1, 5),
            datetime.date(2024, 1, 5),
            datetime.date(2024, 2, 1),
        ]
        for op_date in dates:
            CashInjectionOperation.objects.create(
                source=world,
                destination=self.person,
                officer=self.officer,
                operation_type=OperationType.CASH_INJECTION,
                amount=Decimal("100.00"),
                date=op_date,
            )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        operations = response.context["operations"]
        self.assertEqual(len(operations), 4)
        self.assertEqual(
            [(as_business_date(item["operation"].date), bool(item.get("year_header")),
              bool(item.get("month_header")), bool(item.get("day_header")))
             for item in operations],
            [
                (datetime.date(2024, 2, 1), True, True, True),
                (datetime.date(2024, 1, 5), False, True, True),
                (datetime.date(2024, 1, 5), False, False, False),
                (datetime.date(2023, 12, 31), True, True, True),
            ],
        )
        self.assertEqual(operations[0]["year_header"], 2024)
        self.assertEqual(operations[1]["month_header"], datetime.date(2024, 1, 1))

    def test_operation_list_pagination_preserves_filters(self):
        """Pagination links keep the active filter parameters."""
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url, {"date_from": "2024-01-01", "types": OperationType.LOAN})

        self.assertEqual(response.status_code, 200)
        querystring = response.context["querystring"]
        self.assertIn("date_from=2024-01-01", querystring)
        self.assertIn("types=LOAN", querystring)
        self.assertNotIn("page=", querystring)

    def test_operation_list_renders_filter_controls(self):
        """The page exposes the filter form and reset button."""
        import datetime
        from decimal import Decimal

        from apps.app_operation.models.proxies import CashInjectionOperation

        world = Entity.create(EntityType.WORLD)
        CashInjectionOperation.objects.create(
            source=world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date.today(),
        )

        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="date_from"')
        self.assertContains(response, 'name="date_to"')
        self.assertContains(response, 'name="counterparty"')
        self.assertContains(response, "All counterparties")
        self.assertContains(response, 'name="amount_op"')
        self.assertContains(response, 'name="amount"')
        self.assertContains(response, 'name="description"')
        self.assertContains(response, 'name="types"')
        self.assertContains(response, 'type="checkbox"')
        self.assertContains(response, "Reset filters")

    def _create_operation_link(self, person, op_type):
        return reverse(
            "operation_create_view",
            kwargs={"pk": person.pk, "op_type": op_type},
        )

    def test_worker_can_start_cash_injection_and_withdrawal(self):
        """A person flagged is_worker sees the cash injection/withdrawal links."""
        worker = Entity.create(
            EntityType.PERSON,
            name="Worker Person",
            is_worker=True,
            start_date=datetime.date(2020, 1, 1),
        )
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": worker.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self._create_operation_link(worker, "cash-injection"))
        self.assertContains(response, self._create_operation_link(worker, "cash-withdrawal"))

    def test_worker_does_not_see_shareholder_only_project_funding(self):
        """Worker access to cash injection/withdrawal does not expose funding links."""
        worker = Entity.create(
            EntityType.PERSON,
            name="Worker Person",
            is_worker=True,
            start_date=datetime.date(2020, 1, 1),
        )
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": worker.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response, self._create_operation_link(worker, "project-funding")
        )
        self.assertNotContains(
            response, self._create_operation_link(worker, "project-refunding")
        )

    def test_shareholder_still_sees_all_capital_links(self):
        """Shareholders keep cash injection/withdrawal and project funding/refunding."""
        shareholder = Entity.create(
            EntityType.PERSON,
            name="Shareholder Person",
            is_shareholder=True,
            start_date=datetime.date(2020, 1, 1),
        )
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": shareholder.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        for op_type in (
            "cash-injection",
            "cash-withdrawal",
            "project-funding",
            "project-refunding",
        ):
            self.assertContains(
                response, self._create_operation_link(shareholder, op_type)
            )

    def test_plain_person_does_not_see_capital_links(self):
        """A person without worker/shareholder flags sees neither capital link."""
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": self.person.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response, self._create_operation_link(self.person, "cash-injection")
        )
        self.assertNotContains(
            response, self._create_operation_link(self.person, "cash-withdrawal")
        )

    def test_nonexistent_person_returns_404(self):
        """Test that requesting non-existent person returns 404."""
        self.client.login(username="officer_ops", password="testpass")
        url = reverse("operation_list_view", kwargs={"person_pk": 99999})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 404)
