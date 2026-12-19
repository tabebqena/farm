"""Model tests for the notes app."""

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.app_entity.models import Entity, EntityType

from ..models import (
    NOTE_EXCERPT_LENGTH,
    Note,
    NoteScope,
    NoteVisibility,
)

User = get_user_model()


class NoteModelTests(TestCase):
    """Validation, visibility and display helpers on :class:`Note`."""

    def setUp(self):
        self.user = User.objects.create_user(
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

    def make_note(self, **kwargs):
        values = {
            "title": "A note",
            "body": "Note body",
            "scope": NoteScope.APP,
            "visibility": NoteVisibility.PRIVATE,
            "author": self.user,
        }
        values.update(kwargs)
        return Note.objects.create(**values)

    def test_app_note_saves_without_project(self):
        note = self.make_note()
        self.assertEqual(note.scope, NoteScope.APP)
        self.assertIsNone(note.project)
        self.assertEqual(str(note), "A note")

    def test_project_note_requires_project(self):
        with self.assertRaises(ValidationError):
            self.make_note(scope=NoteScope.PROJECT)

    def test_project_note_rejects_non_project_entity(self):
        with self.assertRaises(ValidationError):
            self.make_note(scope=NoteScope.PROJECT, project=self.person)

    def test_app_note_rejects_project(self):
        with self.assertRaises(ValidationError):
            self.make_note(scope=NoteScope.APP, project=self.project)

    def test_project_note_saves(self):
        note = self.make_note(scope=NoteScope.PROJECT, project=self.project)
        self.assertEqual(note.project, self.project)

    def test_visible_to_regular_user(self):
        mine = self.make_note(title="Mine")
        visible = self.make_note(title="Visible", visibility=NoteVisibility.VISIBLE)
        hidden = self.make_note(title="Hidden", author=self.other)

        titles = set(Note.objects.visible_to(self.user).values_list("title", flat=True))
        self.assertEqual(titles, {mine.title, visible.title})
        self.assertNotIn(hidden.title, titles)

    def test_visible_to_staff_sees_every_note(self):
        self.make_note(title="Mine")
        self.make_note(title="Hidden", author=self.other)

        titles = set(
            Note.objects.visible_to(self.staff).values_list("title", flat=True)
        )
        self.assertEqual(titles, {"Mine", "Hidden"})

    def test_visible_to_anonymous_is_empty(self):
        self.make_note()
        self.assertFalse(Note.objects.visible_to(None).exists())

    def test_short_body_is_not_truncated(self):
        note = self.make_note(body="short")
        self.assertEqual(note.body_excerpt, "short")
        self.assertEqual(note.body_remainder, "")
        self.assertFalse(note.is_truncated)

    def test_long_body_is_truncated_on_word_boundary(self):
        body = "word " * 200
        note = self.make_note(body=body)
        self.assertTrue(note.is_truncated)
        self.assertLessEqual(len(note.body_excerpt), NOTE_EXCERPT_LENGTH)
        self.assertTrue(body.startswith(note.body_excerpt))
        self.assertNotIn("…", note.body_excerpt)
        self.assertTrue(note.body_remainder)

    def test_deleting_project_deletes_its_notes(self):
        note = self.make_note(scope=NoteScope.PROJECT, project=self.project)
        note_pk = note.pk
        self.project.delete()
        self.assertFalse(Note.objects.filter(pk=note_pk).exists())
