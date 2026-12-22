"""Tests for AuditRevision, baseline snapshot and DB_Event replay commands."""

import datetime
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import models as django_models
from django.test import TestCase

from apps.app_audit import context as provenance
from apps.app_audit.audit_tools import state_hash
from apps.app_audit.models import (
    AuditRevision,
    DB_Event,
    DBEventAction,
)
from apps.app_audit.serialization import serialize_instance
from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import FinancialCategory


class AuditRevisionCommandTests(TestCase):
    def test_records_commit_version_and_migrations(self):
        out = StringIO()
        call_command(
            "record_audit_revision",
            "--commit",
            "abc123",
            "--app-version",
            "9.9.9",
            stdout=out,
        )
        revision = AuditRevision.objects.get()
        self.assertEqual(revision.git_commit, "abc123")
        self.assertEqual(revision.version, "9.9.9")
        self.assertFalse(revision.is_baseline)
        self.assertTrue(revision.applied_migrations)
        self.assertIn("app_audit.0001_initial", revision.applied_migrations)

    def test_idempotent_for_same_commit_and_migrations(self):
        call_command(
            "record_audit_revision", "--commit", "same", "--app-version", "1.0",
            stdout=StringIO(),
        )
        call_command(
            "record_audit_revision", "--commit", "same", "--app-version", "1.0",
            stdout=StringIO(),
        )
        self.assertEqual(AuditRevision.objects.count(), 1)


class SnapshotBaselineCommandTests(TestCase):
    def setUp(self):
        self.entity = Entity.create(
            EntityType.PERSON,
            name="Snapshot Person",
            start_date=datetime.date(2020, 1, 1),
        )
        self.category = FinancialCategory.objects.create(
            name="Snapshot Category", aspect="EXPENSE"
        )
        DB_Event.objects.all().delete()

    def test_dry_run_does_not_write(self):
        out = StringIO()
        call_command("snapshot_audit_baseline", "--dry-run", stdout=out)
        self.assertIn("dry-run", out.getvalue())
        self.assertEqual(DB_Event.objects.count(), 0)
        self.assertEqual(AuditRevision.objects.count(), 0)

    def test_snapshot_fills_baseline_create_events(self):
        out = StringIO()
        call_command("snapshot_audit_baseline", stdout=out)
        revision = AuditRevision.objects.get(is_baseline=True)
        self.assertIn("app_entity.entity", revision.sequence_high_water)
        self.assertGreaterEqual(
            revision.sequence_high_water["app_entity.entity"], self.entity.pk
        )
        events = DB_Event.objects.filter(is_baseline=True)
        self.assertTrue(events.exists())
        self.assertEqual(set(events.values_list("action", flat=True)), {"create"})
        person_event = events.get(
            model="entity", object_id=str(self.entity.pk)
        )
        self.assertEqual(person_event.new_state["name"], "Snapshot Person")
        self.assertEqual(person_event.revision_id, revision.pk)
        self.assertTrue(person_event.state_hash)

    def test_non_empty_requires_force(self):
        call_command("snapshot_audit_baseline", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("snapshot_audit_baseline", stdout=StringIO())
        call_command("snapshot_audit_baseline", "--force", stdout=StringIO())
        self.assertEqual(AuditRevision.objects.filter(is_baseline=True).count(), 1)

    def test_snapshot_respects_tracking_off_and_suppression(self):
        with provenance.suppress_events():
            FinancialCategory.objects.create(name="Quiet", aspect="EXPENSE")
        # Snapshot itself writes DB_Event rows regardless of suppress context end.
        call_command("snapshot_audit_baseline", stdout=StringIO())
        names = [
            event.new_state.get("name")
            for event in DB_Event.objects.filter(model="financialcategory")
        ]
        self.assertIn("Quiet", names)


class ReplayDBEventsCommandTests(TestCase):
    def _state(self, name, pk):
        entity = Entity.create(
            EntityType.PERSON,
            name=name,
            start_date=datetime.date(2020, 1, 1),
        )
        state = serialize_instance(entity, truncate=False)
        with provenance.suppress_events():
            django_models.Model.delete(entity)
        state["id"] = pk
        return state

    def test_replay_preserves_ids_and_resets_sequence(self):
        state = self._state("Replay Person", 500)
        revision = AuditRevision.objects.create(
            is_baseline=True,
            sequence_high_water={"app_entity.entity": 500},
        )
        DB_Event.objects.create(
            revision=revision,
            action=DBEventAction.CREATE,
            app_label="app_entity",
            model="entity",
            object_id="500",
            new_state=state,
            state_hash=state_hash(state),
            is_baseline=True,
        )
        out = StringIO()
        call_command("replay_db_events", "--apply", stdout=out)
        self.assertIn("Replayed 1 DB_Event", out.getvalue())
        restored = Entity.objects.get(pk=500)
        self.assertEqual(restored.name, "Replay Person")
        # Next generated ID must be greater than the high-water mark.
        next_entity = Entity.create(
            EntityType.PERSON,
            name="Next Person",
            start_date=datetime.date(2020, 1, 1),
        )
        self.assertGreater(next_entity.pk, 500)

    def test_replay_applies_update_and_delete_with_hash_check(self):
        state = self._state("Replay Entity", 700)
        update_state = dict(state, name="Updated Entity")
        revision = AuditRevision.objects.create(is_baseline=True)
        DB_Event.objects.create(
            revision=revision,
            action=DBEventAction.CREATE,
            app_label="app_entity",
            model="entity",
            object_id="700",
            new_state=state,
            state_hash=state_hash(state),
            is_baseline=True,
        )
        DB_Event.objects.create(
            revision=revision,
            action=DBEventAction.UPDATE,
            app_label="app_entity",
            model="entity",
            object_id="700",
            new_state=update_state,
            state_hash=state_hash(update_state),
        )
        DB_Event.objects.create(
            revision=revision,
            action=DBEventAction.DELETE,
            app_label="app_entity",
            model="entity",
            object_id="700",
            old_state=update_state,
            state_hash=state_hash(update_state),
        )
        call_command("replay_db_events", "--apply", stdout=StringIO())
        self.assertFalse(Entity.objects.filter(pk=700).exists())

    def test_delete_hash_mismatch_aborts(self):
        state = self._state("Wrong Target", 800)
        other_state = dict(state, name="Different State")
        revision = AuditRevision.objects.create(is_baseline=True)
        DB_Event.objects.create(
            revision=revision,
            action=DBEventAction.CREATE,
            app_label="app_entity",
            model="entity",
            object_id="800",
            new_state=state,
            state_hash=state_hash(state),
            is_baseline=True,
        )
        DB_Event.objects.create(
            revision=revision,
            action=DBEventAction.DELETE,
            app_label="app_entity",
            model="entity",
            object_id="800",
            old_state=other_state,
            state_hash=state_hash(other_state),
        )
        with self.assertRaises(CommandError):
            call_command("replay_db_events", "--apply", stdout=StringIO())
        self.assertFalse(Entity.objects.filter(pk=800).exists())
