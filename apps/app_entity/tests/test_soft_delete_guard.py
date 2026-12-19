"""
Hard-delete parent guard tests.

Deleting a parent that still has dependent rows outside the deletion set is
refused with a ``ValidationError`` naming what to delete (or reverse) first —
mirroring the DB ``PROTECT`` semantics. Relations a model lists in
``_hard_delete_auto_relations`` are collected (hard-deleted) automatically
instead of blocking, which lets a model break circular references. Nothing
is partially deleted when the guard blocks.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import ContactInfo, Entity, EntityType, Stakeholder, StakeholderRole
from apps.app_inventory.models import Product, ProductTemplate


def _make_entity(name, entity_type=EntityType.PERSON):
    """A normal (non-virtual) entity."""
    return Entity.create(entity_type, name=name)


class EntityGuardTests(TestCase):
    """A parent with dependents cannot be deleted until they go first."""

    def setUp(self):
        self.parent = _make_entity("Guarded Entity", EntityType.PROJECT)
        self.template = ProductTemplate.objects.create(
            name="Tagged Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            sub_category="Cattle",
            tracking_mode=ProductTemplate.TrackingMode.INDIVIDUAL,
            default_unit="Head",
            has_tag=True,
        )

    def _live_child_product(self, tag="G-1"):
        return Product.objects.create(
            product_template=self.template,
            entity=self.parent,
            unit_price=Decimal("10.00"),
            quantity=1,
            unique_id=tag,
        )

    def test_delete_blocked_while_child_exists(self):
        """Deleting a parent with a (non-auto) child raises ValidationError."""
        self._live_child_product()

        with self.assertRaises(ValidationError) as ctx:
            self.parent.delete()

        message = str(ctx.exception)
        self.assertIn("cannot be deleted", message)
        self.assertIn("product", message)  # names the dependent to remove first
        self.assertTrue(Entity.objects.filter(pk=self.parent.pk).exists())

    def test_auto_children_untouched_when_guard_blocks(self):
        """A failed delete must not partially delete auto children."""
        child = self._live_child_product()
        contact = ContactInfo.objects.create(
            entity=self.parent, contact_type="email", value="guard@example.test", label="work"
        )

        with self.assertRaises(ValidationError):
            self.parent.delete()

        self.assertTrue(ContactInfo.objects.filter(pk=contact.pk).exists())
        self.assertTrue(Product.objects.filter(pk=child.pk).exists())
        self.assertTrue(Entity.objects.filter(pk=self.parent.pk).exists())

    def test_product_child_cannot_be_directly_deleted(self):
        """Leaf-up via Product.delete() is refused (origin-operation path only)."""
        child = self._live_child_product()
        with self.assertRaises(ValidationError):
            child.delete()
        self.assertTrue(Product.objects.filter(pk=child.pk).exists())

    def test_user_linked_entity_is_blocked_and_named(self):
        """The user row behind Entity.user is a named blocker (forward O2O)."""
        from apps.app_base.tests.general import make_officer

        officer = make_officer(username="entity_owner")
        entity = Entity(entity_type=EntityType.PERSON, name="Owned Entity", user=officer)
        entity.save()

        blockers = entity.get_delete_blockers()
        self.assertTrue(any("user" in b for b in blockers), blockers)
        with self.assertRaises(ValidationError):
            entity.delete()
        self.assertTrue(Entity.objects.filter(pk=entity.pk).exists())

    def test_get_delete_blockers_lists_dependents(self):
        child = self._live_child_product()
        blockers = self.parent.get_delete_blockers()
        self.assertTrue(any("product" in b for b in blockers))

    def test_leaf_up_delete_succeeds_after_blocker_removed(self):
        """Deleting an allowed blocker child first lets the parent be deleted."""
        from apps.app_entity.models import EntityFile

        entity_pk = self.parent.pk
        file_row = EntityFile.objects.create(
            entity=self.parent, title="doc", file="entity_files/2026/doc.pdf"
        )
        with self.assertRaises(ValidationError):
            self.parent.delete()
        file_row.delete()
        self.parent.delete()
        self.assertFalse(Entity.objects.filter(pk=entity_pk).exists())


class EntityAutoDeleteTests(TestCase):
    """Relations in ``_hard_delete_auto_relations`` are deleted with the parent."""

    def test_owned_contact_deleted_with_entity(self):
        entity = _make_entity("Auto Contact Entity")
        contact = ContactInfo.objects.create(
            entity=entity,
            contact_type="email",
            value="a@b.test",
            label="work",
        )
        entity_pk, contact_pk = entity.pk, contact.pk

        entity.delete()

        self.assertFalse(Entity.objects.filter(pk=entity_pk).exists())
        self.assertFalse(ContactInfo.objects.filter(pk=contact_pk).exists())


class CircularStakeholderTests(TestCase):
    """Auto-relations break circular references (two entities linked both ways)."""

    def test_mutually_linked_entities_are_deletable(self):
        p = _make_entity("Circular P")
        q = _make_entity("Circular Q")
        s1 = Stakeholder.objects.create(
            parent=p, target=q, role=StakeholderRole.VENDOR, active=True
        )
        s2 = Stakeholder.objects.create(
            parent=q, target=p, role=StakeholderRole.VENDOR, active=True
        )
        p_pk, q_pk, s1_pk, s2_pk = p.pk, q.pk, s1.pk, s2.pk

        # Without the auto list this would deadlock: p is referenced by s1
        # (parent) and s2 (target). Both are auto-collected, so p goes.
        p.delete()
        self.assertFalse(Stakeholder.objects.filter(pk=s1_pk).exists())
        self.assertFalse(Stakeholder.objects.filter(pk=s2_pk).exists())
        self.assertFalse(Entity.objects.filter(pk=p_pk).exists())

        # q no longer has links, so it is deletable too.
        q.delete()
        self.assertFalse(Entity.objects.filter(pk=q_pk).exists())
