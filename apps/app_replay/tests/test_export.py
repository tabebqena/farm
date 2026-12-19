"""Tests for bundle export: seed fingerprint, users, prelude and trace entries."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase

from apps.app_audit.models import ActionTrace, SaveLog, TraceStatus
from apps.app_entity.models import EntityType
from apps.app_entity.models.category import FinancialCategory
from apps.app_inventory.tests.general import make_entity, make_person_entity
from apps.app_replay import export


def make_trace(action, *, path="", payload=None, status=TraceStatus.SUCCESS, actor=None):
    return ActionTrace.objects.create(
        action=action,
        path=path or f"/en/{action}/",
        method="POST",
        payload=payload or {},
        status=status,
        actor=actor,
    )


def make_save(trace, model, object_id, kind="create", new_shape=None):
    app_label = "app_entity"
    return SaveLog.objects.create(
        trace=trace,
        app_label=app_label,
        model=model,
        object_id=str(object_id),
        kind=kind,
        new_shape=new_shape or {},
    )


class SeedFingerprintTests(TestCase):
    def test_only_seeded_models_from_untraced_logs(self):
        category = FinancialCategory.objects.create(name="Seed Feed", aspect="EXPENSE")
        SaveLog.objects.create(
            app_label="app_entity",
            model="financialcategory",
            object_id=str(category.pk),
            kind="create",
            new_shape={"name": "Seed Feed", "aspect": "EXPENSE"},
        )
        SaveLog.objects.create(
            app_label="app_entity",
            model="stakeholder",
            object_id="1",
            kind="create",
            new_shape={"role": "worker"},
        )
        seed = export.build_seed()
        self.assertEqual([row["model"] for row in seed["rows"]], [
            "app_entity.financialcategory"
        ])
        row = seed["rows"][0]
        self.assertEqual(row["natural_key"], ["Seed Feed"])
        self.assertEqual(row["source_pk"], str(category.pk))
        self.assertEqual(seed["fingerprint"], {
            "app_entity.financialcategory": ["app_entity.financialcategory:Seed Feed"]
        })

    def test_rows_without_natural_key_are_ignored(self):
        SaveLog.objects.create(
            app_label="app_entity",
            model="financialcategory",
            object_id="1",
            kind="create",
            new_shape={},
        )
        self.assertEqual(export.build_seed()["rows"], [])

    def test_seed_rows_carry_the_row_timestamps(self):
        category = FinancialCategory.objects.create(name="Seed Feed", aspect="EXPENSE")
        SaveLog.objects.create(
            app_label="app_entity",
            model="financialcategory",
            object_id=str(category.pk),
            kind="create",
            new_shape={"name": "Seed Feed", "aspect": "EXPENSE"},
        )
        row = export.build_seed()["rows"][0]
        self.assertEqual(row["created_at"], category.created_at.isoformat())
        self.assertEqual(row["updated_at"], category.updated_at.isoformat())
        self.assertNotIn("deleted_at", row)


class UserExportTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.officer = User.objects.create_user(username="officer", password="secret")
        group = Group.objects.create(name="reviewers")
        self.officer.groups.add(group)
        permission = Permission.objects.first()
        if permission is not None:
            self.officer.user_permissions.add(permission)

    def test_referenced_users_default_has_no_hash(self):
        rows = export.build_users({"officer"}, include_password_hashes=False)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["username"], "officer")
        self.assertIsNone(rows[0]["password_hash"])
        self.assertEqual(rows[0]["groups"], ["reviewers"])

    def test_hash_is_optional(self):
        rows = export.build_users({"officer"}, include_password_hashes=True)
        self.assertEqual(rows[0]["password_hash"], self.officer.password)

    def test_unknown_users_are_skipped(self):
        self.assertEqual(export.build_users({"ghost"}, include_password_hashes=False), [])

    def test_deactivated_users_are_exported_with_their_flag(self):
        ghost = get_user_model().objects.create_user(username="ghost", password="x")
        ghost.is_active = False
        ghost.save()
        rows = export.build_users({"ghost"}, include_password_hashes=False)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["is_active"])

    def test_rows_carry_the_audit_timestamps(self):
        rows = export.build_users({"officer"}, include_password_hashes=False)
        self.assertEqual(rows[0]["created_at"], self.officer.created_at.isoformat())
        self.assertEqual(rows[0]["updated_at"], self.officer.updated_at.isoformat())


class TraceEntryTests(TestCase):
    def test_payload_secrets_and_files_are_dropped(self):
        trace = make_trace(
            "person_create",
            payload={
                "csrfmiddlewaretoken": ["token"],
                "name": ["A"],
                "__files__": ["doc"],
            },
        )
        make_save(trace, "entity", 1)
        entry = export._trace_entry(trace)
        self.assertEqual(entry["payload"], {"name": ["A"]})
        self.assertEqual(entry["saves"][0]["model"], "app_entity.entity")

    def test_save_entries_carry_the_row_timestamps(self):
        trace = make_trace("person_create")
        make_save(
            trace,
            "entity",
            1,
            new_shape={
                "name": "Stamped",
                "created_at": "2020-01-01T00:00:00+00:00",
                "updated_at": "2020-01-02T00:00:00+00:00",
                "deleted_at": None,
            },
        )
        entry = export._trace_entry(trace)
        save = entry["saves"][0]
        self.assertEqual(save["created_at"], "2020-01-01T00:00:00+00:00")
        self.assertEqual(save["updated_at"], "2020-01-02T00:00:00+00:00")
        self.assertNotIn("deleted_at", save)

    def test_save_entries_without_timestamp_shape_omit_them(self):
        trace = make_trace("person_create")
        make_save(trace, "entity", 1, new_shape={"name": "Bare"})
        entry = export._trace_entry(trace)
        save = entry["saves"][0]
        self.assertIsNone(save["created_at"])
        self.assertIsNone(save["updated_at"])
        self.assertNotIn("deleted_at", save)

    def test_unsupported_view_is_flagged(self):
        trace = make_trace("no_such_view")
        make_save(trace, "entity", 1)
        self.assertFalse(export._trace_entry(trace)["supported"])

    def test_missing_rows_are_reported(self):
        trace = make_trace("person_create")
        make_save(trace, "entity", 999999)
        self.assertTrue(export._missing_saves(trace))

    def test_known_rows_are_not_missing(self):
        person = make_person_entity(name="Alive")
        trace = make_trace("person_create")
        make_save(trace, "entity", person.pk)
        self.assertEqual(export._missing_saves(trace), [])


class BuildBundleTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.officer = User.objects.create_user(username="officer", password="secret")

    def _person_trace(self, name="Bundle Person", **kwargs):
        trace = make_trace("person_create", actor=self.officer, **kwargs)
        person = make_person_entity(name=name)
        make_save(trace, "entity", person.pk, new_shape={"name": name})
        return trace

    def test_supported_trace_and_users(self):
        self._person_trace()
        doc = export.build_bundle()
        self.assertEqual(doc["format"], "farm.audit-replay")
        self.assertEqual(len(doc["traces"]), 1)
        self.assertEqual(doc["traces"][0]["actor"], "officer")
        self.assertEqual([row["username"] for row in doc["users"]], ["officer"])
        self.assertEqual(doc["source"]["trace_count"], 1)

    def test_failed_traces_are_excluded_by_default(self):
        self._person_trace(status=TraceStatus.FAILED)
        self.assertEqual(export.build_bundle()["traces"], [])
        included = export.build_bundle(include_failed=True)
        self.assertEqual(len(included["traces"]), 1)

    def test_admin_traces_can_be_excluded(self):
        self._person_trace(path="/en/admin/app_entity/entity/add/")
        doc = export.build_bundle(include_admin=False)
        self.assertEqual(doc["traces"], [])
        self.assertEqual(doc["skipped"][0]["reason"], "admin path excluded")

    def test_admin_user_management_traces_are_skipped(self):
        trace = make_trace(
            "admin:auth_user_add",
            path="/admin/auth/user/add/",
            actor=self.officer,
        )
        SaveLog.objects.create(
            trace=trace,
            app_label="auth",
            model="user",
            object_id="5",
            kind="create",
            new_shape={"username": "clerk"},
        )
        doc = export.build_bundle()
        self.assertEqual(doc["traces"], [])
        self.assertEqual(
            doc["skipped"][0]["reason"],
            "user state is covered by the bundle's users section",
        )
        self.assertEqual(doc["notes"]["user_state_skipped"], 1)

    def test_admin_user_traces_are_skipped_even_when_admin_is_excluded(self):
        trace = make_trace(
            "admin:auth_user_add",
            path="/admin/auth/user/add/",
            actor=self.officer,
        )
        SaveLog.objects.create(
            trace=trace,
            app_label="auth",
            model="user",
            object_id="5",
            kind="create",
            new_shape={"username": "clerk"},
        )
        doc = export.build_bundle(include_admin=False)
        self.assertEqual(doc["traces"], [])
        self.assertEqual(doc["skipped"][0]["reason"], "admin path excluded")

    def test_admin_traces_on_other_models_are_kept(self):
        self._person_trace(path="/admin/app_entity/entity/add/")
        doc = export.build_bundle()
        self.assertEqual(len(doc["traces"]), 1)
        self.assertEqual(doc["notes"]["user_state_skipped"], 0)

    def test_file_uploads_are_skipped(self):
        self._person_trace(payload={"__files__": ["doc"]})
        doc = export.build_bundle()
        self.assertEqual(doc["traces"], [])
        self.assertIn("file upload", doc["skipped"][0]["reason"])

    def test_hard_deleted_rows_are_skipped(self):
        trace = make_trace("person_create")
        make_save(trace, "entity", 999999)
        doc = export.build_bundle()
        self.assertEqual(doc["traces"], [])
        self.assertIn("hard-deleted", doc["skipped"][0]["reason"])

    def test_unsupported_views_are_skipped(self):
        trace = make_trace("no_such_view")
        make_save(trace, "entity", make_person_entity(name="X").pk)
        doc = export.build_bundle()
        self.assertEqual(doc["traces"], [])
        self.assertIn("no replay adapter", doc["skipped"][0]["reason"])

    def test_session_reconstruction_failure_is_skipped(self):
        trace = make_trace("purchase_submit")
        make_save(
            trace, "entity", make_person_entity(name="Setup").pk, kind="update"
        )
        doc = export.build_bundle()
        self.assertEqual(doc["traces"], [])
        self.assertIn("session reconstruction failed", doc["skipped"][0]["reason"])

    def test_prelude_carries_uncreated_dependencies(self):
        category = FinancialCategory.objects.create(name="Late Cat", aspect="EXPENSE")
        trace = make_trace("expense_create_view")
        make_save(
            trace,
            "operation",
            1,
            new_shape={"category": {"model": "app_entity.financialcategory", "pk": category.pk}},
        )
        doc = export.build_bundle()
        self.assertEqual(
            [row["model"] for row in doc["prelude"]],
            ["app_entity.financialcategory"],
        )
        self.assertEqual(doc["prelude"][0]["source_pk"], str(category.pk))
        self.assertEqual(doc["notes"]["unresolved_references"], [])

    def test_seeded_rows_are_not_prelude(self):
        category = FinancialCategory.objects.create(name="Seeded", aspect="EXPENSE")
        SaveLog.objects.create(
            app_label="app_entity",
            model="financialcategory",
            object_id=str(category.pk),
            kind="create",
            new_shape={"name": "Seeded", "aspect": "EXPENSE"},
        )
        trace = make_trace("expense_create_view")
        make_save(
            trace,
            "operation",
            1,
            new_shape={"category": {"model": "app_entity.financialcategory", "pk": category.pk}},
        )
        doc = export.build_bundle()
        self.assertEqual(doc["prelude"], [])

    def test_payload_references_are_prelude_candidates(self):
        project = make_entity(EntityType.PROJECT, name="Payload Project")
        trace = make_trace(
            "app_inventory_producttemplate_add",
            payload={"entities": [str(project.pk)]},
        )
        make_save(trace, "producttemplate", 1, new_shape={"name": "T"})
        doc = export.build_bundle()
        self.assertEqual([row["model"] for row in doc["prelude"]], ["app_entity.entity"])

    def test_missing_references_are_note(self):
        trace = make_trace(
            "app_inventory_producttemplate_add", payload={"entities": ["999999"]}
        )
        make_save(trace, "producttemplate", 1, new_shape={"name": "T"})
        doc = export.build_bundle()
        self.assertIn("app_entity.entity#999999 (not found)", doc["notes"]["unresolved_references"])

    def test_prelude_excludes_platform_models(self):
        trace = make_trace("operation_create_view", payload={"amount": ["1"]})
        make_save(
            trace,
            "operation",
            1,
            new_shape={
                "user": {"model": "auth.user", "pk": 1},
                "content_type": {"model": "contenttypes.contenttype", "pk": 1},
            },
        )
        doc = export.build_bundle()
        self.assertEqual(doc["prelude"], [])

    def test_users_all_option(self):
        get_user_model().objects.create_user(username="idle", password="x")
        self._person_trace()
        doc = export.build_bundle(users="all")
        self.assertEqual(
            sorted(row["username"] for row in doc["users"]), ["idle", "officer"]
        )

    def test_password_hashes_are_opt_in(self):
        self._person_trace()
        doc = export.build_bundle(include_password_hashes=True)
        self.assertTrue(doc["secrets"])
        self.assertIsNotNone(doc["users"][0]["password_hash"])
