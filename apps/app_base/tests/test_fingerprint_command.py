"""Tests for the ``fingerprint`` management command.

The command backs the "skip the backup when nothing changed" decision in
``scripts/backup.sh``, so the tests pin down both directions: every business
write must change the hash, and the churn that happens on a login-only day
(sessions, audit rows, ``last_login``/``updated_at``) must not.
"""

import os
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import Group, update_last_login
from django.core.management import call_command
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.app_base.models import User
from apps.app_audit.models import DB_Event
from apps.app_note.models import Note


def fingerprint(**options):
    """Run the command and return its ``key=value`` output as a dict."""
    stdout = StringIO()
    call_command("fingerprint", stdout=stdout, **options)
    return dict(line.split("=", 1) for line in stdout.getvalue().splitlines())


class FingerprintCommandTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        # LIFO cleanups: disable the override before removing the directory.
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)

        self.user = User.objects.create_user("fingerprint-user", password="secret")
        self.note = Note.objects.create(
            title="Fingerprint note",
            body="body",
            author=self.user,
        )

    def test_output_shape(self):
        values = fingerprint()
        self.assertEqual(values["algo"], "2")
        self.assertTrue(values["db"].startswith("sha256:"))
        self.assertTrue(values["media"].startswith("sha256:"))

    def test_stable_between_calls(self):
        first = fingerprint()
        second = fingerprint()
        self.assertEqual(first["db"], second["db"])
        self.assertEqual(first["media"], second["media"])

    def test_business_create_changes_database_hash(self):
        before = fingerprint()["db"]
        Note.objects.create(title="New", body="new", author=self.user)
        self.assertNotEqual(before, fingerprint()["db"])

    def test_business_update_changes_database_hash(self):
        before = fingerprint()["db"]
        self.note.title = "Renamed"
        self.note.save()
        self.assertNotEqual(before, fingerprint()["db"])

    def test_hard_delete_changes_database_hash(self):
        before = fingerprint()["db"]
        self.note.delete()
        self.assertNotEqual(before, fingerprint()["db"])

    def test_login_stamp_changes_database_hash(self):
        """Algo 2 hashes app_audit: a login journals SaveLog rows, so it counts."""
        before = fingerprint()["db"]
        with override_settings(FARM_TRACKING_ENABLED=True):
            update_last_login(None, self.user)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_login)
        self.assertNotEqual(before, fingerprint()["db"])

    def test_user_business_edit_changes_database_hash(self):
        before = fingerprint()["db"]
        self.user.is_active = False
        self.user.save()
        self.assertNotEqual(before, fingerprint()["db"])

    def test_group_membership_changes_database_hash(self):
        """M2M through rows are written without a User.save(), so they need
        the auto-created models in the hash."""
        before = fingerprint()["db"]
        self.user.groups.add(Group.objects.create(name="operators"))
        self.assertNotEqual(before, fingerprint()["db"])

    def test_audit_rows_change_database_hash(self):
        """SaveLog/ActionTrace are hashed (algo 2): deletion evidence is backed up."""
        before = fingerprint()["db"]
        DB_Event.objects.create(
            app_label="app_note",
            model="note",
            object_id=str(self.note.pk),
            action="delete",
            old_state={"title": "x"},
            state_hash="legacy-hash",
        )
        self.assertNotEqual(before, fingerprint()["db"])

    def test_notebook_export_range_does_not_change_database_hash(self):
        from datetime import datetime, timezone as dt_timezone

        from apps.app_entity.models import Entity, EntityType

        entity = Entity.create(EntityType.PROJECT, name="Fingerprint Notebook")
        before = fingerprint()["db"]
        entity.record_notebook_export_range(
            exported_from=None,
            exported_through=datetime(2026, 12, 20, 2, 0, tzinfo=dt_timezone.utc),
            source_name="notebooks/nb/sources/s1",
        )
        self.assertEqual(before, fingerprint()["db"])

    def test_session_rows_do_not_change_database_hash(self):
        from django.contrib.sessions.models import Session

        before = fingerprint()["db"]
        Session.objects.create(
            session_key="fp-test-session",
            session_data="{}",
            expire_date=timezone.now() + timezone.timedelta(days=1),
        )
        self.assertEqual(before, fingerprint()["db"])

    def test_counter_increment_changes_database_hash(self):
        from django.contrib.contenttypes.models import ContentType

        from apps.app_base.models import NumberCounter

        before = fingerprint()["db"]
        NumberCounter.objects.create(
            scope_content_type=ContentType.objects.get_for_model(self.note),
            scope_id=self.note.pk,
            scope_id_2=0,
            kind=NumberCounter.Kind.TRANSACTION_BATCH,
            next_value=5,
        )
        self.assertNotEqual(before, fingerprint()["db"])

    def test_migration_row_changes_database_hash(self):
        before = fingerprint()["db"]
        MigrationRecorder.Migration.objects.create(
            app="fingerprint_test",
            name="0001_initial",
            applied=timezone.now(),
        )
        self.assertNotEqual(before, fingerprint()["db"])

    def test_media_add_and_touch_change_media_hash(self):
        before = fingerprint()["media"]

        media_file = Path(self.media.name, "photo.jpg")
        media_file.write_bytes(b"first")
        added = fingerprint()["media"]
        self.assertNotEqual(before, added)

        os.utime(media_file, ns=(1_000_000_000, 2_000_000_000))
        self.assertNotEqual(added, fingerprint()["media"])

        media_file.unlink()
        self.assertEqual(before, fingerprint()["media"])

    def test_no_media_skips_the_media_hash(self):
        Path(self.media.name, "photo.jpg").write_bytes(b"data")
        self.assertEqual(fingerprint(no_media=True)["media"], "sha256:none")

    def test_missing_media_root_is_stable(self):
        os.rmdir(self.media.name)
        first = fingerprint()["media"]
        self.assertEqual(first, fingerprint()["media"])

    def test_vanishing_media_file_is_skipped(self):
        """A file deleted between os.walk and stat must not fail the run."""
        target = Path(self.media.name, "gone.jpg")
        target.write_bytes(b"data")
        real_stat = Path.stat

        def flaky_stat(path, *args, **kwargs):
            if path == target:
                raise OSError("vanished")
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", flaky_stat):
            values = fingerprint()
        self.assertTrue(values["media"].startswith("sha256:"))
