"""Tests for the replay engine (``apps.app_replay.replay``)."""

import datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.app_audit.models import ActionTrace, SaveLog
from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import FinancialCategory
from apps.app_inventory.tests.general import make_entity, make_person_entity, make_user
from apps.app_replay import adapters, bundle, export, replay
from apps.app_replay.models import ReplayRun

NOW = "2026-01-01T00:00:00+00:00"


def empty_doc(**overrides):
    doc = {
        "format": bundle.FORMAT,
        "version": bundle.VERSION,
        "seed": {"rows": [], "fingerprint": {}},
        "users": [],
        "prelude": [],
        "traces": [],
        "skipped": [],
    }
    doc.update(overrides)
    return doc


def trace_entry(source_id=1, *, view="person_create", payload=None, saves=None, **extra):
    entry = {
        "source_id": source_id,
        "created_at": NOW,
        "method": "POST",
        "path": f"/en/{view}/",
        "view_name": view,
        "view_kwargs": {},
        "actor": None,
        "status": "success",
        "payload": payload or {},
        "saves": saves or [],
        "supported": True,
    }
    entry.update(extra)
    return entry


class TargetCheckTests(TestCase):
    def test_existing_traces_block_replay(self):
        ActionTrace.objects.create(action="x", payload={}, status="success")
        with self.assertRaises(replay.ReplayError):
            replay.replay_bundle(empty_doc())

    def test_allow_existing_skips_the_check(self):
        ActionTrace.objects.create(action="x", payload={}, status="success")
        report = replay.replay_bundle(empty_doc(), allow_existing=True, dry_run=True)
        self.assertTrue(report.ok)


class SeedMappingTests(TestCase):
    def test_seed_rows_are_mapped_by_natural_key(self):
        category = FinancialCategory.objects.create(name="Seed C", aspect="EXPENSE")
        doc = empty_doc(
            seed={
                "rows": [
                    {
                        "model": "app_entity.financialcategory",
                        "source_pk": "17",
                        "natural_key": ["Seed C"],
                        "new_shape": {},
                    }
                ],
                "fingerprint": {},
            }
        )
        self.assertEqual(replay._seed_gaps(doc), [])
        mapping: dict = {}
        replay._map_seed_rows(doc, mapping)
        self.assertEqual(mapping["app_entity.financialcategory"], {17: category.pk})

    def test_missing_seed_rows_are_gaps(self):
        doc = empty_doc(
            seed={
                "rows": [
                    {
                        "model": "app_entity.financialcategory",
                        "source_pk": "1",
                        "natural_key": ["Nope"],
                        "new_shape": {},
                    }
                ],
                "fingerprint": {},
            }
        )
        self.assertEqual(len(replay._seed_gaps(doc)), 1)

    def test_gap_raises_without_run_seed(self):
        doc = empty_doc(
            seed={
                "rows": [
                    {
                        "model": "app_entity.financialcategory",
                        "source_pk": "1",
                        "natural_key": ["Nope"],
                        "new_shape": {},
                    }
                ],
                "fingerprint": {},
            }
        )
        with self.assertRaises(replay.ReplayError):
            replay.replay_bundle(doc, dry_run=True)

    def test_run_seed_fills_the_gap(self):
        doc = empty_doc(
            seed={
                "rows": [
                    {
                        "model": "app_entity.financialcategory",
                        "source_pk": "1",
                        "natural_key": ["Auto Seed"],
                        "new_shape": {},
                    }
                ],
                "fingerprint": {},
            }
        )

        def fake_seed(*args, **kwargs):
            FinancialCategory.objects.create(name="Auto Seed", aspect="EXPENSE")

        with patch.object(replay, "call_command", side_effect=fake_seed) as runner:
            report = replay.replay_bundle(doc, dry_run=True, run_seed=True)
        runner.assert_called_once()
        self.assertTrue(report.ok)


