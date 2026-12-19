"""Django-admin delete is banned for every model.

``has_delete_permission`` is False on every registered admin and inline
(shared ``NoDeleteModelAdminMixin`` plus a system check), so admin delete
URLs answer 403, the ``delete_selected`` action is absent, and rows stay
intact. Deletion happens only through code paths.
"""

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.checks import run_checks
from django.test import TestCase
from django.urls import reverse

from apps.app_base.admin_guard import NoDeleteModelAdminMixin
from apps.app_entity.models import Entity, EntityType

User = get_user_model()


class AdminDeleteBanTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="root", password="x", email="root@example.test"
        )
        self.client.force_login(self.superuser)
        self.entity = Entity.create(EntityType.PROJECT, name="Admin Delete Project")

    @staticmethod
    def _delete_url(model, pk):
        return reverse(
            f"admin:{model._meta.app_label}_{model._meta.model_name}_delete",
            args=[pk],
        )

    def test_entity_delete_url_is_forbidden(self):
        url = self._delete_url(Entity, self.entity.pk)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)
        response = self.client.post(url, {"post": "yes"})
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Entity.objects.filter(pk=self.entity.pk).exists())

    def test_every_registered_admin_denies_delete(self):
        for model, model_admin in admin.site._registry.items():
            self.assertFalse(
                model_admin.has_delete_permission(None),
                f"{model._meta.label} admin allows deletion",
            )
            for inline in getattr(model_admin, "inlines", []) or []:
                self.assertTrue(
                    issubclass(inline, NoDeleteModelAdminMixin)
                    or inline.has_delete_permission(None) is False,
                    f"inline {inline.__name__} allows deletion",
                )

    def test_delete_selected_action_absent(self):
        url = reverse(
            f"admin:{Entity._meta.app_label}_{Entity._meta.model_name}_changelist"
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Delete selected")

    def test_admin_delete_ban_system_check_passes(self):
        errors = run_checks()
        delete_errors = [e for e in errors if "delete" in e.id]
        self.assertEqual(delete_errors, [])
