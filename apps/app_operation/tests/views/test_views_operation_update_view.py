"""GET/POST tests for the operation update (edit) view.

Covers the same-period date guard: date edits must stay inside the operation's
assigned financial period and are blocked entirely once that period is closed.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.db.models import QuerySet as DjangoQuerySet
from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.period import FinancialPeriod
from apps.app_operation.models.proxies import (
    CashInjectionOperation,
    WorkerAdvanceOperation,
)
from apps.app_operation.tests.base import (
    inject_project_fund,
    make_officer,
    make_project,
    make_worker,
)

TODAY = date.today()
START = TODAY - timedelta(days=15)
OP_DATE = TODAY - timedelta(days=6)
CLOSE = TODAY - timedelta(days=4)  # strictly after OP_DATE, strictly before TODAY


class OperationUpdateViewTest(TestCase):
    """Test date edits through the operation update view."""

    def setUp(self):
        self.client = Client()
        self.officer = make_officer(username="officer_update")
        self.world = Entity.create(EntityType.WORLD)
        self.person = Entity.create(EntityType.PERSON, name="Update Person")
        # Rewind the auto-created open period so edits around its start can be tested.
        self.period = FinancialPeriod.objects.get(entity=self.person)
        DjangoQuerySet.update(
            FinancialPeriod.all_objects.filter(pk=self.period.pk),
            start_date=START,
        )
        self.period.refresh_from_db()
        self.operation = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=OP_DATE,
        )
        self.client.login(username="officer_update", password="testpass")
        self.url = reverse("operation_update_view", kwargs={"pk": self.operation.pk})

    def _post(self, date_str=TODAY.isoformat(), description="new notes"):
        return self.client.post(
            self.url, {"date": date_str, "description": description}
        )

    def test_get_shows_date_bounds_of_period(self):
        """The date input carries min/max constraints from the assigned period."""
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'min="{START.isoformat()}"')

    def test_date_edit_within_period_succeeds(self):
        """A date inside the assigned open period is accepted."""
        response = self._post()
        self.assertEqual(response.status_code, 302)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.date, TODAY)
        self.assertEqual(self.operation.description, "new notes")

    def test_date_edit_before_period_start_is_blocked(self):
        """A date before the period's start_date is rejected."""
        response = self._post(date_str=(START - timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "must stay within its financial period")
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.date, OP_DATE)

    def test_invalid_date_format_is_rejected(self):
        """A malformed date string raises a friendly error and changes nothing."""
        response = self._post(date_str="not-a-date")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Invalid date format")
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.date, OP_DATE)

    def test_date_edit_blocked_when_period_closed(self):
        """Once the assigned period is closed, date edits are blocked."""
        self.period.close(end_date=CLOSE)
        response = self._post(date_str=(CLOSE - timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "period is closed")
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.date, OP_DATE)

    def test_description_edit_still_allowed_when_period_closed(self):
        """Closing the period blocks date edits only, not description edits."""
        self.period.close(end_date=CLOSE)
        response = self._post(date_str="", description="updated notes")
        self.assertEqual(response.status_code, 302)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.description, "updated notes")
        self.assertEqual(self.operation.date, OP_DATE)


class OperationUpdateViewDrainedFundTest(TestCase):
    """A metadata edit must not re-check a fund that the operation already drained."""

    def setUp(self):
        self.client = Client()
        self.system = Entity.create(EntityType.SYSTEM)
        self.officer = make_officer(username="officer_drained")
        self.project = make_project("Drained Fund Project")
        self.project.is_internal = True
        self.project.save()
        inject_project_fund(
            self.system, self.project, Decimal("1000.00"), self.officer
        )
        self.worker = make_worker(self.project, "Drained Fund Worker")

        self.operation = WorkerAdvanceOperation(
            source=self.project,
            destination=self.worker,
            officer=self.officer,
            operation_type=OperationType.WORKER_ADVANCE,
            amount=Decimal("1000.00"),
            date=TODAY,
            description="original notes",
        )
        self.operation.save()

        self.client.login(username="officer_drained", password="testpass")
        self.url = reverse(
            "operation_update_view", kwargs={"pk": self.operation.pk}
        )

    def test_description_edit_succeeds_after_source_fund_is_drained(self):
        self.project.refresh_from_db()
        self.assertEqual(self.project.balance, Decimal("0.00"))

        response = self.client.post(
            self.url,
            {"date": TODAY.isoformat(), "description": "updated after drain"},
        )

        self.assertEqual(response.status_code, 302)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.description, "updated after drain")
        self.assertEqual(self.operation.date, TODAY)