class SeedTimestampPatchTests(TestCase):
    def test_patch_writes_the_bundle_timestamps_onto_seeded_rows(self):
        category = FinancialCategory.objects.create(name="Patched", aspect="EXPENSE")
        doc = empty_doc(
            seed={
                "rows": [
                    {
                        "model": "app_entity.financialcategory",
                        "source_pk": str(category.pk),
                        "natural_key": ["Patched"],
                        "new_shape": {},
                        "created_at": "2020-01-01T00:00:00+00:00",
                        "updated_at": "2020-01-02T00:00:00+00:00",
                        "deleted_at": None,
                    }
                ],
                "fingerprint": {},
            }
        )
        lines = []
        replay._patch_seed_timestamps(doc, lines.append)
        category.refresh_from_db()
        self.assertEqual(
            category.created_at,
            datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
        )
        self.assertEqual(
            category.updated_at,
            datetime.datetime(2020, 1, 2, tzinfo=datetime.timezone.utc),
        )
        self.assertIn("timestamps restored on 1 row", lines[0])

    def test_patch_skips_rows_without_timestamps(self):
        category = FinancialCategory.objects.create(name="Bare", aspect="EXPENSE")
        before = category.updated_at
        doc = empty_doc(
            seed={
                "rows": [
                    {
                        "model": "app_entity.financialcategory",
                        "source_pk": str(category.pk),
                        "natural_key": ["Bare"],
                        "new_shape": {},
                    }
                ],
                "fingerprint": {},
            }
        )
        lines = []
        replay._patch_seed_timestamps(doc, lines.append)
        category.refresh_from_db()
        self.assertEqual(category.updated_at, before)
        self.assertEqual(lines, [])

    def test_patch_skips_rows_that_do_not_resolve(self):
        doc = empty_doc(
            seed={
                "rows": [
                    {
                        "model": "app_entity.financialcategory",
                        "source_pk": "9",
                        "natural_key": ["Ghost"],
                        "new_shape": {},
                        "created_at": "2020-01-01T00:00:00+00:00",
                    }
                ],
                "fingerprint": {},
            }
        )
        lines = []
        replay._patch_seed_timestamps(doc, lines.append)
        self.assertEqual(lines, [])


