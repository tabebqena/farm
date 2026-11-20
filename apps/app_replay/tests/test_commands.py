"""Tests for the two management commands."""

import datetime
import json
import os
import tempfile
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.app_audit.models import ActionTrace
from apps.app_entity.models import EntityType
from apps.app_inventory.models import ProductTemplate
from apps.app_inventory.tests.general import make_entity
from apps.app_replay import bundle
from apps.app_replay.management.commands.replay_action_traces import _parse_moment


class ParseMomentTests(TestCase):
    def test_naive_value_becomes_utc(self):
        self.assertEqual(
            _parse_moment("2026-01-02T03:04:05"),
            datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
        )

    def test_date_only(self):
        self.assertEqual(_parse_moment("2026-01-02").date(), datetime.date(2026, 1, 2))

    def test_aware_value_is_kept(self):
        moment = _parse_moment("2026-01-02T03:04:05+02:00")
        self.assertEqual(moment.utcoffset(), datetime.timedelta(hours=2))

    def test_invalid_value(self):
        with self.assertRaises(CommandError):
            _parse_moment("not-a-date")


class ExportCommandTests(TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.path = os.path.join(self.directory, "bundle.json")

    def test_writes_a_bundle(self):
        out = StringIO()
        call_command("export_action_traces", output=self.path, stdout=out)
        with open(self.path, encoding="utf-8") as handle:
            doc = json.load(handle)
        self.assertEqual(doc["format"], bundle.FORMAT)
        self.assertEqual(doc["integrity"]["sha256"], bundle.compute_sha256(doc))
        self.assertIn("Wrote", out.getvalue())

    def test_stdout_mode(self):
        out = StringIO()
        call_command("export_action_traces", to_stdout=True, stdout=out)
        doc = json.loads(out.getvalue())
        self.assertEqual(doc["format"], bundle.FORMAT)

    def test_unwritable_path(self):
        with self.assertRaises(CommandError):
            call_command(
                "export_action_traces",
                output="/nonexistent-directory/bundle.json",
                stdout=StringIO(),
            )

    def test_unresolved_references_are_warned_about(self):
        template = ProductTemplate.objects.create(name="T")
        trace = ActionTrace.objects.create(
            action="app_inventory_producttemplate_add",
            path="/en/inventory/template/add/",
            method="POST",
            payload={"entities": ["999999"]},
            status="success",
        )
        trace.saves.create(
            app_label="app_inventory",
            model="producttemplate",
            object_id=str(template.pk),
            kind="create",
            new_shape={"name": "T"},
        )
        out = StringIO()
        call_command("export_action_traces", output=self.path, stdout=out)
        self.assertIn("Unresolved references", out.getvalue())


class ReplayCommandTests(TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.path = os.path.join(self.directory, "bundle.json")

    def _write(self, doc):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(bundle.dumps(doc))

    def _doc(self, traces):
        return {
            "format": bundle.FORMAT,
            "version": bundle.VERSION,
            "seed": {"rows": [], "fingerprint": {}},
            "users": [],
            "prelude": [],
            "traces": traces,
            "skipped": [],
        }

    def _entry(self, supported=True):
        return {
            "source_id": 1,
            "created_at": "2026-01-01T00:00:00+00:00",
            "method": "POST",
            "path": "/en/entities/person/add/",
            "view_name": "person_create",
            "view_kwargs": {},
            "actor": None,
            "payload": {},
            "saves": [],
            "supported": supported,
        }

    def test_missing_bundle_file(self):
        with self.assertRaises(CommandError):
            call_command("replay_action_traces", self.path, stdout=StringIO())

    def test_dry_run_succeeds(self):
        self._write(self._doc([self._entry()]))
        out = StringIO()
        call_command(
            "replay_action_traces", self.path, dry_run=True, stdout=out
        )
        self.assertIn("Dry run: 1 replayed", out.getvalue())

    def test_failure_raises_command_error(self):
        self._write(self._doc([self._entry(supported=False)]))
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command(
                "replay_action_traces",
                self.path,
                dry_run=True,
                stdout=out,
            )
        self.assertIn("failed", out.getvalue())

    def test_skip_unsupported_option(self):
        self._write(self._doc([self._entry(supported=False)]))
        out = StringIO()
        call_command(
            "replay_action_traces",
            self.path,
            dry_run=True,
            skip_unsupported=True,
            stdout=out,
        )
        self.assertIn("0 failed", out.getvalue())

    def test_date_window_options(self):
        self._write(self._doc([self._entry()]))
        out = StringIO()
        call_command(
            "replay_action_traces",
            self.path,
            dry_run=True,
            **{"from": "2025-01-01", "to": "2025-12-31"},
            stdout=out,
        )
        self.assertIn("0 replayed, 1 skipped", out.getvalue())
