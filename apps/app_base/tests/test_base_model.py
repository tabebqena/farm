"""Tests for :class:`apps.app_base.models.BaseModel`.

Covers the automatic timestamps, the soft-delete field and the ``delete()`` /
post-save dispatch semantics, exercised through the concrete
:class:`apps.app_entity.models.Entity` model.
"""

import datetime

from django.test import TestCase
from django.utils import timezone

from apps.app_base.timestamps import clear_save_timestamps, push_save_timestamps
from apps.app_entity.models import Entity, EntityType

from .general import make_entity


class BaseModelTimestampTests(TestCase):
    """Test BaseModel created_at and updated_at automatic fields"""

    def test_created_at_set_automatically(self):
        """created_at should be set automatically on save"""
        before = timezone.now()
        entity = make_entity("Test Entity")
        after = timezone.now()

        self.assertIsNotNone(entity.created_at)
        self.assertGreaterEqual(entity.created_at, before)
        self.assertLessEqual(entity.created_at, after)

    def test_updated_at_set_on_creation(self):
        """updated_at should be set on new objects"""
        entity = make_entity("Test Entity")
        self.assertIsNotNone(entity.updated_at)

    def test_created_at_unchanged_on_update(self):
        """created_at should not change when object is updated"""
        entity = make_entity("Test Entity")
        original_created_at = entity.created_at

        # Change something else
        entity.active = False
        entity.save()
        entity.refresh_from_db()

        self.assertEqual(entity.created_at, original_created_at)

    def test_updated_at_changes_on_update(self):
        """updated_at should change when object is updated"""
        entity = make_entity("Test Entity")
        original_updated_at = entity.updated_at

        # Change and save
        entity.active = False
        entity.save()
        entity.refresh_from_db()

        self.assertGreaterEqual(entity.updated_at, original_updated_at)

    def test_explicit_created_at_is_preserved_on_create(self):
        """A caller-supplied created_at survives creation (defaults only fill)."""
        past = timezone.now() - datetime.timedelta(days=30)
        entity = Entity(
            name="Backdated", entity_type=EntityType.PERSON, created_at=past
        )
        entity.save()
        entity.refresh_from_db()
        self.assertEqual(entity.created_at, past)

    def test_explicit_updated_at_is_preserved_on_create(self):
        """A caller-supplied updated_at survives creation."""
        past = timezone.now() - datetime.timedelta(days=30)
        entity = Entity(
            name="Backdated", entity_type=EntityType.PERSON, updated_at=past
        )
        entity.save()
        entity.refresh_from_db()
        self.assertEqual(entity.updated_at, past)

    def test_update_stamps_updated_at_even_with_update_fields(self):
        """A partial save (update_fields) still re-stamps updated_at."""
        entity = make_entity("Partial Save")
        original = entity.updated_at
        entity.active = True  # unchanged value, but the save must still stamp
        entity.save(update_fields=["active"])
        entity.refresh_from_db()
        self.assertGreaterEqual(entity.updated_at, original)


class ReplayTimestampOverrideTests(TestCase):
    """The replay engine's save-timestamp queue wins over the normal stamps."""

    def tearDown(self):
        clear_save_timestamps()

    def test_create_override_sets_both_timestamps(self):
        push_save_timestamps(
            [
                {
                    "model": "app_entity.entity",
                    "kind": "create",
                    "created_at": "2020-01-01T00:00:00+00:00",
                    "updated_at": "2020-01-02T00:00:00+00:00",
                    "deleted_at": None,
                }
            ]
        )
        entity = Entity(name="Replayed", entity_type=EntityType.PERSON)
        entity.save()
        entity.refresh_from_db()
        self.assertEqual(
            entity.created_at,
            datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
        )
        self.assertEqual(
            entity.updated_at,
            datetime.datetime(2020, 1, 2, tzinfo=datetime.timezone.utc),
        )

    def test_update_override_sets_updated_at(self):
        entity = make_entity("Override Update")
        push_save_timestamps(
            [
                {
                    "model": "app_entity.entity",
                    "kind": "update",
                    "created_at": None,
                    "updated_at": "2021-05-05T00:00:00+00:00",
                    "deleted_at": None,
                }
            ]
        )
        entity.active = True
        entity.save()
        entity.refresh_from_db()
        self.assertEqual(
            entity.updated_at,
            datetime.datetime(2021, 5, 5, tzinfo=datetime.timezone.utc),
        )

    def test_legacy_deleted_at_entry_is_ignored(self):
        """Old journal entries carrying deleted_at apply only real timestamps."""
        entity = make_entity("Override Delete")
        push_save_timestamps(
            [
                {
                    "model": "app_entity.entity",
                    "kind": "update",
                    "created_at": None,
                    "updated_at": "2022-02-02T00:00:00+00:00",
                    "deleted_at": "2022-02-02T00:00:00+00:00",
                }
            ]
        )
        entity.active = True
        entity.save()
        kept = Entity.objects.get(pk=entity.pk)
        self.assertFalse(hasattr(kept, "deleted_at"))
        self.assertEqual(
            kept.updated_at,
            datetime.datetime(2022, 2, 2, tzinfo=datetime.timezone.utc),
        )

    def test_kind_drift_falls_back_to_model_match(self):
        """A pre-journal row: source logged an update, the replay creates."""
        push_save_timestamps(
            [
                {
                    "model": "app_entity.entity",
                    "kind": "update",
                    "created_at": "2019-06-01T00:00:00+00:00",
                    "updated_at": "2020-06-01T00:00:00+00:00",
                    "deleted_at": None,
                }
            ]
        )
        entity = Entity(name="Drift", entity_type=EntityType.PERSON)
        entity.save()
        entity.refresh_from_db()
        self.assertEqual(
            entity.created_at,
            datetime.datetime(2019, 6, 1, tzinfo=datetime.timezone.utc),
        )

    def test_proxy_models_match_their_concrete_label(self):
        """The journal records proxies under their concrete model; the queue
        lookup must do the same (operations are proxy models)."""
        from apps.app_operation.models.proxies import CashInjectionOperation

        op = CashInjectionOperation()
        push_save_timestamps(
            [
                {
                    "model": "app_operation.operation",
                    "kind": "create",
                    "created_at": "2020-01-01T00:00:00+00:00",
                    "updated_at": "2020-01-01T00:00:00+00:00",
                    "deleted_at": None,
                }
            ]
        )
        applied = op._apply_replay_timestamps("create")
        self.assertEqual(applied, ["created_at", "updated_at"])
        self.assertEqual(
            op.created_at,
            datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc),
        )

    def test_unmatched_save_falls_back_to_normal_stamping(self):
        """An extra save with no journal entry gets the normal timestamps."""
        entity = make_entity("Extra Save")
        before = timezone.now()
        push_save_timestamps(
            [
                {
                    "model": "app_transaction.transaction",
                    "kind": "create",
                    "created_at": "2019-01-01T00:00:00+00:00",
                    "updated_at": "2019-01-01T00:00:00+00:00",
                    "deleted_at": None,
                }
            ]
        )
        entity.active = True
        entity.save()
        entity.refresh_from_db()
        self.assertGreaterEqual(entity.updated_at, before)
        # The unmatched entry stays queued for the next save of that model.
        from apps.app_base.timestamps import pop_save_timestamps

        self.assertIsNotNone(
            pop_save_timestamps("app_transaction.transaction", "create")
        )