class UserApplicationTests(TestCase):
    def test_creates_missing_user_with_unusable_password(self):
        doc = empty_doc(
            users=[
                {
                    "username": "newcomer",
                    "email": "n@example.com",
                    "is_staff": True,
                    "is_superuser": False,
                    "is_active": True,
                }
            ]
        )
        report = replay.ReplayReport()
        users = replay._apply_users(doc, report)
        user = get_user_model().objects.get(username="newcomer")
        self.assertEqual(report.users_created, 1)
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.is_staff)
        self.assertEqual(users["newcomer"], user)

    def test_existing_user_is_reconciled_from_the_bundle(self):
        existing = make_user(username="officer", is_staff=False)
        doc = empty_doc(
            users=[
                {
                    "username": "officer",
                    "email": "o@example.com",
                    "is_staff": True,
                    "is_active": True,
                }
            ]
        )
        report = replay.ReplayReport()
        replay._apply_users(doc, report)
        existing.refresh_from_db()
        self.assertTrue(existing.is_staff)
        self.assertEqual(existing.email, "o@example.com")
        self.assertEqual(report.users_created, 0)
        self.assertTrue(any("reconciled" in note for note in report.notes))

    def test_group_and_permission_are_applied(self):
        make_user(username="officer")
        permission = Permission.objects.select_related("content_type").first()
        doc = empty_doc(
            users=[
                {
                    "username": "officer",
                    "groups": ["reviewers"],
                    "permissions": [
                        f"{permission.content_type.app_label}.{permission.codename}"
                    ],
                }
            ]
        )
        replay._apply_users(doc, replay.ReplayReport())
        user = get_user_model().objects.get(username="officer")
        self.assertEqual([group.name for group in user.groups.all()], ["reviewers"])
        self.assertIn(permission, user.user_permissions.all())

    def test_unknown_permission_is_noted(self):
        make_user(username="officer")
        report = replay.ReplayReport()
        replay._apply_users(
            empty_doc(users=[{"username": "officer", "permissions": ["app.nope"]}]),
            report,
        )
        self.assertTrue(any("unknown permission" in note for note in report.notes))

    def test_group_membership_is_removed_when_absent_from_the_bundle(self):
        user = make_user(username="officer")
        keep = Group.objects.create(name="reviewers")
        stale = Group.objects.create(name="legacy")
        user.groups.add(keep, stale)
        replay._apply_users(
            empty_doc(users=[{"username": "officer", "groups": ["reviewers"]}]),
            replay.ReplayReport(),
        )
        self.assertEqual([group.name for group in user.groups.all()], ["reviewers"])

    def test_permission_revoked_in_the_bundle_is_removed(self):
        user = make_user(username="officer")
        keep = Permission.objects.order_by("id").first()
        revoked = Permission.objects.exclude(pk=keep.pk).first()
        user.user_permissions.add(keep, revoked)
        replay._apply_users(
            empty_doc(
                users=[
                    {
                        "username": "officer",
                        "permissions": [
                            f"{keep.content_type.app_label}.{keep.codename}"
                        ],
                    }
                ]
            ),
            replay.ReplayReport(),
        )
        self.assertIn(keep, user.user_permissions.all())
        self.assertNotIn(revoked, user.user_permissions.all())

    def test_inactive_user_is_forced_active_then_set_to_final_state(self):
        doc = empty_doc(
            users=[{"username": "ghost", "is_active": False, "is_staff": True}]
        )
        report = replay.ReplayReport()
        users = replay._apply_users(doc, report)
        user = users["ghost"]
        self.assertTrue(user.is_active)  # active while traces replay
        replay._apply_final_user_flags(doc, users, report)
        user.refresh_from_db()
        self.assertFalse(user.is_active)  # the bundle's final state
        self.assertTrue(
            any("is_active set to False" in note for note in report.notes)
        )

    def test_replay_applies_final_is_active_after_the_traces(self):
        doc = empty_doc(
            users=[{"username": "ghost", "is_active": False, "is_staff": True}],
        )
        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertTrue(report.ok)
        user = get_user_model().objects.get(username="ghost")
        self.assertFalse(user.is_active)

    def test_created_users_without_hashes_are_noted(self):
        doc = empty_doc(users=[{"username": "newcomer", "is_active": True}])
        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertTrue(
            any("reset their passwords" in note for note in report.notes)
        )

    def test_created_user_keeps_the_source_timestamps(self):
        doc = empty_doc(
            users=[
                {
                    "username": "newcomer",
                    "is_active": True,
                    "created_at": "2020-01-01T00:00:00+00:00",
                    "updated_at": "2020-01-02T00:00:00+00:00",
                }
            ]
        )
        replay._apply_users(doc, replay.ReplayReport())
        user = get_user_model().objects.get(username="newcomer")
        self.assertEqual(
            user.created_at,
            datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
        )
        self.assertEqual(
            user.updated_at,
            datetime.datetime(2020, 1, 2, tzinfo=datetime.timezone.utc),
        )

    def test_reconciled_user_keeps_the_source_timestamps(self):
        existing = make_user(username="officer")
        doc = empty_doc(
            users=[
                {
                    "username": "officer",
                    "email": "o@example.com",
                    "created_at": "2020-01-01T00:00:00+00:00",
                    "updated_at": "2020-01-02T00:00:00+00:00",
                }
            ]
        )
        replay._apply_users(doc, replay.ReplayReport())
        existing.refresh_from_db()
        self.assertEqual(
            existing.created_at,
            datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
        )
        self.assertEqual(
            existing.updated_at,
            datetime.datetime(2020, 1, 2, tzinfo=datetime.timezone.utc),
        )

    def test_final_flag_save_keeps_the_source_timestamps(self):
        doc = empty_doc(
            users=[
                {
                    "username": "ghost",
                    "is_active": False,
                    "created_at": "2020-01-01T00:00:00+00:00",
                    "updated_at": "2020-01-02T00:00:00+00:00",
                }
            ]
        )
        report = replay.ReplayReport()
        users = replay._apply_users(doc, report)
        replay._apply_final_user_flags(doc, users, report)
        user = get_user_model().objects.get(username="ghost")
        self.assertFalse(user.is_active)
        self.assertEqual(
            user.updated_at,
            datetime.datetime(2020, 1, 2, tzinfo=datetime.timezone.utc),
        )


