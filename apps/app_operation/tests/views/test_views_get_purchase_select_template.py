"""GET tests for the purchase wizard's product-template picker filters."""

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.models import ProductTemplate
from apps.app_inventory.tests.general import make_user


class PurchaseSelectTemplateFilterTest(TestCase):
    """The picker filters templates by search text, nature, tracking and tag."""

    def setUp(self):
        self.client = Client()
        self.officer = make_user(username="officer_select", is_staff=True)
        self.project = Entity.create(EntityType.PROJECT, name="Farm")
        self.client.login(username="officer_select", password="testpass")

        self.calf = self._make_template(
            "Fattening Calves",
            nature=ProductTemplate.Nature.ANIMAL,
            tracking=ProductTemplate.TrackingMode.INDIVIDUAL,
            has_tag=True,
            name_ar="عجول التسمين",
            sub_category="Cattle",
        )
        self.feed = self._make_template(
            "Alfalfa Hay",
            nature=ProductTemplate.Nature.FEED,
            tracking=ProductTemplate.TrackingMode.COMMODITY,
            has_tag=False,
            sub_category="Forage",
        )
        self.milk = self._make_template(
            "Milk",
            nature=ProductTemplate.Nature.PRODUCT,
            tracking=ProductTemplate.TrackingMode.COMMODITY,
            has_tag=False,
        )

        session = self.client.session
        session[f"purchase_wizard_{self.project.pk}"] = {
            "date": "2026-01-01",
            "total_amount": "0",
        }
        session.save()

        self.url = reverse("purchase_select_template", kwargs={"pk": self.project.pk})

    def _make_template(self, name, *, nature, tracking, has_tag, **extra):
        template = ProductTemplate.objects.create(
            name=name,
            nature=nature,
            tracking_mode=tracking,
            has_tag=has_tag,
            default_unit="Head",
            **extra,
        )
        template.entities.add(self.project)
        return template

    def _names(self, response):
        return [template.name for template in response.context["templates"]]

    def test_without_filters_lists_every_project_template(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(
            self._names(response),
            ["Fattening Calves", "Alfalfa Hay", "Milk"],
        )

    def test_search_matches_name_arabic_name_and_sub_category(self):
        for query, expected in (
            ("alfalfa", "Alfalfa Hay"),
            ("عجول", "Fattening Calves"),
            ("forage", "Alfalfa Hay"),
        ):
            with self.subTest(query=query):
                response = self.client.get(self.url, {"q": query})
                self.assertEqual(self._names(response), [expected])

    def test_nature_filter(self):
        response = self.client.get(
            self.url, {"nature": ProductTemplate.Nature.FEED}
        )

        self.assertEqual(self._names(response), ["Alfalfa Hay"])
        self.assertEqual(response.context["active_nature"], "FEED")

    def test_tracking_filter(self):
        response = self.client.get(
            self.url, {"tracking": ProductTemplate.TrackingMode.INDIVIDUAL}
        )

        self.assertEqual(self._names(response), ["Fattening Calves"])

    def test_has_tag_filter(self):
        with_tag = self.client.get(self.url, {"has_tag": "yes"})
        without_tag = self.client.get(self.url, {"has_tag": "no"})

        self.assertEqual(self._names(with_tag), ["Fattening Calves"])
        self.assertCountEqual(
            self._names(without_tag), ["Alfalfa Hay", "Milk"]
        )

    def test_unknown_filter_values_are_ignored(self):
        response = self.client.get(
            self.url,
            {"nature": "NOPE", "tracking": "NOPE", "has_tag": "maybe"},
        )

        self.assertEqual(response.context["active_nature"], "")
        self.assertEqual(response.context["active_tracking"], "")
        self.assertEqual(response.context["active_has_tag"], "")
        self.assertFalse(response.context["has_filters"])
        self.assertEqual(response.context["total_count"], 3)

    def test_no_match_renders_empty_state(self):
        response = self.client.get(self.url, {"q": "does-not-exist"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._names(response), [])
        self.assertContains(response, "No product templates match these filters.")

    def test_expired_session_redirects_to_step_one(self):
        session = self.client.session
        session.pop(f"purchase_wizard_{self.project.pk}", None)
        session.save()

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse("purchase_wizard_step1", kwargs={"pk": self.project.pk}),
        )
