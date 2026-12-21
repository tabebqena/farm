"""Tests for the operation reversal form's optional date field."""

import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.app_base.dates import BUSINESS_TZ, as_business_date, business_today
from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CashInjectionOperation
from apps.app_transaction.transaction_type import TransactionType

User = get_user_model()


class OperationReverseViewDateTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.officer = User.objects.create_user(
            username="officer_reverse_date", password="testpass", is_staff=True
        )
        self.client.login(username="officer_reverse_date", password="testpass")
        self.world = Entity.create(EntityType.WORLD)
        self.person = Entity.create(
            EntityType.PERSON,
            name="Reverse Date Person",
            start_date=datetime.date(2020, 1, 1),
        )
        self.original = CashInjectionOperation.objects.create(
            source=self.world,
            destination=self.person,
            officer=self.officer,
            operation_type=OperationType.CASH_INJECTION,
            amount=Decimal("100.00"),
            date=datetime.datetime(2024, 1, 1, 3, 0, tzinfo=BUSINESS_TZ),
        )
        self.url = reverse(
            "operation_reverse_view", kwargs={"pk": self.original.pk}
        )

    def test_form_exposes_optional_reversal_date(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="reversal_date"')
        self.assertContains(response, 'type="date"')
        self.assertContains(response, 'min="2024-01-01"')
        self.assertNotContains(response, 'name="reversal_date" required')

    def test_selected_date_sets_reversal_and_mirror_dates(self):
        response = self.client.post(
            self.url,
            {
                "reversal_reason": "Backdated correction",
                "reversal_date": "2024-01-05",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.original.refresh_from_db()
        self.assertTrue(self.original.is_reversed)
        reversal = self.original.reversed_by
        self.assertEqual(as_business_date(reversal.date), datetime.date(2024, 1, 5))
        mirror = self.original.get_all_transactions().get(
            type=TransactionType.CASH_INJECTION_PAYMENT,
            reversal_of__isnull=False,
        )
        self.assertEqual(as_business_date(mirror.date), datetime.date(2024, 1, 5))
        self.assertIn("Backdated correction", reversal.description)

    def test_blank_date_uses_current_date(self):
        response = self.client.post(self.url, {"reversal_reason": "Now"})
        self.assertEqual(response.status_code, 302)
        self.original.refresh_from_db()
        self.assertEqual(
            as_business_date(self.original.reversed_by.date), business_today()
        )

    def test_date_before_original_is_rejected(self):
        response = self.client.post(
            self.url,
            {
                "reversal_reason": "Too early",
                "reversal_date": "2023-12-31",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.original.refresh_from_db()
        self.assertFalse(self.original.is_reversed)
        self.assertContains(response, "Reversal failed")

    def test_invalid_date_is_rejected(self):
        response = self.client.post(
            self.url,
            {
                "reversal_reason": "Bad date",
                "reversal_date": "not-a-date",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.original.refresh_from_db()
        self.assertFalse(self.original.is_reversed)
        self.assertContains(response, "Enter a valid reversal date.")