class PreludeTests(TestCase):
    def test_dependent_rows_are_retried_until_their_parent_exists(self):
        person_shape = {
            "name": "Prelude Person",
            "entity_type": EntityType.PERSON,
            "active": True,
        }
        rows = [
            {
                "model": "app_entity.stakeholder",
                "source_pk": "5",
                "new_shape": {
                    "parent": {"model": "app_entity.entity", "pk": "77"},
                    "target": {"model": "app_entity.entity", "pk": "77"},
                    "role": "worker",
                    "active": True,
                },
            },
            {
                "model": "app_entity.entity",
                "source_pk": "77",
                "new_shape": person_shape,
            },
        ]
        mapping: dict = {}
        report = replay.ReplayReport()
        pending = replay._apply_prelude(rows, mapping, report)
        self.assertEqual(pending, [])
        self.assertEqual(report.prelude_created, 2)
        created = Entity.objects.get(pk=mapping["app_entity.entity"][77])
        self.assertEqual(created.name, "Prelude Person")

    def test_row_that_never_resolves_stays_pending(self):
        rows = [
            {
                "model": "app_entity.stakeholder",
                "source_pk": "5",
                "new_shape": {
                    "parent": {"model": "app_entity.entity", "pk": "404"},
                    "target": {"model": "app_entity.entity", "pk": "404"},
                    "role": "worker",
                },
            }
        ]
        pending = replay._apply_prelude(rows, {}, replay.ReplayReport())
        self.assertEqual(len(pending), 1)


class RemapTests(TestCase):
    def test_kwargs(self):
        mapping = {"app_entity.entity": {5: 55}}
        entry = {"view_name": "project_edit", "view_kwargs": {"pk": "5"}}
        self.assertEqual(replay._remap_kwargs(entry, mapping), {"pk": 55})

    def test_kwargs_dry_run_allows_unmapped(self):
        entry = {"view_name": "project_edit", "view_kwargs": {"pk": "5"}}
        self.assertEqual(
            replay._remap_kwargs(entry, {}, allow_unmapped=True), {"pk": 5}
        )

    def test_unknown_kwarg_is_coerced(self):
        entry = {"view_name": "person_create", "view_kwargs": {"weird": "12"}}
        self.assertEqual(replay._remap_kwargs(entry, {}), {"weird": 12})
        entry["view_kwargs"] = {"weird": "text"}
        self.assertEqual(replay._remap_kwargs(entry, {}), {"weird": "text"})

    def test_missing_kwarg_reference(self):
        entry = {"view_name": "project_edit", "view_kwargs": {"pk": "5"}}
        with self.assertRaises(adapters.MissingReference):
            replay._remap_kwargs(entry, {})

    def test_payload(self):
        mapping = {"app_entity.financialcategory": {3: 33}}
        entry = {
            "view_name": "expense_create_view",
            "payload": {"lines-0-category": ["3"], "lines-1-category": [""]},
        }
        self.assertEqual(
            replay._remap_payload(entry, mapping),
            {"lines-0-category": ["33"], "lines-1-category": [""]},
        )

    def test_payload_missing_reference(self):
        entry = {
            "view_name": "expense_create_view",
            "payload": {"lines-0-category": ["3"]},
        }
        with self.assertRaises(adapters.MissingReference):
            replay._remap_payload(entry, {})

    def test_language_from_path(self):
        self.assertEqual(replay._language_for("/ar/entities/"), "ar")
        self.assertEqual(replay._language_for("/en-2/entities/"), "en-2")
        self.assertEqual(replay._language_for(""), "en")

    def test_unresolvable_view(self):
        entry = {
            "view_name": "person_create",
            "view_kwargs": {"pk": "1"},
            "path": "/en/entities/person/add/",
        }
        with self.assertRaises(replay.TraceFailed):
            replay._url_for(entry, {}, "en")


class PairSaveTests(TestCase):
    def _log(self, kind):
        return SaveLog.objects.create(
            app_label="app_entity",
            model="entity",
            object_id="10",
            kind=kind,
            new_shape={},
        )

    def test_exact_pairing(self):
        source = [
            {"model": "app_entity.entity", "object_id": "1", "kind": "create"},
            {"model": "app_entity.entity", "object_id": "2", "kind": "update"},
        ]
        logs = [self._log("create"), self._log("update")]
        pairing = replay._pair_saves(source, logs)
        self.assertEqual(pairing["unmatched"], [])
        self.assertEqual(pairing["mapping"]["app_entity.entity"], {1: 10, 2: 10})

    def test_kind_drift_falls_back_to_model(self):
        source = [{"model": "app_entity.entity", "object_id": "1", "kind": "update"}]
        pairing = replay._pair_saves(source, [self._log("create")])
        self.assertEqual(pairing["unmatched"], [])

    def test_unmatched_save_is_reported(self):
        source = [{"model": "app_transaction.transaction", "object_id": "1", "kind": "create"}]
        pairing = replay._pair_saves(source, [self._log("create")])
        self.assertEqual(len(pairing["unmatched"]), 1)
        self.assertEqual(len(pairing["extra"]), 1)


