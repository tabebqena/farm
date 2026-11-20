"""Tests for the policy registry and natural-key extraction."""

from django.test import TestCase

from apps.app_entity.models import EntityType, Stakeholder
from apps.app_inventory.tests.general import make_entity, make_person_entity
from apps.app_replay import naturals, policy


class PolicyTests(TestCase):
    def test_lookup_is_case_insensitive(self):
        self.assertIsNotNone(policy.policy_for("APP_ENTITY.ENTITY"))
        self.assertIsNone(policy.policy_for("app_missing.model"))

    def test_seeded_labels_only_include_seed_owned_models(self):
        labels = policy.seeded_labels()
        self.assertIn("app_entity.entity", labels)
        self.assertIn("app_inventory.producttemplate", labels)
        self.assertNotIn("app_entity.stakeholder", labels)
        self.assertEqual(list(labels), sorted(labels))


class NaturalKeyTests(TestCase):
    def test_scalars_and_relations(self):
        project = make_entity(EntityType.PROJECT, name="Farm")
        person = make_person_entity(name="Ali")
        link = Stakeholder.objects.create(
            parent=project, target=person, role="worker"
        )
        key = naturals.key_from_instance(link)
        self.assertEqual(
            key,
            [
                {"model": "app_entity.entity", "key": [EntityType.PROJECT, "Farm"]},
                {"model": "app_entity.entity", "key": [EntityType.PERSON, "Ali"]},
                "worker",
            ],
        )

    def test_unknown_relation_degrades_to_pk(self):
        project = make_entity(EntityType.PROJECT, name="Farm")
        person = make_person_entity(name="Ali")
        link = Stakeholder.objects.create(
            parent=project, target=person, role="worker"
        )
        # ``app_operation.operation`` has no policy, so an operation reference
        # is carried as a plain pk.
        key = naturals.key_from_instance(link, policy.Policy(label="test", natural=("pk",)))
        self.assertEqual(key, [link.pk])

    def test_no_policy_returns_none(self):
        self.assertIsNone(naturals.key_from_instance(None))
        self.assertIsNone(
            naturals.key_from_instance(
                make_person_entity(name="Solo"), policy.Policy(label="test", natural=())
            )
        )

    def test_value_that_raises_is_recorded_as_none(self):
        class _Broken:
            @property
            def name(self):
                raise RuntimeError("boom")

        self.assertEqual(
            naturals.key_from_instance(
                _Broken(), policy.Policy(label="test", natural=("name",))
            ),
            [None],
        )

    def test_key_from_shape_reads_scalars_and_relation_dicts(self):
        key = naturals.key_from_shape(
            "app_entity.stakeholder",
            {
                "parent": {"model": "app_entity.entity", "pk": 3},
                "target": {"model": "app_entity.entity", "pk": 7},
                "role": "worker",
            },
        )
        self.assertEqual(key, [3, 7, "worker"])

    def test_key_from_shape_without_policy(self):
        self.assertIsNone(naturals.key_from_shape("app_unknown.model", {}))

    def test_key_text(self):
        self.assertEqual(
            naturals.key_text("app_entity.entity", ["PROJECT", "Farm"]),
            "app_entity.entity:PROJECT|Farm",
        )
        self.assertEqual(
            naturals.key_text("app_entity.entity", None),
            "app_entity.entity:<no natural key>",
        )
        self.assertEqual(
            naturals.key_text("app_entity.entity", [None, "x"]),
            "app_entity.entity:|x",
        )
