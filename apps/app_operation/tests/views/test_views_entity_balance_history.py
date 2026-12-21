"""Tests for the lazy balance-history modal on the entity operation list."""

import datetime
from decimal import Decimal
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CorrectionOperation
from apps.app_operation.tests.base import make_officer
from apps.app_transaction.balance_history import load_balance_history


class EntityBalanceHistoryModalTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.officer = make_officer(username="officer_balance_history")
        self.client.login(username="officer_balance_history", password="testpass")
        self.system = Entity.create(EntityType.SYSTEM)
        self.day1 = datetime.date(2026, 6, 1)
        self.project = Entity.create(
            EntityType.PROJECT,
            "Chart Farm",
            is_internal=True,
            start_date=datetime.date(2026, 5, 1),
        )

    def _correction(self, amount, day, *, debit=False):
        if debit:
            source, destination = self.project, self.system
            operation_type = OperationType.CORRECTION_DEBIT
        else:
            source, destination = self.system, self.project
            operation_type = OperationType.CORRECTION_CREDIT
        CorrectionOperation(
            source=source,
            destination=destination,
            amount=amount,
            operation_type=operation_type,
            date=day,
            description="Balance history seed",
            officer=self.officer,
        ).save()

    def _list_url(self, entity=None):
        entity = entity or self.project
        return reverse("operation_list_view", kwargs={"person_pk": entity.pk})

    def _fragment_url(self, entity=None):
        entity = entity or self.project
        return reverse(
            "entity_balance_history_fragment", kwargs={"person_pk": entity.pk}
        )

    def test_operation_list_shows_button_without_loading_history(self):
        self._correction(Decimal("1000.00"), self.day1)

        with patch(
            "apps.app_operation.views.balance_history.load_balance_history"
        ) as loader:
            response = self.client.get(self._list_url())

        self.assertEqual(response.status_code, 200)
        loader.assert_not_called()
        self.assertContains(response, "data-balance-history-url=")
        self.assertContains(response, self._fragment_url())
        self.assertNotContains(response, "balance-history-chart")
        self.assertNotContains(response, "<svg")

    def test_balance_history_button_hidden_for_external_entity(self):
        vendor = Entity.create(EntityType.PERSON, "External Vendor", is_vendor=True)

        response = self.client.get(self._list_url(vendor))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-balance-history-url=")

    def test_fragment_renders_svg_chart_and_reconciles_balance(self):
        self._correction(Decimal("1000.00"), self.day1)
        self._correction(Decimal("200.00"), self.day1 + datetime.timedelta(days=1), debit=True)

        with patch(
            "apps.app_operation.views.balance_history.load_balance_history",
            wraps=load_balance_history,
        ) as loader:
            response = self.client.get(self._fragment_url())

        self.assertEqual(response.status_code, 200)
        loader.assert_called_once()
        self.assertTemplateUsed(
            response, "app_operation/snippets/balance_history_modal_body.html"
        )
        self.assertNotContains(response, "<html")
        self.assertContains(response, 'id="entityBalanceHistoryModalLabel"')
        self.assertContains(response, "balance-history-chart")
        self.assertContains(response, "<svg")
        self.assertContains(response, "<path d=")
        history = response.context["history"]
        self.assertEqual(history.closing_balance, Decimal("800.0000"))
        self.assertEqual(history.closing_balance, self.project.balance)
        self.assertEqual(response.context["chart"].points[0].balance, Decimal("1000.0000"))

    def test_fragment_empty_state(self):
        response = self.client.get(self._fragment_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No balance activity yet.")
        self.assertNotContains(response, "balance-history-chart")

    def test_fragment_unknown_entity_returns_404(self):
        response = self.client.get(
            reverse("entity_balance_history_fragment", kwargs={"person_pk": 999999})
        )

        self.assertEqual(response.status_code, 404)