class FormErrorTests(TestCase):
    def test_errors_are_collected(self):
        class _Form:
            fields = {}
            errors = {"name": ["This field is required."]}

        response = type("_Response", (), {"context": {"form": _Form()}})()
        self.assertEqual(
            replay._form_errors(response),
            {"name": ["This field is required."]},
        )

    def test_formsets_are_inspected(self):
        class _Form:
            fields = {}
            errors = {"amount": ["Bad"]}

        class _FormSet:
            forms = [_Form()]

        item = type("_Item", (), {"formset": _FormSet()})()
        response = type("_Response", (), {"context": [item]})()
        self.assertEqual(replay._form_errors(response), {"amount": ["Bad"]})

    def test_missing_context_is_tolerated(self):
        self.assertEqual(replay._form_errors(object()), {})


class ReplayFlowTests(TestCase):
    def test_dry_run_reverses_every_entry(self):
        doc = empty_doc(traces=[trace_entry(1), trace_entry(2)])
        report = replay.replay_bundle(doc, dry_run=True)
        self.assertEqual(report.traces_ok, 2)
        self.assertEqual(ReplayRun.objects.count(), 0)

    def test_limit_and_window_select_entries(self):
        old = trace_entry(1, created_at="2025-01-01T00:00:00+00:00")
        new = trace_entry(2)
        later = trace_entry(3, created_at="2027-01-01T00:00:00+00:00")
        report = replay.replay_bundle(
            empty_doc(traces=[old, new, later]),
            dry_run=True,
            start=datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
            limit=1,
        )
        self.assertEqual(report.traces_ok, 1)
        self.assertEqual(report.traces_skipped, 2)

    def test_end_filter(self):
        report = replay.replay_bundle(
            empty_doc(traces=[trace_entry(1)]),
            dry_run=True,
            end=datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc),
        )
        self.assertEqual(report.traces_skipped, 1)

    def test_unsupported_entries_fail_by_default(self):
        doc = empty_doc(
            traces=[trace_entry(1, supported=False), trace_entry(2, supported=False)]
        )
        report = replay.replay_bundle(doc, dry_run=True)
        self.assertEqual(report.traces_failed, 2)

    def test_skip_unsupported(self):
        doc = empty_doc(traces=[trace_entry(1, supported=False)])
        report = replay.replay_bundle(doc, dry_run=True, skip_unsupported=True)
        self.assertEqual(report.traces_skipped, 1)

    def test_stop_on_error(self):
        doc = empty_doc(
            traces=[trace_entry(1, supported=False), trace_entry(2, supported=False)]
        )
        report = replay.replay_bundle(doc, dry_run=True, stop_on_error=True)
        self.assertEqual(report.traces_failed, 1)
        self.assertEqual(report.traces_ok, 0)

    def test_missing_reference_is_a_failure(self):
        doc = empty_doc(
            traces=[
                trace_entry(
                    1,
                    view="project_edit",
                    view_kwargs={"pk": "999"},
                    payload={},
                )
            ]
        )
        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertEqual(report.traces_failed, 1)
        self.assertIn("never created", report.failures[0]["error"])

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_failed_submission_reports_form_errors(self):
        make_user(username="officer")
        doc = empty_doc(
            users=[{"username": "officer", "is_active": True, "is_staff": True}],
            traces=[
                trace_entry(
                    1,
                    actor="officer",
                    payload={"name": [""]},
                    saves=[
                        {
                            "model": "app_entity.entity",
                            "object_id": "1",
                            "kind": "create",
                            "new_shape": {},
                        }
                    ],
                )
            ],
        )
        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertEqual(report.traces_failed, 1)
        self.assertIn("did not reproduce", report.failures[0]["error"])

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_round_trip_recreates_a_captured_action(self):
        officer = make_user(username="officer")
        client = Client(SERVER_NAME="localhost")
        client.force_login(officer)
        response = client.post(
            reverse("person_create"),
            {
                "name": "Replay Person",
                "description": "",
                "is_vendor": "on",
                "is_worker": "",
                "is_client": "",
                "is_shareholder": "",
                "is_internal": "",
                "active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        created = Entity.objects.get(name="Replay Person")
        doc = export.build_bundle()
        self.assertEqual(len(doc["traces"]), 1)

        created.delete()  # soft delete frees the live-only unique name

        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertTrue(report.ok, report.failures)
        replayed = Entity.objects.get(name="Replay Person")
        self.assertNotEqual(replayed.pk, created.pk)
        self.assertTrue(ReplayRun.objects.exists())

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_replayed_rows_keep_the_source_timestamps(self):
        officer = make_user(username="officer")
        client = Client(SERVER_NAME="localhost")
        client.force_login(officer)
        client.post(
            reverse("person_create"),
            {
                "name": "Stamped Person",
                "description": "",
                "is_vendor": "on",
                "is_worker": "",
                "is_client": "",
                "is_shareholder": "",
                "is_internal": "",
                "active": "on",
            },
        )
        created = Entity.objects.get(name="Stamped Person")
        source_created_at = created.created_at
        source_updated_at = created.updated_at
        doc = export.build_bundle()
        created.delete()

        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertTrue(report.ok, report.failures)
        replayed = Entity.objects.get(name="Stamped Person")
        self.assertEqual(replayed.created_at, source_created_at)
        self.assertEqual(replayed.updated_at, source_updated_at)

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_replayed_trace_keeps_the_source_trace_time(self):
        officer = make_user(username="officer")
        client = Client(SERVER_NAME="localhost")
        client.force_login(officer)
        client.post(
            reverse("person_create"),
            {
                "name": "Traced Person",
                "description": "",
                "is_vendor": "on",
                "is_worker": "",
                "is_client": "",
                "is_shareholder": "",
                "is_internal": "",
                "active": "on",
            },
        )
        doc = export.build_bundle()
        source_trace_time = doc["traces"][0]["created_at"]
        last_trace_id = ActionTrace.objects.order_by("-id").first().pk
        Entity.objects.get(name="Traced Person").delete()

        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertTrue(report.ok, report.failures)
        replayed_trace = ActionTrace.objects.filter(pk__gt=last_trace_id).first()
        self.assertIsNotNone(replayed_trace)
        self.assertEqual(
            replayed_trace.created_at,
            datetime.datetime.fromisoformat(source_trace_time),
        )

    def test_tombstoned_prelude_row_is_skipped_and_counted(self):
        """Strip-and-skip: a pre-removal tombstoned prelude row is not recreated."""
        rows = [
            {
                "model": "app_entity.entity",
                "source_pk": "77",
                "new_shape": {
                    "name": "Deleted Prelude",
                    "entity_type": EntityType.PERSON,
                    "active": True,
                    "created_at": "2020-01-01T00:00:00+00:00",
                    "updated_at": "2020-01-02T00:00:00+00:00",
                    "deleted_at": "2020-01-03T00:00:00+00:00",
                },
            }
        ]
        mapping: dict = {}
        report = replay.ReplayReport()
        pending = replay._apply_prelude(rows, mapping, report)
        self.assertEqual(pending, [])
        self.assertEqual(report.skipped_soft_deleted, 1)
        self.assertEqual(mapping, {})
        self.assertFalse(Entity.objects.filter(name="Deleted Prelude").exists())

    def test_live_prelude_row_with_null_deleted_at_is_imported(self):
        """``deleted_at: null`` in an old shape is ignored; the row imports."""
        rows = [
            {
                "model": "app_entity.entity",
                "source_pk": "78",
                "new_shape": {
                    "name": "Live Prelude",
                    "entity_type": EntityType.PERSON,
                    "active": True,
                    "created_at": "2020-01-01T00:00:00+00:00",
                    "updated_at": "2020-01-02T00:00:00+00:00",
                    "deleted_at": None,
                },
            }
        ]
        mapping: dict = {}
        report = replay.ReplayReport()
        pending = replay._apply_prelude(rows, mapping, report)
        self.assertEqual(pending, [])
        self.assertEqual(report.skipped_soft_deleted, 0)
        created = Entity.objects.get(pk=mapping["app_entity.entity"][78])
        self.assertEqual(
            created.created_at,
            datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
        )

    @override_settings(FARM_TRACKING_ENABLED=True)
    def test_actor_missing_from_bundle_fails_cleanly(self):
        doc = empty_doc(
            traces=[trace_entry(1, actor="ghost", payload={"name": ["X"]})]
        )
        report = replay.replay_bundle(doc, allow_existing=True)
        self.assertEqual(report.traces_failed, 1)
        self.assertIn("not in the bundle", report.failures[0]["error"])
