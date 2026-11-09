"""POST behavior for the generic operation create view.

Covers the two success redirects: the default detail redirect and the
``save_and_add_another`` redirect back to a fresh create form.
"""

from datetime import date

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.tests.general import make_user
from apps.app_operation.models.proxies import CashInjectionOperation


class OperationCreateViewRedirectTests(TestCase):
    """Success redirects for ``OperationCreateView.post``."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_add_another", is_staff=True)
        self.client.login(username="officer_add_another", password="testpass")
        Entity.create(EntityType.WORLD)
        self.person = Entity.create(EntityType.PERSON, name="Receiver")
        self.url = reverse(
            "operation_create_view",
            kwargs={"pk": self.person.pk, "op_type": "cash-injection"},
        )

    def _post(self, **extra):
        data = {
            "date": date.today().isoformat(),
            "description": "Add another test",
            "amount": "100.00",
        }
        data.update(extra)
        return self.client.post(self.url, data)

    def test_save_and_add_another_redirects_back_to_create_form(self):
        """The flag creates the operation and returns to a fresh create form."""
        response = self._post(save_and_add_another="1")

        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertTrue(
            CashInjectionOperation.objects.filter(destination=self.person).exists()
        )

    def test_plain_record_redirects_to_operation_detail(self):
        """Without the flag the operation is recorded and the detail page opens."""
        response = self._post()

        op = CashInjectionOperation.objects.get(destination=self.person)
        self.assertRedirects(
            response,
            reverse("operation_detail_view", kwargs={"pk": op.pk}),
            fetch_redirect_response=False,
        )
