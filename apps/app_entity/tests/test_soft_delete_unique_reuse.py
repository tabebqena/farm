"""
Hard-delete + unique-reuse tests.

Uniqueness is plain (unconditional): a name/pair stays taken while its row
exists and is freed only when the row is hard-deleted. A live duplicate is
rejected with a friendly ``ValidationError``.
"""

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType
from apps.app_entity.models.category import (
    FinancialCategoriesEntitiesRelations,
    FinancialCategory,
)


class EntityNameReuseAfterHardDeleteTests(TestCase):
    """Entity.name uniqueness frees only on hard delete."""

    def test_name_can_be_reused_after_hard_delete(self):
        first = Entity.create(EntityType.PERSON, name="Reusable Name")
        first_pk = first.pk
        first.delete()  # hard-deletes the row (Collector nulls first.pk)

        second = Entity.create(EntityType.PERSON, name="Reusable Name")
        self.assertIsNotNone(second.pk)
        self.assertNotEqual(first_pk, second.pk)
        self.assertEqual(Entity.objects.filter(name="Reusable Name").count(), 1)

    def test_live_duplicate_name_still_rejected(self):
        """Two existing entities still cannot share a name (friendly error)."""
        Entity.create(EntityType.PERSON, name="Live Duplicate")
        with self.assertRaises(ValidationError):
            Entity.create(EntityType.PERSON, name="Live Duplicate")


class FinancialCategoryUniqueReuseTests(TestCase):
    """FinancialCategory.name uniqueness frees only on hard delete."""

    def _create_category(self, name):
        return FinancialCategory.objects.create(
            name=name, aspect="General"
        )

    def test_name_can_be_reused_after_hard_delete(self):
        first = self._create_category("Reusable Expense")
        first_pk = first.pk
        first.delete()

        second = self._create_category("Reusable Expense")
        self.assertNotEqual(first_pk, second.pk)
        self.assertEqual(
            FinancialCategory.objects.filter(name="Reusable Expense").count(), 1
        )

    def test_live_duplicate_category_name_still_rejected(self):
        self._create_category("Live Category Duplicate")
        with self.assertRaises(ValidationError):
            self._create_category("Live Category Duplicate")


class EntityCategoryRelationUniqueReuseTests(TestCase):
    """(entity, category) relation uniqueness frees only on hard delete."""

    def setUp(self):
        self.entity = Entity.create(EntityType.PROJECT, name="Relation Project")
        self.category = FinancialCategory.objects.create(
            name="Relation Expense", aspect="General"
        )

    def test_relation_can_be_recreated_after_hard_delete(self):
        relation = FinancialCategoriesEntitiesRelations.objects.create(
            entity=self.entity, category=self.category
        )
        relation_pk = relation.pk
        relation.delete()

        recreated = FinancialCategoriesEntitiesRelations.objects.create(
            entity=self.entity, category=self.category
        )
        self.assertNotEqual(relation_pk, recreated.pk)
        self.assertEqual(
            FinancialCategoriesEntitiesRelations.objects.filter(
                entity=self.entity, category=self.category
            ).count(),
            1,
        )

    def test_live_duplicate_relation_still_rejected(self):
        FinancialCategoriesEntitiesRelations.objects.create(
            entity=self.entity, category=self.category
        )
        with self.assertRaises(ValidationError):
            FinancialCategoriesEntitiesRelations.objects.create(
                entity=self.entity, category=self.category
            )
