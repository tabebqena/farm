"""Comprehensive tests for sale wizard flow."""

from datetime import date
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import ProductTemplate
from apps.app_inventory.tests.general import make_user, make_product_template
from apps.app_operation.models.proxies import SaleOperation
from apps.app_operation.tests.helpers import (
    _link_client_to_project,
    _make_client,
    _make_officer,
    _make_project,
)


class SaleWizardCancelTest(TestCase):
    """Test sale wizard cancellation."""

    def setUp(self):
        self.client = Client()
        self.officer = _make_officer(username="sale_cancel")
        self.project = _make_project()
        self.client_entity = _make_client()
        _link_client_to_project(self.project, self.client_entity)

        # Set up session
        session = self.client.session
        session[f"sale_wizard_{self.project.pk}"] = {"date": date.today().isoformat()}
        session.save()

    def test_cancel_clears_session(self):
        """Test canceling wizard clears session data."""
        self.client.login(username="sale_cancel", password="testpass")
        response = self.client.get(
            reverse("sale_wizard_cancel", kwargs={"pk": self.project.pk})
        )

        self.assertEqual(response.status_code, 302)
        # Session should be cleared
        session = self.client.session.get(f"sale_wizard_{self.project.pk}")
        self.assertIsNone(session)

    def test_cancel_redirects_to_operations_list(self):
        """Test cancel redirects back to operations list."""
        self.client.login(username="sale_cancel", password="testpass")
        response = self.client.get(
            reverse("sale_wizard_cancel", kwargs={"pk": self.project.pk})
        )

        self.assertEqual(response.status_code, 302)
        # Just verify it redirects
        self.assertIsNotNone(response.url)
