"""Tests for the admin Markdown export download.

The admin index carries a "Database export" card that streams the same
NotebookLLM Markdown document the ``export_markdown`` command writes, and only
staff users may fetch it.
"""

from django.test import TestCase
from django.urls import reverse

from apps.app_base.models import User


class AdminMarkdownExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(
            username="export_admin", password="testpass", email="admin@example.test"
        )
        cls.staff = User.objects.create_user(
            username="export_staff", password="testpass", is_staff=True
        )
        cls.regular = User.objects.create_user(
            username="export_regular", password="testpass"
        )

    def test_admin_index_offers_the_download_link(self):
        self.client.force_login(self.superuser)

        response = self.client.get(reverse("admin:index"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("admin_export_markdown"))
        self.assertContains(response, "Download Markdown")

    def test_staff_member_downloads_the_markdown_document(self):
        self.client.force_login(self.staff)

        response = self.client.get(reverse("admin_export_markdown"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/markdown; charset=utf-8")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertRegex(
            response["Content-Disposition"],
            r'filename="farm-database-\d{8}-\d{4}\.md"',
        )

        document = response.content.decode("utf-8")
        self.assertTrue(document.startswith("# Farm Financial Database"))
        self.assertIn("## app_entity — App_Entity", document)
        # Same defaults as the command: provenance and framework tables stay out.
        self.assertNotIn("## app_audit", document)
        self.assertNotIn("## auth —", document)

    def test_only_get_is_allowed(self):
        self.client.force_login(self.staff)

        response = self.client.post(reverse("admin_export_markdown"))

        self.assertEqual(response.status_code, 405)

    def test_anonymous_user_is_redirected_to_the_admin_login(self):
        response = self.client.get(reverse("admin_export_markdown"))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("admin:login"), response["Location"])

    def test_non_staff_user_cannot_download(self):
        self.client.force_login(self.regular)

        response = self.client.get(reverse("admin_export_markdown"))

        self.assertEqual(response.status_code, 302)
