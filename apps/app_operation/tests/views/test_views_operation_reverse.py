"""Tests for the direct operation reversal button (no reversal form)."""

import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.app_base.dates import BUSINESS_TZ, as_business_date
from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CashInjectionOperation
from apps.app_transaction.transaction_type import TransactionType

User = get_user_model()


class OperationReverseViewTests(TestCase):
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
        self.detail_url = reverse(
            "operation_detail_view", kwargs={"pk": self.original.pk}
        )

    def test_get_redirects_to_detail_no_form(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.detail_url)

    def test_detail_has_direct_post_reverse_button(self):
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'action="{self.url}"')
        self.assertContains(response, 'method="post"')
        self.assertNotContains(response, 'name="reversal_date"')

    def test_post_reverses_immediately_with_original_date(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 302)
        self.original.refresh_from_db()
        self.assertTrue(self.original.is_reversed)
        reversal = self.original.reversed_by
        self.assertEqual(reversal.date, self.original.date)
        self.assertIn("Reversed from operation detail", reversal.description)
        mirror = self.original.get_all_transactions().get(
            type=TransactionType.CASH_INJECTION_PAYMENT,
            reversal_of__isnull=False,
        )
        self.assertEqual(mirror.date, self.original.date)

    def test_post_with_reason_still_uses_original_date(self):
        response = self.client.post(
            self.url, {"reversal_reason": "Custom reason"}
        )
        self.assertEqual(response.status_code, 302)
        self.original.refresh_from_db()
        self.assertEqual(self.original.reversed_by.date, self.original.date)
        self.assertIn("Custom reason", self.original.reversed_by.description)

    def test_locked_original_date_blocks_reversal(self):
        self.person.locked_through = datetime.date(2024, 1, 2)
        self.person.save()
        response = self.client.post(self.url, follow=True)
        self.assertEqual(response.status_code, 200)
        self.original.refresh_from_db()
        self.assertFalse(self.original.is_reversed)
        self.assertEqual(
            self.original.get_all_transactions()
            .filter(reversal_of__isnull=False)
            .count(),
            0,
        )
        self.assertContains(response, "Reversal failed")

    def test_reversal_date_cannot_be_different(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            self.original.reverse(
                officer=self.officer,
                date=datetime.date(2024, 1, 5),
                reason="Different date",
            )
        self.original.refresh_from_db()
        self.assertFalse(self.original.is_reversed)
