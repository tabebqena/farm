"""Every project model is exposed by the Django admin.

These tests pin the "all models in the admin" contract: adding a project model
without an ``admin.py`` registration fails here.
"""

from django.apps import apps
from django.contrib import admin
from django.test import TestCase
from django.urls import reverse

from apps.app_adjustment.models import InvoiceItemAdjustment
from apps.app_base.models import User
from apps.app_entity.models import ContactInfo
from apps.app_inventory.models import InventoryMovementLine, InvoiceItem
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import (
    CorrectionOperation,
    PurchaseOperation,
)
from apps.app_replay.models import ReplayRun


class AdminRegistrationTests(TestCase):
    """All project models, proxies included, are registered in the admin."""

    def test_every_project_model_is_registered(self):
        missing = [
            model._meta.label
            for model in apps.get_models()
            if model._meta.app_label.startswith("app_")
            and model not in admin.site._registry
        ]

        self.assertEqual(missing, [], f"Models missing from admin: {missing}")

    def test_admin_index_lists_newly_registered_models(self):
        superuser = User.objects.create_superuser(
            username="admin_registration",
            password="testpass",
            email="admin@example.test",
        )
        self.client.force_login(superuser)

        response = self.client.get(reverse("admin:index"))

        self.assertEqual(response.status_code, 200)
        for model in (
            ContactInfo,
            InvoiceItem,
            InventoryMovementLine,
            InvoiceItemAdjustment,
            ReplayRun,
        ):
            url = reverse(
                f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist"
            )
            self.assertContains(response, url)

    def test_proxy_admins_cover_their_operation_types(self):
        purchase_admin = admin.site._registry[PurchaseOperation]
        self.assertEqual(
            purchase_admin.operation_types, (OperationType.PURCHASE,)
        )

        correction_admin = admin.site._registry[CorrectionOperation]
        self.assertEqual(
            set(correction_admin.operation_types),
            {OperationType.CORRECTION_CREDIT, OperationType.CORRECTION_DEBIT},
        )

    def test_replay_run_admin_is_read_only(self):
        replay_admin = admin.site._registry[ReplayRun]

        self.assertFalse(replay_admin.has_add_permission(None))
        self.assertFalse(replay_admin.has_change_permission(None))
        self.assertFalse(replay_admin.has_delete_permission(None))

    def test_every_admin_changelist_loads(self):
        superuser = User.objects.create_superuser(
            username="admin_changelists",
            password="testpass",
            email="admin@example.test",
        )
        self.client.force_login(superuser)

        failures = []
        for model in admin.site._registry:
            if not model._meta.app_label.startswith("app_"):
                continue
            url = reverse(
                f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist"
            )
            response = self.client.get(url)
            if response.status_code != 200:
                failures.append((model._meta.label, response.status_code))

        self.assertEqual(failures, [], f"Admin changelists that failed: {failures}")
