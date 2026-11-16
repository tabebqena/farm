"""Tests for the action-trace middleware and the flush-on-first-save design.

A mutating request now only gets an ``ActionTrace`` when it actually writes a
tracked row: the middleware stashes a draft and the first ``record_save``
flushes it inside the same transaction as the business write.
"""

from unittest.mock import patch

from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.app_audit import context as provenance
from apps.app_audit.middleware import ActionTraceMiddleware
from apps.app_audit.models import ActionTrace, SaveLog
from apps.app_audit.reasons import REASON_AUTO_PRODUCT
from apps.app_entity.models.category import FinancialCategory


@override_settings(FARM_TRACKING_ENABLED=True)
class MiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_success_without_save_leaves_no_trace(self):
        def view(request):
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/entities/", {"name": "x"})
        response = middleware(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ActionTrace.objects.count(), 0)
        self.assertEqual(SaveLog.objects.count(), 0)

    def test_exception_before_save_leaves_no_trace(self):
        def view(request):
            raise ValueError("boom")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/entities/", {})
        with self.assertRaises(ValueError):
            middleware(request)
        self.assertEqual(ActionTrace.objects.count(), 0)

    def test_get_request_is_not_traced(self):
        def view(request):
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        middleware(self.factory.get("/entities/"))
        self.assertEqual(ActionTrace.objects.count(), 0)

    def test_first_save_flushes_trace_with_payload(self):
        def view(request):
            FinancialCategory.objects.create(name="Traced", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/entities/", {"name": "x"})
        middleware(request)
        trace = ActionTrace.objects.get()
        self.assertEqual(trace.status, "success")
        self.assertEqual(trace.method, "POST")
        self.assertEqual(trace.payload["name"], ["x"])
        self.assertIsNotNone(trace.duration_ms)
        log = SaveLog.objects.get(model="financialcategory")
        self.assertEqual(log.trace_id, trace.pk)

    def test_subsequent_saves_reuse_the_same_trace(self):
        def view(request):
            category = FinancialCategory.objects.create(name="A", aspect="EXPENSE")
            category.description = "updated"
            category.save()
            FinancialCategory.objects.create(name="B", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/entities/", {})
        middleware(request)
        trace = ActionTrace.objects.get()
        saves = SaveLog.objects.filter(model="financialcategory")
        self.assertEqual(saves.count(), 3)
        self.assertEqual(set(saves.values_list("trace_id", flat=True)), {trace.pk})

    def test_trace_stores_resolved_view_name_and_kwargs(self):
        def view(request):
            FinancialCategory.objects.create(name="V", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post(reverse("entity_detail", kwargs={"pk": 7}))
        middleware(request)
        trace = ActionTrace.objects.get()
        self.assertEqual(trace.action, "entity_detail")
        self.assertEqual(trace.view_kwargs, {"pk": "7"})

    def test_trace_captures_forwarded_ip(self):
        def view(request):
            FinancialCategory.objects.create(name="IP", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post(
            "/entities/", {}, HTTP_X_FORWARDED_FOR="1.2.3.4, 5.6.7.8"
        )
        middleware(request)
        self.assertEqual(ActionTrace.objects.get().ip, "1.2.3.4")

    def test_trace_redacts_secret_payload_keys(self):
        def view(request):
            FinancialCategory.objects.create(name="R", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/entities/", {"password": "s3cret"})
        middleware(request)
        self.assertEqual(ActionTrace.objects.get().payload["password"], ["<redacted>"])

    def test_trace_records_uploaded_file_names(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        def view(request):
            FinancialCategory.objects.create(name="F", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post(
            "/entities/", {"doc": SimpleUploadedFile("doc.txt", b"data")}
        )
        middleware(request)
        self.assertEqual(ActionTrace.objects.get().payload["__files__"], ["doc"])

    def test_unresolvable_path_keeps_blank_action(self):
        def view(request):
            FinancialCategory.objects.create(name="U", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/no/such/route/")
        middleware(request)
        trace = ActionTrace.objects.get()
        self.assertEqual(trace.action, "")
        self.assertEqual(trace.view_kwargs, {})

    def test_rollback_removes_trace_with_the_writes(self):
        from django.db import transaction

        def view(request):
            with transaction.atomic():
                FinancialCategory.objects.create(name="Gone", aspect="EXPENSE")
                raise ValueError("boom")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/entities/", {})
        with self.assertRaises(ValueError):
            middleware(request)
        self.assertEqual(ActionTrace.objects.count(), 0)
        self.assertEqual(SaveLog.objects.count(), 0)
        self.assertFalse(FinancialCategory.objects.filter(name="Gone").exists())

    def test_trace_insert_failure_rolls_back_the_business_write(self):
        def view(request):
            FinancialCategory.objects.create(name="RolledBack", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        request = self.factory.post("/entities/", {})
        with patch(
            "apps.app_audit.models.ActionTrace.objects.create",
            side_effect=RuntimeError("audit down"),
        ):
            with self.assertRaises(RuntimeError):
                middleware(request)
        self.assertFalse(
            FinancialCategory.objects.filter(name="RolledBack").exists()
        )
        self.assertEqual(ActionTrace.objects.count(), 0)
        self.assertEqual(SaveLog.objects.count(), 0)

    def test_derived_saves_flow_through_middleware(self):
        def view(request):
            with provenance.derived("PRODUCT", REASON_AUTO_PRODUCT):
                category = FinancialCategory.objects.create(
                    name="Auto", aspect="EXPENSE"
                )
            provenance.set_root(category)
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        middleware(self.factory.post("/entities/", {}))
        trace = ActionTrace.objects.get()
        log = SaveLog.objects.get(model="financialcategory")
        self.assertTrue(log.is_derived)
        self.assertEqual(log.trace_id, trace.pk)
        self.assertEqual(trace.root_model, "financialcategory")

    @override_settings(FARM_TRACKING_ENABLED=False)
    def test_disabled_middleware_is_passthrough(self):
        def view(request):
            FinancialCategory.objects.create(name="Untracked", aspect="EXPENSE")
            return HttpResponse("ok")

        middleware = ActionTraceMiddleware(view)
        middleware(self.factory.post("/entities/", {}))
        self.assertEqual(ActionTrace.objects.count(), 0)
        self.assertEqual(SaveLog.objects.count(), 0)
