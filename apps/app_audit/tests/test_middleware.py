"""Tests for the capped file request trace middleware and DB_Event linkage."""

import json
import tempfile
from pathlib import Path

from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings

from apps.app_audit.middleware import RequestTraceFileMiddleware, request_trace_path
from apps.app_audit.models import ActionTrace, DB_Event, SaveLog
from apps.app_entity.models.category import FinancialCategory


class RequestTraceFileMiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "request_traces.jsonl"
        self.override = override_settings(
            FARM_TRACKING_ENABLED=True,
            FARM_REQUEST_TRACE_ENABLED=True,
            FARM_REQUEST_TRACE_PATH=str(self.path),
            FARM_REQUEST_TRACE_MAX_BYTES=2000,
            FARM_REQUEST_TRACE_BACKUPS=2,
        )
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        self.tmp.cleanup()

    def _lines(self):
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_successful_request_is_logged_and_links_db_event(self):
        def view(request):
            FinancialCategory.objects.create(name="Traced", aspect="EXPENSE")
            return HttpResponse("ok")

        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(
            username="trace_officer", password="pw"
        )
        request = self.factory.post("/entities/", {"name": "x"})
        request.user = user
        response = RequestTraceFileMiddleware(view)(request)
        self.assertEqual(response.status_code, 200)
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        record = lines[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["actor_id"], user.pk)
        self.assertEqual(record["payload"]["name"], ["x"])
        self.assertIsNotNone(record["request_id"])
        event = DB_Event.objects.get(model="financialcategory")
        self.assertEqual(event.request_id, record["request_id"])
        self.assertEqual(event.actor_id, user.pk)
        # Legacy tables are not written any more.
        self.assertEqual(ActionTrace.objects.count(), 0)
        self.assertEqual(SaveLog.objects.count(), 0)

    def test_get_success_is_logged_too(self):
        middleware = RequestTraceFileMiddleware(lambda request: HttpResponse("ok"))
        middleware(self.factory.get("/entities/"))
        self.assertEqual(len(self._lines()), 1)

    def test_failed_request_is_not_logged(self):
        middleware = RequestTraceFileMiddleware(
            lambda request: HttpResponse("bad", status=400)
        )
        middleware(self.factory.get("/entities/"))
        self.assertEqual(self._lines(), [])

    def test_auth_paths_are_not_logged(self):
        middleware = RequestTraceFileMiddleware(lambda request: HttpResponse("ok"))
        for path in ("/login/", "/logout/", "/auth/password/change/", "/en/login/"):
            middleware(self.factory.post(path, {}))
        self.assertEqual(self._lines(), [])

    def test_redacts_secret_payload_keys(self):
        middleware = RequestTraceFileMiddleware(lambda request: HttpResponse("ok"))
        middleware(self.factory.post("/entities/", {"password": "s3cret"}))
        self.assertEqual(self._lines()[0]["payload"]["password"], ["<redacted>"])

    def test_rotation_caps_file_size(self):
        middleware = RequestTraceFileMiddleware(lambda request: HttpResponse("ok"))
        for _ in range(20):
            middleware(self.factory.post("/entities/?x=1234567890", {"a": "b"}))
        self.assertTrue(request_trace_path().exists())
        self.assertTrue(Path(str(self.path) + ".1").exists())
        # Current file stays under the cap after rotation.
        self.assertLessEqual(self.path.stat().st_size, 2000)
