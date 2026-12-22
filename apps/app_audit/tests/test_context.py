"""Tests for the DB_Event capture layer."""

import json
from types import SimpleNamespace

from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.app_audit import context as provenance
from apps.app_audit.models import DB_Event, DBEventAction, AuditRevision
from apps.app_audit.reasons import REASON_AUTO_PRODUCT, reason_text
from apps.app_audit.serialization import serialize_instance
from apps.app_entity.models.category import FinancialCategory


class SerializationTests(TestCase):
    def test_serialize_instance_is_json_safe(self):
        category = FinancialCategory(name="Feed", aspect="EXPENSE")
        shape = serialize_instance(category)
        json.dumps(shape)
        self.assertEqual(shape["name"], "Feed")
        self.assertEqual(shape["aspect"], "EXPENSE")
        self.assertNotIn("deleted_at", shape)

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


@override_settings(FARM_TRACKING_ENABLED=True)
class RecordSaveTests(TestCase):
    def test_start_request_disabled_returns_none(self):
        with override_settings(FARM_TRACKING_ENABLED=False):
            request = RequestFactory().post("/entities/", {})
            self.assertIsNone(provenance.start_trace(request))

    def test_records_every_save_with_new_state(self):
        category = FinancialCategory.objects.create(name="Seeds", aspect="EXPENSE")
        events = DB_Event.objects.filter(
            app_label="app_entity",
            model="financialcategory",
            object_id=str(category.pk),
        )
        self.assertEqual(events.count(), 1)
        event = events.get()
        self.assertEqual(event.action, DBEventAction.CREATE)
        self.assertFalse(event.is_derived)
        self.assertEqual(event.new_state["name"], "Seeds")
        self.assertEqual(event.request_id, "")
        self.assertTrue(event.state_hash)

    def test_second_save_is_update(self):
        category = FinancialCategory.objects.create(name="Hay", aspect="EXPENSE")
        category.description = "bales"
        category.save()
        actions = list(
            DB_Event.objects.filter(model="financialcategory")
            .order_by("pk")
            .values_list("action", flat=True)
        )
        self.assertEqual(actions, ["create", "update"])

    def test_hard_delete_event_keeps_pre_delete_state(self):
        category = FinancialCategory.objects.create(name="Salt", aspect="EXPENSE")
        category_pk = category.pk
        category.delete()
        event = DB_Event.objects.get(
            model="financialcategory",
            action=DBEventAction.DELETE,
            object_id=str(category_pk),
        )
        self.assertEqual(event.old_state["name"], "Salt")
        self.assertEqual(event.new_state, {})
        self.assertEqual(event.request_id, "")
        self.assertIsNone(event.actor_id)

    def test_derived_block_tags_role_and_reason(self):
        with provenance.derived("PRODUCT", REASON_AUTO_PRODUCT, origin="model"):
            FinancialCategory.objects.create(name="Mineral", aspect="EXPENSE")
        event = DB_Event.objects.filter(model="financialcategory").get()
        self.assertTrue(event.is_derived)
        self.assertEqual(event.role, "PRODUCT")
        self.assertEqual(event.reason_code, REASON_AUTO_PRODUCT)
        self.assertEqual(event.reason_text, reason_text(REASON_AUTO_PRODUCT))

    def test_request_context_links_request_id_and_actor(self):
        ctx = {"request_id": "req-123", "actor_id": None}
        token = provenance.set_request(ctx)
        try:
            FinancialCategory.objects.create(name="Linked", aspect="EXPENSE")
        finally:
            provenance.reset_request(token)
        event = DB_Event.objects.filter(model="financialcategory").get()
        self.assertEqual(event.request_id, "req-123")

    def test_revision_is_linked(self):
        revision = AuditRevision.objects.create(git_commit="abc")
        FinancialCategory.objects.create(name="Revised", aspect="EXPENSE")
        event = DB_Event.objects.filter(model="financialcategory").get()
        self.assertEqual(event.revision_id, revision.pk)

    def test_disabled_writes_nothing(self):
        with override_settings(FARM_TRACKING_ENABLED=False):
            FinancialCategory.objects.create(name="Ignored", aspect="EXPENSE")
        self.assertEqual(DB_Event.objects.count(), 0)

    def test_suppress_events_context(self):
        with provenance.suppress_events():
            FinancialCategory.objects.create(name="Suppressed", aspect="EXPENSE")
        self.assertEqual(DB_Event.objects.count(), 0)


class ReasonCatalogTests(TestCase):
    def test_known_and_unknown_codes(self):
        self.assertTrue(reason_text(REASON_AUTO_PRODUCT))
        self.assertEqual(reason_text("NOPE"), "")
        self.assertEqual(reason_text(""), "")
