"""Tests for the custom user model (``app_base.User`` = AbstractUser + BaseModel).

Covers the manager pairing (active-only default, all-rows fallback), the
authentication semantics of soft deletion, validated saves and the audit
timestamps.
"""

from django.contrib.auth import authenticate, get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

User = get_user_model()


class UserManagerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="officer", password="pass123")

    def test_create_user_via_default_manager(self):
        self.assertEqual(self.user.username, "officer")
        self.assertIsNone(self.user.deleted_at)
        self.assertIsNotNone(self.user.created_at)
        self.assertIsNotNone(self.user.updated_at)
        self.assertTrue(self.user.has_usable_password())

    def test_create_superuser_via_default_manager(self):
        admin = User.objects.create_superuser(username="root", password="pass123")
        self.assertTrue(admin.is_superuser)
        self.assertTrue(admin.is_staff)

    def test_soft_deleted_user_is_hidden_and_cannot_authenticate(self):
        self.user.delete()
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertTrue(User.all_objects.filter(pk=self.user.pk).exists())
        self.assertIsNotNone(User.all_objects.get(pk=self.user.pk).deleted_at)
        # The backend's get_user/get_by_natural_key run through `objects`.
        self.assertIsNone(authenticate(username="officer", password="pass123"))

    def test_get_by_natural_key_sees_only_live_users(self):
        self.user.delete()
        with self.assertRaises(User.DoesNotExist):
            User.objects.get_by_natural_key("officer")

    def test_soft_deleted_username_stays_reserved_by_the_database(self):
        self.user.delete()
        replacement = User(username="officer")
        replacement.set_unusable_password()
        # The active-only manager cannot see the deleted twin, so validation
        # passes — but the DB-level unique constraint still rejects the insert.
        with self.assertRaises(IntegrityError):
            replacement.save()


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
