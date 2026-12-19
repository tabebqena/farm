"""Tests for per-entity ``notebook_uid`` and the entity detail upload button."""

import json
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from apps.app_base.notebooklm_client import ConfigError
from apps.app_entity.forms import PersonForm, ProjectForm
from apps.app_entity.models import Entity, EntityType

User = get_user_model()


class NotebookUidModelTests(TestCase):
    def test_uid_normalizes_for_all_entity_types(self):
        person = Entity.create(
            EntityType.PERSON, name="UID Person", notebook_uid="notebooks/nb-123"
        )
        self.assertEqual(person.notebook_uid, "nb-123")

        project = Entity.create(
            EntityType.PROJECT,
            name="UID Project",
            notebook_uid="https://notebook.google.com/notebook/nb-456?x=1",
        )
        self.assertEqual(project.notebook_uid, "nb-456")

    def test_invalid_uid_is_rejected(self):
        with self.assertRaises(ValidationError):
            Entity.create(
                EntityType.PERSON, name="Bad UID Person", notebook_uid="bad uid!"
            )

    def test_forms_expose_and_normalize_notebook_uid(self):
        person = Entity.create(EntityType.PERSON, name="Form Person")
        project = Entity.create(EntityType.PROJECT, name="Form Project")
        officer = User.objects.create_user(
            username="uid_staff", password="x", is_staff=True
        )

        self.assertIn("notebook_uid", PersonForm().fields)
        self.assertIn("notebook_uid", ProjectForm().fields)

        for form_class, instance in (
            (PersonForm, person),
            (ProjectForm, project),
        ):
            form = form_class(
                data={
                    "name": instance.name,
                    "description": "",
                    "notebook_uid": "notebooks/form-nb-1",
                    "active": "on",
                },
                instance=instance,
                user=officer,
            )
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            instance.refresh_from_db()
            self.assertEqual(instance.notebook_uid, "form-nb-1")

            bad = form_class(
                data={
                    "name": instance.name,
                    "description": "",
                    "notebook_uid": "not valid!",
                    "active": "on",
                },
                instance=instance,
                user=officer,
            )
            self.assertFalse(bad.is_valid())
            self.assertIn("notebook_uid", bad.errors)


class NotebookTargetCommandTests(TestCase):
    def test_prints_entity_target_json(self):
        entity = Entity.create(
            EntityType.PROJECT, name="Target Project", notebook_uid="nb-target"
        )
        out = StringIO()
        call_command(
            "entity_notebook_target", "--entity-id", str(entity.pk), stdout=out
        )
        data = json.loads(out.getvalue())
        self.assertEqual(data["entity_id"], entity.pk)
        self.assertEqual(data["name"], "Target Project")
        self.assertEqual(data["notebook_uid"], "nb-target")

    def test_missing_entity_raises_command_error(self):
        with self.assertRaises(CommandError):
            call_command("entity_notebook_target", "--entity-id", "999999")


class EntityNotebookUploadViewTests(TestCase):
    def setUp(self):
        from django.test import Client

        self.client = Client()
        self.staff = User.objects.create_user(
            username="nb_staff", password="testpass", is_staff=True
        )
        self.reader = User.objects.create_user(
            username="nb_reader", password="testpass", is_staff=False
        )
        self.project = Entity.create(
            EntityType.PROJECT,
            name="Notebook Project",
            notebook_uid="nb-1",
        )
        self.person = Entity.create(
            EntityType.PERSON,
            name="Notebook Person",
            notebook_uid="nb-2",
        )
        self.url = reverse(
            "entity_notebook_upload", kwargs={"pk": self.project.pk}
        )

    def test_button_visible_for_entity_with_uid_and_staff(self):
        self.client.force_login(self.staff)

        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.project.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("entity_notebook_upload", kwargs={"pk": self.project.pk}))
        self.assertContains(response, "Upload to NotebookLM")

        # Person entity with a notebook UID also gets a button (all entity types).
        person_response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.person.pk})
        )
        self.assertContains(person_response, "Upload to NotebookLM")

    def test_button_hidden_without_uid_or_for_read_only(self):
        no_uid = Entity.create(EntityType.PROJECT, name="No Notebook Project")
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": no_uid.pk})
        )
        self.assertNotContains(response, "Upload to NotebookLM")

        self.client.force_login(self.reader)
        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.project.pk})
        )
        self.assertNotContains(response, "Upload to NotebookLM")

    def test_upload_success_calls_notebook_and_redirects(self):
        self.client.force_login(self.staff)
        with mock.patch(
            "apps.app_entity.views.notebook_upload.upload_entity_markdown",
            return_value={
                "name": "notebooks/nb-1/sources/s1",
                "displayName": "Farm database — Notebook Project (#1)",
                "state": "PROCESSING",
            },
        ) as upload:
            response = self.client.post(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            reverse("entity_detail", kwargs={"pk": self.project.pk}),
        )
        upload.assert_called_once()
        entity_arg, data, display_name = upload.call_args.args
        self.assertEqual(entity_arg.pk, self.project.pk)
        self.assertIn("# Farm Financial Database — Entity Export", data.decode())
        self.assertIn("notebook_uid", data.decode())  # entity table includes the field
        self.assertIn("Notebook Project", display_name)

    def test_upload_without_uid_is_rejected(self):
        self.client.force_login(self.staff)
        no_uid = Entity.create(EntityType.PROJECT, name="No UID Project")
        with mock.patch(
            "apps.app_entity.views.notebook_upload.upload_entity_markdown"
        ) as upload:
            response = self.client.post(
                reverse("entity_notebook_upload", kwargs={"pk": no_uid.pk}),
                follow=True,
            )
        self.assertEqual(response.status_code, 200)
        upload.assert_not_called()
        self.assertContains(response, "no NotebookLM notebook UID")

    def test_upload_api_error_shows_message(self):
        self.client.force_login(self.staff)
        with mock.patch(
            "apps.app_entity.views.notebook_upload.upload_entity_markdown",
            side_effect=ConfigError("NotebookLM uploads are not configured"),
        ):
            response = self.client.post(self.url, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "NotebookLM upload failed")

    def test_read_only_post_is_forbidden(self):
        self.client.force_login(self.reader)
        with mock.patch(
            "apps.app_entity.views.notebook_upload.upload_entity_markdown"
        ) as upload:
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 403)
        upload.assert_not_called()

    def test_get_is_not_allowed(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)