class BaseModelFieldTests(TestCase):
    """The soft-delete column is gone from every model."""

    def test_no_deleted_at_field(self):
        entity = make_entity("Test Entity")
        self.assertFalse(hasattr(entity, "deleted_at"))
        self.assertNotIn("deleted_at", [f.name for f in Entity._meta.fields])


class HardDeleteTests(TestCase):
    """delete() physically removes allowed (master-data) rows, guarded."""

    def setUp(self):
        self.entity = make_entity("DeleteMe")

    def test_delete_removes_row(self):
        self.entity.delete()
        self.assertFalse(Entity.objects.filter(pk=self.entity.pk).exists())
        self.assertEqual(Entity.objects.count(), 0)

    def test_delete_writes_hard_delete_savelog_with_shape(self):
        from apps.app_audit.models import SaveKind, SaveLog

        self.entity.delete()
        log = SaveLog.objects.filter(kind=SaveKind.HARD_DELETE).order_by("-pk").first()
        self.assertIsNotNone(log)
        self.assertEqual((log.app_label, log.model), ("app_entity", "entity"))
        self.assertEqual(log.new_shape.get("name"), "DeleteMe")
        self.assertNotIn("deleted_at", log.new_shape)

    def test_second_delete_on_missing_row_fails_loudly_via_refresh(self):
        """A deleted row cannot be resurrected by saving the stale instance."""
        pk = self.entity.pk
        self.entity.delete()
        stale = Entity(pk=pk, entity_type=EntityType.PERSON, name="DeleteMe")
        with self.assertRaises(Exception):
            stale.save()

    def test_queryset_delete_hard_deletes_every_row(self):
        other = make_entity("DeleteMeToo")
        self.assertEqual(Entity.objects.count(), 2)

        deleted_count, _ = Entity.objects.filter(
            name__in=[self.entity.name, other.name]
        ).delete()

        self.assertEqual(deleted_count, 2)
        self.assertEqual(Entity.objects.count(), 0)

    def test_queryset_delete_with_blocker_is_atomic(self):
        """A blocker anywhere in the selected set refuses the whole delete."""
        from django.core.exceptions import ValidationError

        from apps.app_entity.models import EntityFile

        EntityFile.objects.create(
            entity=self.entity, title="doc", file="entity_files/2026/doc.pdf"
        )
        other = make_entity("DeleteMeToo")
        with self.assertRaises(ValidationError):
            Entity.objects.filter(
                name__in=[self.entity.name, other.name]
            ).delete()
        # Nothing was deleted: neither the blocked entity (nor its file row)
        # nor the otherwise-deletable second entity.
        self.assertTrue(Entity.objects.filter(pk=self.entity.pk).exists())
        self.assertTrue(Entity.objects.filter(pk=other.pk).exists())
        self.assertEqual(EntityFile.objects.count(), 1)


class PostSaveTaskDispatchTests(TestCase):
    """Test BaseModel.post_save() task execution"""

    def test_post_save_tasks_are_executed(self):
        """post_save_tasks should be executed after save"""
        executed = []

        def dummy_task(arg):
            executed.append(arg)

        entity = Entity(name="Test", entity_type=EntityType.PERSON)
        entity.save(post_save_tasks=[(dummy_task, ("test",), {})])

        self.assertEqual(executed, ["test"])

    def test_post_save_with_kwargs(self):
        """post_save_tasks should work with keyword arguments"""
        executed = []

        def dummy_task(arg1, arg2=None):
            executed.append((arg1, arg2))

        entity = Entity(name="Test", entity_type=EntityType.PERSON)
        entity.save(post_save_tasks=[(dummy_task, ("test",), {"arg2": "kwarg"})])

        self.assertEqual(executed, [("test", "kwarg")])
