"""GET request tests for the all-entities operation list view."""

import datetime
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.tests.general import make_user
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CashInjectionOperation,
    CashWithdrawalOperation,
    ConsumptionOperation,
)


class AllOperationsListViewTest(TestCase):
    """Test GET requests to the global operation list at /operations/."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_all_ops", is_staff=True)
        self.world = Entity.create(EntityType.WORLD)
        self.alice = Entity.create(
            EntityType.PERSON, name="Alice", start_date=datetime.date(2020, 1, 1)
        )
        self.bob = Entity.create(
            EntityType.PERSON, name="Bob", start_date=datetime.date(2020, 1, 1)
        )
        self.alice_op = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.alice,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.date(2024, 1, 15),
        )
        self.bob_op = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.bob,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("250.00"),
            date=datetime.date(2024, 6, 10),
        )
        self.client.login(username="officer_all_ops", password="testpass")

    def _listed_pks(self, response):
        """Return the primary keys of the operations rendered on the page."""
        return {item["operation"].pk for item in response.context["operations"]}

    @staticmethod
    def _badge_is_checked(response, value):
        """Return whether the type badge input for *value* renders checked."""
        after_value = response.content.decode().split(
            f'value="{value}"', 1
        )[1].split(">", 1)[0]
        return "checked" in after_value

    def test_lists_operations_from_every_entity(self):
        """The global list is not scoped to a single entity."""
        response = self.client.get(reverse("all_operations_list_view"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._listed_pks(response),
            {self.alice_op.pk, self.bob_op.pk},
        )
        self.assertIn("operations", response.context)
        self.assertNotIn("entity_person", response.context)
        self.assertContains(response, "All Operations")
        self.assertContains(response, "Alice")
        self.assertContains(response, "Bob")

    def test_hides_consumption_by_default(self):
        """Consumption rows are hidden until the type filter asks for them."""
        project = Entity.create(
            EntityType.PROJECT,
            name="Consumption Farm",
            start_date=datetime.date(2020, 1, 1),
        )
        system = Entity.create(EntityType.SYSTEM)
        consumption = ConsumptionOperation.objects.create(
            source=project,
            destination=system,
            officer=self.officer,
            operation_type=OperationType.CONSUMPTION,
            amount=Decimal("25.00"),
            date=datetime.date(2024, 8, 1),
        )

        default_response = self.client.get(reverse("all_operations_list_view"))
        self.assertEqual(default_response.status_code, 200)
        self.assertEqual(
            self._listed_pks(default_response),
            {self.alice_op.pk, self.bob_op.pk},
        )
        # Badges are on by default, except consumption, which stays selectable.
        self.assertEqual(
            set(default_response.context["filters"]["types"]),
            {OperationType.CASH_INJECTION},
        )
        self.assertFalse(default_response.context["filters"]["types_provided"])
        self.assertTrue(self._badge_is_checked(default_response, "CASH_INJECTION"))
        self.assertFalse(self._badge_is_checked(default_response, "CONSUMPTION"))

        selected_response = self.client.get(
            reverse("all_operations_list_view"),
            {"types": OperationType.CONSUMPTION},
        )
        self.assertEqual(selected_response.status_code, 200)
        self.assertEqual(self._listed_pks(selected_response), {consumption.pk})
        self.assertTrue(self._badge_is_checked(selected_response, "CONSUMPTION"))
        self.assertFalse(
            self._badge_is_checked(selected_response, "CASH_INJECTION")
        )

        all_off_response = self.client.get(
            reverse("all_operations_list_view"), {"types_filter": "1"}
        )
        self.assertEqual(all_off_response.status_code, 200)
        self.assertEqual(all_off_response.context["operations"], [])
        self.assertContains(all_off_response, "No operations found.")

    def test_hides_reversed_and_reversal_by_default(self):
        """The global list hides void rows unless show_reversed is checked."""
        reversed_op = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.alice,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("50.00"),
            date=datetime.date(2024, 7, 1),
        )
        reversal = reversed_op.reverse(officer=self.officer)
        url = reverse("all_operations_list_view")

        default_response = self.client.get(url)
        self.assertEqual(default_response.status_code, 200)
        self.assertEqual(
            self._listed_pks(default_response),
            {self.alice_op.pk, self.bob_op.pk},
        )
        self.assertFalse(default_response.context["filters"]["show_reversed"])

        included_response = self.client.get(url, {"show_reversed": "1"})
        self.assertEqual(included_response.status_code, 200)
        self.assertEqual(
            self._listed_pks(included_response),
            {self.alice_op.pk, self.bob_op.pk, reversed_op.pk, reversal.pk},
        )
        self.assertTrue(included_response.context["filters"]["show_reversed"])

    def test_filters_by_date_range(self):
        """Only operations inside the requested date range are listed."""
        response = self.client.get(
            reverse("all_operations_list_view"),
            {"date_from": "2024-06-01", "date_to": "2024-06-30"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._listed_pks(response), {self.bob_op.pk})

    def test_filters_by_operation_type(self):
        """The type filter excludes operation types that were not selected."""
        withdrawal = CashWithdrawalOperation.objects.create(
            source=self.alice,
            destination=self.world,
            officer=self.officer,
            operation_type=OperationType.CASH_WITHDRAWAL,
            amount=Decimal("40.00"),
            date=datetime.date(2024, 7, 1),
        )

        response = self.client.get(
            reverse("all_operations_list_view"),
            {"types": OperationType.CASH_WITHDRAWAL},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._listed_pks(response), {withdrawal.pk})
        self.assertContains(response, 'value="CASH_WITHDRAWAL"')

    def test_filters_by_counterparty(self):
        """Only operations involving the selected entity (either side) are listed."""
        url = reverse("all_operations_list_view")

        alice_response = self.client.get(url, {"counterparty": self.alice.pk})
        self.assertEqual(alice_response.status_code, 200)
        self.assertEqual(self._listed_pks(alice_response), {self.alice_op.pk})
        self.assertEqual(
            alice_response.context["filters"]["counterparty"], self.alice.pk
        )
        self.assertEqual(
            alice_response.context["filters"]["counterparty_label"], "Alice"
        )
        choice_ids = {
            choice["id"]
            for choice in alice_response.context["counterparty_choices"]
        }
        self.assertEqual(
            choice_ids, {self.world.pk, self.alice.pk, self.bob.pk}
        )
        self.assertContains(alice_response, 'name="counterparty"')
        self.assertContains(alice_response, "All counterparties")

        # The world is the source of both seeded operations.
        world_response = self.client.get(url, {"counterparty": self.world.pk})
        self.assertEqual(world_response.status_code, 200)
        self.assertEqual(
            self._listed_pks(world_response),
            {self.alice_op.pk, self.bob_op.pk},
        )

        # Unknown or malformed ids are ignored instead of raising.
        for bogus in ("not-an-id", "99999"):
            bogus_response = self.client.get(url, {"counterparty": bogus})
            self.assertEqual(bogus_response.status_code, 200)
            self.assertEqual(
                self._listed_pks(bogus_response),
                {self.alice_op.pk, self.bob_op.pk},
                bogus,
            )
            self.assertIsNone(bogus_response.context["filters"]["counterparty"])

    def test_filters_by_amount(self):
        """Only operations whose amount matches >, = or < are listed."""
        url = reverse("all_operations_list_view")

        gt_response = self.client.get(url, {"amount_op": "gt", "amount": "100"})
        self.assertEqual(gt_response.status_code, 200)
        self.assertEqual(self._listed_pks(gt_response), {self.bob_op.pk})
        self.assertEqual(gt_response.context["filters"]["amount_op"], "gt")
        self.assertEqual(
            gt_response.context["filters"]["amount"], Decimal("100.0000")
        )

        eq_response = self.client.get(url, {"amount_op": "eq", "amount": "100"})
        self.assertEqual(self._listed_pks(eq_response), {self.alice_op.pk})

        lt_response = self.client.get(url, {"amount_op": "lt", "amount": "250"})
        self.assertEqual(self._listed_pks(lt_response), {self.alice_op.pk})

        # Incomplete/invalid amount filters are ignored.
        for params in (
            {"amount_op": "gt", "amount": "not-a-number"},
            {"amount": "100"},
            {"amount_op": "gte", "amount": "100"},
        ):
            response = self.client.get(url, params)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                self._listed_pks(response),
                {self.alice_op.pk, self.bob_op.pk},
                params,
            )

    def test_filters_by_description_similarity(self):
        """Only operations with a similar description are listed."""
        feed_op = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.alice,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("10.00"),
            date=datetime.date(2024, 9, 1),
            description="Feed for calves",
        )
        fuel_op = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.bob,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("20.00"),
            date=datetime.date(2024, 9, 2),
            description="Fuel for the tractor",
        )
        url = reverse("all_operations_list_view")

        response = self.client.get(url, {"description": "feed calvz"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._listed_pks(response), {feed_op.pk})
        self.assertEqual(response.context["filters"]["description"], "feed calvz")
        self.assertContains(response, 'name="description"')

        response = self.client.get(url, {"description": "fuel traktor"})
        self.assertEqual(self._listed_pks(response), {fuel_op.pk})

        response = self.client.get(url, {"description": "zzzzqq"})
        self.assertEqual(self._listed_pks(response), set())
        self.assertContains(response, "No operations found.")

    def test_has_no_balance_after_extra(self):
        """The gear/balance extra is entity-scoped only, absent here."""
        response = self.client.get(reverse("all_operations_list_view"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "balance-after-extra")
        self.assertNotContains(response, "show-balance-toggle")
        self.assertNotContains(response, "operation-balance-toggle.js")
        for item in response.context["operations"]:
            self.assertNotIn("day_balance", item)

    def test_excludes_hard_deleted_operations(self):
        """Hard-deleted operations stay out of the global list (grace Undo)."""
        self.bob_op.hard_delete(officer=self.officer)

        response = self.client.get(reverse("all_operations_list_view"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._listed_pks(response), {self.alice_op.pk})

    def test_pagination_preserves_active_filters(self):
        """Pagination links keep the active filter parameters."""
        response = self.client.get(
            reverse("all_operations_list_view"),
            {
                "date_from": "2024-01-01",
                "types": OperationType.CASH_INJECTION,
                "counterparty": self.alice.pk,
                "amount_op": "gt",
                "amount": "50",
                "description": "feed",
            },
        )

        self.assertEqual(response.status_code, 200)
        querystring = response.context["querystring"]
        self.assertIn("date_from=2024-01-01", querystring)
        self.assertIn("types=CASH_INJECTION", querystring)
        self.assertIn(f"counterparty={self.alice.pk}", querystring)
        self.assertIn("amount_op=gt", querystring)
        self.assertIn("amount=50", querystring)
        self.assertIn("description=feed", querystring)
        self.assertNotIn("page=", querystring)

    def test_invalid_page_number_falls_back_to_first_page(self):
        """A non-numeric page parameter renders the first page."""
        response = self.client.get(
            reverse("all_operations_list_view"), {"page": "not-a-number"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].number, 1)

    def test_out_of_range_page_falls_back_to_last_page(self):
        """A page past the end renders the last available page."""
        response = self.client.get(
            reverse("all_operations_list_view"), {"page": "99"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].number, 1)
