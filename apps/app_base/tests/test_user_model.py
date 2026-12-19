"""Tests for the custom user model (``app_base.User`` = AbstractUser + BaseModel).

Covers the SafeQuerySet-guarded manager, deactivation semantics (users are
never deleted), validated saves and the audit timestamps.
"""

from django.contrib.auth import authenticate, get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

User = get_user_model()


class UserManagerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="officer", password="pass123")

    def test_create_user_via_default_manager(self):
        self.assertEqual(self.user.username, "officer")
        self.assertFalse(hasattr(self.user, "deleted_at"))
        self.assertIsNotNone(self.user.created_at)
        self.assertIsNotNone(self.user.updated_at)
        self.assertTrue(self.user.has_usable_password())

    def test_create_superuser_via_default_manager(self):
        admin = User.objects.create_superuser(username="root", password="pass123")
        self.assertTrue(admin.is_superuser)
        self.assertTrue(admin.is_staff)

    def test_delete_user_raises_deactivate_instead(self):
        with self.assertRaises(ValidationError) as ctx:
            self.user.delete()
        self.assertIn("deactivate", str(ctx.exception).lower())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_deactivated_user_cannot_authenticate(self):
        self.user.is_active = False
        self.user.save()
        self.assertIsNone(authenticate(username="officer", password="pass123"))
        # The row still exists and can be reactivated.
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_get_by_natural_key_sees_user(self):
        self.assertEqual(User.objects.get_by_natural_key("officer"), self.user)

    def test_username_stays_reserved_while_user_exists(self):
        replacement = User(username="officer")
        replacement.set_unusable_password()
        with self.assertRaises(Exception):
            replacement.save()

    def test_user_queryset_update_is_blocked(self):
        """SafeQuerySet guards survive the manager collapse."""
        with self.assertRaises(NotImplementedError):
            User.objects.filter(pk=self.user.pk).update(is_active=False)


class UserSaveTests(TestCase):
    def test_save_runs_full_clean(self):
        bad = User(username="bad", email="not-an-email")
        bad.set_unusable_password()
        with self.assertRaises(ValidationError):
            bad.save()

    def test_partial_last_login_save_passes_validation(self):
        user = User.objects.create_user(username="login", password="pass123")
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
        user.refresh_from_db()
        self.assertIsNotNone(user.last_login)

    def test_updated_at_advances_on_update(self):
        user = User.objects.create_user(username="stamp", password="pass123")
        original = user.updated_at
        user.email = "stamp@example.com"
        user.save()
        user.refresh_from_db()
        self.assertGreaterEqual(user.updated_at, original)
