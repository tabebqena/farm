"""Read-only access tests.

A staff account is an operator (writer). Every other authenticated account is
read-only: :class:`farm.middlewares.ReadOnlyMiddleware` rejects its unsafe
requests, while self-service writes (profile, password, notes, language,
login/logout) stay available. The UI hides ledger write controls from it.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_note.models import Note

User = get_user_model()


class ReadOnlyAccessTests(TestCase):
    """Server-side read-only enforcement and the self-service allowlist."""

    def setUp(self):
        self.reader = User.objects.create_user(
            username="reader", password="testpass", is_staff=False
        )
        self.writer = User.objects.create_user(
            username="writer", password="testpass", is_staff=True
        )
        self.person = Entity.create(EntityType.PERSON, name="Read Only Person")

    def login_reader(self):
        self.assertTrue(self.client.login(username="reader", password="testpass"))

    def login_writer(self):
        self.assertTrue(self.client.login(username="writer", password="testpass"))

    # ------------------------------------------------------------------
    # Capability predicate
    # ------------------------------------------------------------------

    def test_can_write_matches_staff_status(self):
        self.assertFalse(self.reader.can_write)
        self.assertTrue(self.reader.is_read_only)
        self.assertTrue(self.writer.can_write)
        self.assertFalse(self.writer.is_read_only)

    # ------------------------------------------------------------------
    # Reads stay open
    # ------------------------------------------------------------------

    def test_reader_can_view_entity_list(self):
        self.login_reader()
        response = self.client.get(reverse("entity_list"))
        self.assertEqual(response.status_code, 200)

    def test_reader_can_view_entity_detail(self):
        self.login_reader()
        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.person.pk})
        )
        self.assertEqual(response.status_code, 200)

    # ------------------------------------------------------------------
    # Ledger writes are refused
    # ------------------------------------------------------------------

    def test_reader_cannot_create_person(self):
        self.login_reader()
        before = Entity.objects.count()
        response = self.client.post(
            reverse("person_create"), {"name": "Sneaky Person"}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Entity.objects.count(), before)

    def test_reader_cannot_edit_person(self):
        self.login_reader()
        response = self.client.post(
            reverse("person_edit", kwargs={"pk": self.person.pk}),
            {"name": "Renamed", "start_date": "2026-01-01", "active": "on"},
        )
        self.assertEqual(response.status_code, 403)
        self.person.refresh_from_db()
        self.assertEqual(self.person.name, "Read Only Person")

    def test_reader_cannot_create_operation(self):
        self.login_reader()
        response = self.client.post(
            reverse(
                "operation_create_view",
                kwargs={"pk": self.person.pk, "op_type": "loan"},
            ),
            {},
        )
        self.assertEqual(response.status_code, 403)

    def test_reader_cannot_upload_entity_file(self):
        self.login_reader()
        response = self.client.post(
            reverse("entity_file_upload", kwargs={"pk": self.person.pk}), {}
        )
        self.assertEqual(response.status_code, 403)

    def test_reader_post_to_unknown_url_is_404(self):
        """Unresolvable paths are left to Django's normal 404 handling."""
        self.login_reader()
        response = self.client.post("/this-path-does-not-exist/")
        self.assertEqual(response.status_code, 404)

    # ------------------------------------------------------------------
    # Self-service writes remain available
    # ------------------------------------------------------------------

    def test_reader_can_update_own_profile(self):
        self.login_reader()
        response = self.client.post(
            reverse("profile_edit"),
            {"first_name": "Read", "last_name": "Only", "email": "reader@test.com"},
        )
        self.assertEqual(response.status_code, 302)
        self.reader.refresh_from_db()
        self.assertEqual(self.reader.first_name, "Read")
        self.assertEqual(self.reader.email, "reader@test.com")

    def test_reader_can_open_password_change_form(self):
        self.login_reader()
        response = self.client.get(reverse("password_change"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Change Password")

    def test_reader_can_change_password(self):
        self.login_reader()
        response = self.client.post(
            reverse("password_change"),
            {
                "old_password": "testpass",
                "new_password1": "brand-new-pass-123",
                "new_password2": "brand-new-pass-123",
            },
        )
        self.assertRedirects(response, reverse("password_change_done"))

    def test_reader_can_create_note(self):
        self.login_reader()
        response = self.client.post(
            reverse("note_create"),
            {
                "title": "Reader note",
                "body": "Read-only accounts may still write notes.",
                "scope": "app",
                "project": "",
                "visibility": "private",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Note.objects.filter(title="Reader note", author=self.reader).exists()
        )

    def test_reader_can_switch_language(self):
        self.login_reader()
        response = self.client.post(
            reverse("set_language"), {"language": "en", "next": reverse("entity_list")}
        )
        self.assertEqual(response.status_code, 302)

    def test_reader_can_logout(self):
        self.login_reader()
        response = self.client.post(reverse("logout"))
        self.assertEqual(response.status_code, 302)

    # ------------------------------------------------------------------
    # Staff keep their full access
    # ------------------------------------------------------------------

    def test_writer_can_create_person(self):
        self.login_writer()
        response = self.client.post(
            reverse("person_create"),
            {"name": "Written Person", "start_date": "2026-01-01", "active": "on"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Entity.objects.filter(name="Written Person").exists())

    # ------------------------------------------------------------------
    # UI hides write controls from read-only accounts
    # ------------------------------------------------------------------

    def test_reader_entity_list_hides_create_controls(self):
        self.login_reader()
        response = self.client.get(reverse("entity_list"))
        self.assertNotContains(response, "Create New")
        self.assertFalse(response.context["can_write"])

    def test_writer_entity_list_shows_create_controls(self):
        self.login_writer()
        response = self.client.get(reverse("entity_list"))
        self.assertContains(response, "Create New")
        self.assertTrue(response.context["can_write"])

    def test_reader_entity_detail_hides_edit_links(self):
        self.login_reader()
        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.person.pk})
        )
        self.assertNotContains(
            response, reverse("person_edit", kwargs={"pk": self.person.pk})
        )
        titles = [item["title"] for item in response.context["related_views"]]
        self.assertNotIn("Edit", titles)

    def test_writer_entity_detail_shows_edit_links(self):
        self.login_writer()
        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.person.pk})
        )
        self.assertContains(
            response, reverse("person_edit", kwargs={"pk": self.person.pk})
        )
        titles = [item["title"] for item in response.context["related_views"]]
        self.assertIn("Edit", titles)
