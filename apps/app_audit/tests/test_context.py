"""Tests for the provenance capture layer (``apps.app_audit.context``)."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, TestCase, override_settings

from apps.app_audit import context as provenance
from apps.app_audit.models import ActionTrace, SaveLog
from apps.app_audit.reasons import REASON_AUTO_PRODUCT, reason_text
from apps.app_audit.serialization import serialize_instance
from apps.app_entity.models.category import FinancialCategory


class SerializationTests(TestCase):
    def test_serialize_instance_is_json_safe(self):
        category = FinancialCategory(name="Feed", aspect="EXPENSE")
        shape = serialize_instance(category)
        json.dumps(shape)  # must not raise
        self.assertEqual(shape["name"], "Feed")
        self.assertEqual(shape["aspect"], "EXPENSE")
        self.assertNotIn("deleted_at", shape)

    def test_foreign_keys_serialized_without_query(self):
        relation = serialize_instance(FinancialCategory(name="X", aspect="A"))
        # No FKs on this model, but the shape must always be a dict.
        self.assertIsInstance(relation, dict)

    def test_secret_named_fields_are_masked(self):
        class _PasswordField:
            name = "password"
            is_relation = False
            many_to_many = False

            def value_from_object(self, obj):
                return "argon2$whatever"

        class _NameField:
            name = "name"
            is_relation = False
            many_to_many = False

            def value_from_object(self, obj):
                return "Officer"

        class _Meta:
            concrete_fields = [_PasswordField(), _NameField()]

        class _Obj:
            _meta = _Meta()

        shape = serialize_instance(_Obj())
        self.assertEqual(shape["password"], "<redacted>")
        self.assertEqual(shape["name"], "Officer")


class SanitizePayloadTests(TestCase):
    def test_redacted_and_unserializable_values(self):
        class _Bad:
            def __str__(self):
                raise RuntimeError("nope")

        request = SimpleNamespace(
            POST=SimpleNamespace(
                lists=lambda: [("password", ["s3cret"]), ("weird", [_Bad()])]
            ),
            FILES=None,
        )
        payload = provenance.sanitize_payload(request)
        self.assertEqual(payload["password"], ["<redacted>"])
        self.assertEqual(payload["weird"], ["<unserializable>"])

    def test_lists_exception_returns_empty_payload(self):
        class _Post:
            def lists(self):
                raise RuntimeError("no")

        request = SimpleNamespace(POST=_Post(), FILES=None)
        self.assertEqual(provenance.sanitize_payload(request), {})

    def test_file_names_recorded(self):
        request = SimpleNamespace(
            POST=SimpleNamespace(lists=lambda: []),
            FILES=SimpleNamespace(keys=lambda: ["doc", "img"]),
        )
        self.assertEqual(
            provenance.sanitize_payload(request)["__files__"], ["doc", "img"]
        )


class TraceLifecycleTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_get_current_trace_tracks_active_trace(self):
        self.assertIsNone(provenance.get_current_trace())
        trace = ActionTrace.objects.create(method="POST", path="/x/")
        token = provenance.set_trace(trace)
        try:
            self.assertEqual(provenance.get_current_trace(), trace)
        finally:
            provenance.reset_trace(token)
        self.assertIsNone(provenance.get_current_trace())

    @override_settings(FARM_TRACKING_ENABLED=False)
    def test_start_trace_disabled_returns_none(self):
        request = self.factory.post("/entities/", {})
        self.assertIsNone(provenance.start_trace(request))

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_set_root_guards(self):
        provenance.set_root(None)  # no active trace
        trace = ActionTrace.objects.create(method="POST", path="/x/")
        token = provenance.set_trace(trace)
        try:
            provenance.set_root(None)  # active trace, None obj
            provenance.set_root(object())  # obj without _meta
            self.assertEqual(trace.root_model, "")
        finally:
            provenance.reset_trace(token)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_finish_trace_with_root(self):
        category = FinancialCategory.objects.create(name="Rooted", aspect="EXPENSE")
        trace = ActionTrace.objects.create(method="POST", path="/x/")
        provenance.finish_trace(trace, root=category)
        trace.refresh_from_db()
        self.assertEqual(trace.status, "success")
        self.assertEqual(trace.root_model, "financialcategory")
        self.assertIsNotNone(trace.duration_ms)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_finish_trace_unsaved_trace_is_noop(self):
        provenance.finish_trace(ActionTrace(created_at="invalid"))
        self.assertEqual(ActionTrace.objects.count(), 0)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_finish_trace_swallows_save_failure(self):
        trace = ActionTrace.objects.create(method="POST", path="/x/")
        with patch.object(ActionTrace, "save", side_effect=RuntimeError("boom")):
            provenance.finish_trace(trace)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_record_save_skips_audit_models(self):
        provenance.record_save(ActionTrace(), "create")
        self.assertEqual(SaveLog.objects.count(), 0)


class RecordSaveTests(TestCase):
    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_records_every_save_with_new_shape(self):
        category = FinancialCategory.objects.create(name="Seeds", aspect="EXPENSE")
        logs = SaveLog.objects.filter(
            app_label="app_entity", model="financialcategory", object_id=str(category.pk)
        )
        self.assertEqual(logs.count(), 1)
        log = logs.get()
        self.assertEqual(log.kind, "create")
        self.assertFalse(log.is_derived)
        self.assertEqual(log.new_shape["name"], "Seeds")
        self.assertIsNone(log.trace)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_second_save_is_update(self):
        category = FinancialCategory.objects.create(name="Hay", aspect="EXPENSE")
        category.description = "bales"
        category.save()
        kinds = list(
            SaveLog.objects.filter(model="financialcategory").values_list("kind", flat=True)
        )
        self.assertEqual(kinds, ["create", "update"])

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_hard_delete_kind(self):
        category = FinancialCategory.objects.create(name="Salt", aspect="EXPENSE")
        category_pk = category.pk
        category.delete()
        delete_log = SaveLog.objects.filter(
            model="financialcategory", kind="hard_delete", object_id=str(category_pk)
        ).get()
        self.assertEqual(delete_log.new_shape["name"], "Salt")
        self.assertNotIn("deleted_at", delete_log.new_shape)
        self.assertIsNone(delete_log.trace_id)
        self.assertIsNone(delete_log.actor_id)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_derived_block_tags_role_and_reason(self):
        with provenance.derived("PRODUCT", REASON_AUTO_PRODUCT, origin="model"):
            FinancialCategory.objects.create(name="Mineral", aspect="EXPENSE")
        log = SaveLog.objects.filter(model="financialcategory").get()
        self.assertTrue(log.is_derived)
        self.assertEqual(log.role, "PRODUCT")
        self.assertEqual(log.reason_code, REASON_AUTO_PRODUCT)
        self.assertEqual(log.reason_text, reason_text(REASON_AUTO_PRODUCT))

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_trace_is_linked(self):
        trace = ActionTrace.objects.create(method="POST", path="/x/")
        token = provenance.set_trace(trace)
        try:
            FinancialCategory.objects.create(name="Linked", aspect="EXPENSE")
        finally:
            provenance.reset_trace(token)
        log = SaveLog.objects.filter(model="financialcategory").get()
        self.assertEqual(log.trace_id, trace.pk)

    @override_settings(FARM_TRACKING_ENABLED=False)
    def test_disabled_writes_nothing(self):
        FinancialCategory.objects.create(name="Ignored", aspect="EXPENSE")
        self.assertEqual(SaveLog.objects.count(), 0)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_audit_models_are_not_tracked(self):
        ActionTrace.objects.create(method="POST", path="/x/")
        SaveLog.objects.create(
            app_label="app_entity", model="financialcategory", object_id="1", kind="create"
        )
        self.assertEqual(SaveLog.objects.count(), 1)


class ReasonCatalogTests(TestCase):
    def test_known_and_unknown_codes(self):
        self.assertTrue(reason_text(REASON_AUTO_PRODUCT))
        self.assertEqual(reason_text("NOPE"), "")
        self.assertEqual(reason_text(""), "")
