"""GET tests for the purchase wizard's product-template picker.

Filtering is client-side, so the view always renders every template assigned to
the project; these tests pin the markup the browser-side filter relies on.
"""

from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.models import ProductTemplate
from apps.app_inventory.tests.general import make_user


class PurchaseSelectTemplateViewTest(TestCase):
    """The picker renders all templates plus the client-side filter hooks."""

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
            animal_type="Cow",
        )
        self.feed = self._make_template(
            "Alfalfa Hay",
            nature=ProductTemplate.Nature.FEED,
            tracking=ProductTemplate.TrackingMode.COMMODITY,
            has_tag=False,
            sub_category="Forage",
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

    def test_renders_every_assigned_template(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(
            [template.name for template in response.context["templates"]],
            ["Fattening Calves", "Alfalfa Hay"],
        )

    def test_query_parameters_do_not_filter_server_side(self):
        """The URL stays clean; stray GET params must not narrow the list."""
        response = self.client.get(
            self.url,
            {"q": "alfalfa", "nature": "FEED", "tracking": "COMMODITY"},
        )

        self.assertEqual(
            [template.name for template in response.context["templates"]],
            ["Fattening Calves", "Alfalfa Hay"],
        )

    def test_cards_expose_client_filter_data(self):
        response = self.client.get(self.url)
        content = response.content.decode()

        self.assertIn("data-template-card", content)
        self.assertIn('data-nature="ANIMAL"', content)
        self.assertIn('data-nature="FEED"', content)
        self.assertIn('data-tracking="INDIVIDUAL"', content)
        self.assertIn('data-tracking="COMMODITY"', content)
        self.assertIn('data-has-tag="yes"', content)
        self.assertIn('data-has-tag="no"', content)
        # Search haystack: lowercased name, Arabic name, sub-category and
        # animal type.
        self.assertIn(
            "fattening calves عجول التسمين cattle cow",
            content,
        )
        self.assertIn("alfalfa hay  forage ", content)

    def test_filter_controls_and_states_are_rendered(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'id="filter-q"')
        self.assertContains(response, 'id="filter-nature"')
        self.assertContains(response, 'id="filter-tracking"')
        self.assertContains(response, 'id="filter-has-tag"')
        self.assertContains(response, 'id="filter-clear"')
        self.assertContains(response, 'id="filter-result-count"')
        self.assertContains(response, "No product templates match these filters.")

    def test_no_templates_assigned_renders_setup_warning(self):
        ProductTemplate.objects.all().delete()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "No product templates are assigned to this project.",
        )
        self.assertNotContains(response, 'id="template-grid"')

    def test_expired_session_redirects_to_step_one(self):
        session = self.client.session
        session.pop(f"purchase_wizard_{self.project.pk}", None)
        session.save()

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse("purchase_wizard_step1", kwargs={"pk": self.project.pk}),
        )
