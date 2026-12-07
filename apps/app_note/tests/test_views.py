"""View tests for the notes app."""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType

from ..models import Note, NoteScope, NoteVisibility

User = get_user_model()


class NoteViewTests(TestCase):
    """Create, list, edit and project-detail behaviour of notes."""

    def setUp(self):
        self.client = Client()
        self.author = User.objects.create_user(
            username="note_author", password="testpass"
        )
        self.other = User.objects.create_user(
            username="note_other", password="testpass"
        )
        self.staff = User.objects.create_user(
            username="note_staff", password="testpass", is_staff=True
        )
        self.project = Entity.create(EntityType.PROJECT, name="Notes Project")
        self.person = Entity.create(EntityType.PERSON, name="Notes Person")

    def login(self, user=None):
        user = user or self.author
        self.client.login(username=user.username, password="testpass")

    def make_note(self, **kwargs):
        values = {
            "title": "A note",
            "body": "Note body",
            "scope": NoteScope.APP,
            "visibility": NoteVisibility.PRIVATE,
            "author": self.author,
        }
        values.update(kwargs)
        return Note.objects.create(**values)

    def test_list_requires_login(self):
        response = self.client.get(reverse("note_list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_create_app_note(self):
        self.login()
        response = self.client.post(
            reverse("note_create"),
            {
                "title": "General note",
                "body": "Some body",
                "scope": NoteScope.APP,
                "project": "",
                "visibility": NoteVisibility.PRIVATE,
            },
        )
        self.assertRedirects(response, reverse("note_list"))
        note = Note.objects.get(title="General note")
        self.assertEqual(note.author, self.author)
        self.assertEqual(note.scope, NoteScope.APP)
        self.assertIsNone(note.project)

    def test_create_project_note_redirects_to_project(self):
        self.login()
        response = self.client.post(
            reverse("note_create"),
            {
                "title": "Project note",
                "body": "Some body",
                "scope": NoteScope.PROJECT,
                "project": self.project.pk,
                "visibility": NoteVisibility.VISIBLE,
            },
        )
        self.assertRedirects(
            response, reverse("entity_detail", kwargs={"pk": self.project.pk})
        )
        note = Note.objects.get(title="Project note")
        self.assertEqual(note.project, self.project)

    def test_project_scope_without_project_is_rejected(self):
        self.login()
        response = self.client.post(
            reverse("note_create"),
            {
                "title": "Missing project",
                "body": "Some body",
                "scope": NoteScope.PROJECT,
                "project": "",
                "visibility": NoteVisibility.PRIVATE,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Note.objects.filter(title="Missing project").exists())

    def test_app_scope_clears_posted_project(self):
        self.login()
        self.client.post(
            reverse("note_create"),
            {
                "title": "Cleared project",
                "body": "Some body",
                "scope": NoteScope.APP,
                "project": self.project.pk,
                "visibility": NoteVisibility.PRIVATE,
            },
        )
        note = Note.objects.get(title="Cleared project")
        self.assertIsNone(note.project)

    def test_list_shows_only_permitted_notes(self):
        self.make_note(title="My private")
        self.make_note(title="Shared note", visibility=NoteVisibility.VISIBLE)
        self.make_note(title="Other private", author=self.other)

        self.login()
        response = self.client.get(reverse("note_list"))
        self.assertContains(response, "My private")
        self.assertContains(response, "Shared note")
        self.assertNotContains(response, "Other private")

    def test_staff_list_shows_private_notes_of_others(self):
        self.make_note(title="Other private", author=self.other)
        self.login(self.staff)
        response = self.client.get(reverse("note_list"))
        self.assertContains(response, "Other private")

    def test_list_filters_by_scope_and_search(self):
        self.make_note(title="App note", body="alpha")
        self.make_note(
            title="Scoped note",
            body="beta",
            scope=NoteScope.PROJECT,
            project=self.project,
        )

        self.login()
        response = self.client.get(reverse("note_list"), {"scope": "project"})
        self.assertNotContains(response, "App note")
        self.assertContains(response, "Scoped note")

        response = self.client.get(reverse("note_list"), {"q": "alpha"})
        self.assertContains(response, "App note")
        self.assertNotContains(response, "Scoped note")

    def test_project_detail_shows_permitted_notes_only(self):
        self.make_note(
            title="My project note",
            scope=NoteScope.PROJECT,
            project=self.project,
        )
        self.make_note(
            title="Shared project note",
            scope=NoteScope.PROJECT,
            project=self.project,
            visibility=NoteVisibility.VISIBLE,
        )
        self.make_note(
            title="Other private note",
            scope=NoteScope.PROJECT,
            project=self.project,
            author=self.other,
        )

        self.login()
        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.project.pk})
        )
        self.assertContains(response, "My project note")
        self.assertContains(response, "Shared project note")
        self.assertNotContains(response, "Other private note")

    def test_project_inline_create(self):
        self.login()
        response = self.client.post(
            reverse("project_note_create", kwargs={"pk": self.project.pk}),
            {
                "title": "Inline note",
                "body": "Created from the project page",
                "visibility": NoteVisibility.VISIBLE,
            },
        )
        self.assertRedirects(
            response, reverse("entity_detail", kwargs={"pk": self.project.pk})
        )
        note = Note.objects.get(title="Inline note")
        self.assertEqual(note.scope, NoteScope.PROJECT)
        self.assertEqual(note.project, self.project)
        self.assertEqual(note.author, self.author)

    def test_project_inline_create_rejects_person(self):
        self.login()
        response = self.client.post(
            reverse("project_note_create", kwargs={"pk": self.person.pk}),
            {"title": "x", "body": "y", "visibility": NoteVisibility.PRIVATE},
        )
        self.assertEqual(response.status_code, 404)

    def test_author_can_edit_note(self):
        note = self.make_note(title="Before")
        self.login()
        response = self.client.get(reverse("note_edit", kwargs={"pk": note.pk}))
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            reverse("note_edit", kwargs={"pk": note.pk}),
            {
                "title": "After",
                "body": "Updated body",
                "scope": NoteScope.APP,
                "project": "",
                "visibility": NoteVisibility.VISIBLE,
            },
        )
        self.assertRedirects(response, reverse("note_list"))
        note.refresh_from_db()
        self.assertEqual(note.title, "After")
        self.assertEqual(note.visibility, NoteVisibility.VISIBLE)

    def test_other_user_cannot_edit_note(self):
        note = self.make_note()
        self.login(self.other)
        response = self.client.get(reverse("note_edit", kwargs={"pk": note.pk}))
        self.assertEqual(response.status_code, 404)

    def test_staff_can_edit_any_note(self):
        note = self.make_note(author=self.other)
        self.login(self.staff)
        response = self.client.get(reverse("note_edit", kwargs={"pk": note.pk}))
        self.assertEqual(response.status_code, 200)

    def test_long_note_renders_show_more_link(self):
        note = self.make_note(title="Long note", body="long body " * 100)
        self.login()
        response = self.client.get(reverse("note_list"))
        self.assertContains(response, "Show more")
        self.assertContains(response, f'id="note-rest-{note.pk}"')
        self.assertContains(response, note.body_excerpt)

    def test_no_delete_endpoint(self):
        note = self.make_note()
        self.login()
        response = self.client.post(f"/notes/{note.pk}/delete/")
        self.assertEqual(response.status_code, 404)
        note.refresh_from_db()
        self.assertIsNone(note.deleted_at)
