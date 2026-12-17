"""Tests for the unauthenticated liveness endpoint and public pages."""

from django.test import SimpleTestCase, TestCase
from django.urls import reverse


class HealthCheckTests(SimpleTestCase):
    """The health probe must answer without authentication or a database."""

    def test_healthz_returns_ok_without_auth(self):
        response = self.client.get(reverse("healthz"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ok")


class PrivacyPolicyTests(TestCase):
    """The privacy policy must be reachable without login at a stable URL.

    It exists for Google OAuth branding (the backup remote's app cannot be
    published to Production without homepage/privacy URLs on an authorized
    domain), so it sits outside i18n_patterns: no language prefix, ever.
    TestCase (not SimpleTestCase) because the global context processors
    query the database.
    """

    def test_privacy_policy_is_public_at_fixed_url(self):
        response = self.client.get("/privacy/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Privacy Policy")
        self.assertContains(response, "Google Drive")

    def test_privacy_policy_reverse_matches_fixed_url(self):
        self.assertEqual(reverse("privacy_policy"), "/privacy/")
