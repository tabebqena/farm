"""Tests for :class:`apps.app_base.managers.SafeQuerySet`, exercised through
the concrete :class:`apps.app_entity.models.Entity` model.

``objects`` is the only project manager (there is no ``all_objects``): every
row is visible, and deletion is a guarded hard delete planned as one set.
"""

from django.test import TestCase

from apps.app_base.managers import SafeQuerySet
from apps.app_entity.models import Entity, EntityType

from .general import make_entity


class DefaultManagerTests(TestCase):
    """``objects`` sees every row; hard delete removes rows for good."""

    def setUp(self):
        self.live = make_entity("ActiveEntity")
        self.removed = make_entity("RemovedEntity")

    def test_objects_uses_safe_queryset(self):
        self.assertIsInstance(Entity.objects.get_queryset(), SafeQuerySet)

    def test_no_all_objects_manager(self):
        self.assertFalse(hasattr(Entity, "all_objects"))

    def test_objects_returns_all_rows(self):
        self.assertEqual(Entity.objects.count(), 2)
        self.assertEqual(set(Entity.objects.all()), {self.live, self.removed})

    def test_hard_delete_removes_row(self):
        self.removed.delete()
        self.assertEqual(Entity.objects.count(), 1)
        self.assertFalse(Entity.objects.filter(pk=self.removed.pk).exists())
        with self.assertRaises(Entity.DoesNotExist):
            Entity.objects.get(pk=self.removed.pk)

    def test_queryset_delete_hard_deletes_whole_set(self):
        count, _per_model = Entity.objects.filter(
            name__in=[self.live.name, self.removed.name]
        ).delete()
        self.assertEqual(count, 2)
        self.assertEqual(Entity.objects.count(), 0)

    def test_delete_writes_hard_delete_event(self):
        from apps.app_audit.models import DB_Event, DBEventAction

        removed_pk = self.removed.pk  # Collector nulls the instance pk
        self.removed.delete()
        log = DB_Event.objects.filter(
            app_label="app_entity",
            model="entity",
            object_id=str(removed_pk),
            action=DBEventAction.DELETE,
        ).order_by("-pk").first()
        self.assertIsNotNone(log)
        self.assertEqual(log.old_state.get("name"), "RemovedEntity")
        self.assertEqual(log.request_id, "")
        self.assertIsNone(log.actor_id)


class SafeQuerySetTests(TestCase):
    """Test SafeQuerySet restrictions on bulk operations"""

    def test_direct_update_is_blocked(self):
        """QuerySet.update() should raise NotImplementedError"""
        entity = make_entity("Test")

        with self.assertRaises(NotImplementedError):
            Entity.objects.filter(pk=entity.pk).update(active=False)

    def test_bulk_create_is_blocked(self):
        """QuerySet.bulk_create() should raise NotImplementedError"""
        entities = [Entity(name=f"Entity{i}", entity_type=EntityType.PERSON) for i in range(3)]

        with self.assertRaises(NotImplementedError):
            Entity.objects.bulk_create(entities)
