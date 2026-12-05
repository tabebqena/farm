"""Tests for the two-step roundtrip pipeline and its management command."""

import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from apps.app_replay import bundle, roundtrip
from apps.app_replay.roundtrip import (
    RoundtripError,
    RoundtripResult,
    StepResult,
    _database_url,
    _guard_exportable,
    _operation_content_type_id,
    _source_path,
    _user_table,
    run_roundtrip,
)
from apps.app_replay.tests.test_compare import _write_db

#: The configured user model's table (``app_base_user`` under the custom model).
USER_TABLE = get_user_model()._meta.db_table


class Completed:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeRunner:
    """Records the subprocess calls and fabricates their side effects."""

    def __init__(self):
        self.calls = []
        self.export_docs = {}  # DJANGO_DATABASE_URL (or None) -> bundle doc
        self.replay_files = {}  # DJANGO_DATABASE_URL -> prepared DB file
        self.db_paths = {}  # DJANGO_DATABASE_URL -> DB file path to write
        self.fail_arg = None  # substring of args that fails

    def __call__(self, args, env, cwd, capture_output, text):
        args = list(args)
        self.calls.append((args, dict(env)))
        if self.fail_arg and any(self.fail_arg in a for a in args):
            return Completed(1, "", f"boom: {self.fail_arg}")
        url = env.get("DJANGO_DATABASE_URL")
        if "export_action_traces" in args:
            doc = self.export_docs[url]
            path = Path(args[args.index("-o") + 1])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(bundle.dumps(doc), encoding="utf-8")
            return Completed(0, f"Wrote {path}", "")
        if "dumpdata" in args:
            path = Path(args[args.index("-o") + 1])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                '[{"model": "auth.user", "pk": 1, '
                '"fields": {"username": "officer"}}]',
                encoding="utf-8",
            )
            return Completed(0, "", "")
        if "replay_action_traces" in args:
            source = self.replay_files.get(url)
            if source is not None:
                target = self.db_paths[url]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(source, target)
            return Completed(0, "111 replayed, 0 skipped, 0 failed", "")
        return Completed(0, "", "")


def _bundle_doc(traces=2, skipped=0, prelude=0):
    return {
        "format": bundle.FORMAT,
        "version": bundle.VERSION,
        "source": {"trace_count": traces, "skipped_count": skipped},
        "seed": {"rows": []},
        "users": [],
        "prelude": [{"model": "x"} for _ in range(prelude)],
        "traces": list(range(traces)),
        "skipped": [{"reason": "skipped"} for _ in range(skipped)],
    }


def _source_db_tables():
    """DB1 with a hard-delete gap (ops 1 and 3) plus an entityfile row."""
    return {
        "django_content_type": (
            ["id", "app_label", "model"],
            [(1, "app_operation", "operation")],
        ),
        "app_operation_operation": (
            ["id", "created_at", "updated_at", "deleted_at", "operation_type", "amount"],
            [
                (1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100),
                (3, "2026-01-03", "2026-01-03", None, "PURCHASE", 300),
            ],
        ),
        "app_inventory_inventorymovementline": (
            ["id", "created_at", "updated_at", "deleted_at", "operation_id", "quantity"],
            [
                (1, "2026-01-01", "2026-01-01", None, 1, "1.00"),
                (2, "2026-01-03", "2026-01-03", None, 3, "2.00"),
            ],
        ),
        "app_transaction_transaction": (
            ["id", "created_at", "updated_at", "deleted_at", "content_type_id", "object_id", "description"],
            [(1, "2026-01-01", "2026-01-01", None, 1, "3", "Payment for Purchase #3")],
        ),
        "app_entity_entityfile": (["id", "title"], [(1, "photo.jpg")]),
        USER_TABLE: (
            ["id", "username", "password", "last_login", "date_joined"],
            [(1, "officer", "src-hash", None, "2026-01-01")],
        ),
    }


def _replayed_db_tables():
    """DB2/DB3: contiguous ids, no entityfile, fresh user hash.

    Timestamps match the source exactly: the replay preserves them.
    """
    tables = _source_db_tables()
    tables["app_operation_operation"] = (
        tables["app_operation_operation"][0],
        [
            (1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100),
            (2, "2026-01-03", "2026-01-03", None, "PURCHASE", 300),
        ],
    )
    tables["app_inventory_inventorymovementline"] = (
        tables["app_inventory_inventorymovementline"][0],
        [
            (1, "2026-01-01", "2026-01-01", None, 1, "1.00"),
            (2, "2026-01-03", "2026-01-03", None, 2, "2.00"),
        ],
    )
    tables["app_transaction_transaction"] = (
        tables["app_transaction_transaction"][0],
        [(1, "2026-01-01", "2026-01-01", None, 1, "2", "Payment for Purchase #2")],
    )
    tables["app_entity_entityfile"] = (["id", "title"], [])
    tables[USER_TABLE] = (
        tables[USER_TABLE][0],
        [(1, "officer", "tgt-hash", None, "2026-11-20")],
    )
    return tables


class RoundtripPipelineTests(SimpleTestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.workdir = self.directory / "work"
        self.db1 = self.directory / "db1.sqlite3"
        self.db2 = self.workdir / "roundtrip-step1.sqlite3"
        self.db3 = self.workdir / "roundtrip-step2.sqlite3"
        self.db2_url = _database_url(self.db2)
        self.db3_url = _database_url(self.db3)
        self.db1_url = f"sqlite:////{self.db1}"

        _write_db(self.db1, _source_db_tables())

        prepared2 = self.directory / "prepared-db2.sqlite3"
        prepared3 = self.directory / "prepared-db3.sqlite3"
        _write_db(prepared2, _replayed_db_tables())
        _write_db(prepared3, _replayed_db_tables())

        self.runner = FakeRunner()
        self.runner.export_docs = {
            self.db1_url: _bundle_doc(traces=2, skipped=1),
            self.db2_url: _bundle_doc(traces=2),
        }
        self.runner.replay_files = {
            self.db2_url: prepared2,
            self.db3_url: prepared3,
        }
        self.runner.db_paths = {self.db2_url: self.db2, self.db3_url: self.db3}

    def _run(self, **kwargs):
        return run_roundtrip(
            db1_url=self.db1_url,
            workdir=self.workdir,
            runner=self.runner,
            stdout=lambda text: None,
            **kwargs,
        )

    def test_happy_path_passes_and_cleans_up(self):
        result = self._run()
        self.assertTrue(result.ok)
        names = [step.name for step in result.steps]
        self.assertIn("step 1: compare db1 vs db2", names)
        self.assertIn("step 2: compare db2 vs db3", names)
        self.assertIn("cross-check: compare db1 vs db3", names)
        self.assertTrue(all(step.ok for step in result.steps))
        # intermediate artifacts are removed on success
        self.assertFalse(self.db2.exists())
        self.assertFalse(self.db3.exists())
        self.assertFalse((self.workdir / "roundtrip-step1.json").exists())
        self.assertFalse((self.workdir / "roundtrip-step2.json").exists())
        # the subprocess sequence
        bundle1 = self.workdir / "roundtrip-step1.json"
        bundle2 = self.workdir / "roundtrip-step2.json"
        commands = [args[2:] for args, _ in self.runner.calls]
        self.assertEqual(
            commands,
            [
                ["export_action_traces", "-o", str(bundle1)],
                ["migrate", "--no-input"],
                ["seed"],
                ["replay_action_traces", str(bundle1)],
                ["export_action_traces", "-o", str(bundle2)],
                ["migrate", "--no-input"],
                ["seed"],
                ["replay_action_traces", str(bundle2)],
            ],
        )
        urls = [env.get("DJANGO_DATABASE_URL") for _, env in self.runner.calls]
        self.assertEqual(urls[0], self.db1_url)
        self.assertEqual(urls[3], self.db2_url)
        self.assertEqual(urls[4], self.db2_url)
        self.assertEqual(urls[7], self.db3_url)

    def test_keep_retains_artifacts(self):
        result = self._run(keep=True)
        self.assertTrue(result.ok)
        self.assertTrue(self.db2.exists())
        self.assertTrue(self.db3.exists())
        self.assertTrue((self.workdir / "roundtrip-step1.json").exists())
        self.assertTrue((self.workdir / "roundtrip-step2.json").exists())

    def test_dumpdata_writes_and_keeps_three_json_dumps(self):
        result = self._run(dumpdata=True)
        self.assertTrue(result.ok)

        bundle1 = self.workdir / "roundtrip-step1.json"
        bundle2 = self.workdir / "roundtrip-step2.json"
        dump1 = self.workdir / "roundtrip-db1.json"
        dump2 = self.workdir / "roundtrip-db2.json"
        dump3 = self.workdir / "roundtrip-db3.json"
        commands = [args[2:] for args, _ in self.runner.calls]
        self.assertEqual(
            commands,
            [
                ["export_action_traces", "-o", str(bundle1)],
                ["dumpdata", "--format", "json", "-o", str(dump1)],
                ["migrate", "--no-input"],
                ["seed"],
                ["replay_action_traces", str(bundle1)],
                ["dumpdata", "--format", "json", "-o", str(dump2)],
                ["export_action_traces", "-o", str(bundle2)],
                ["migrate", "--no-input"],
                ["seed"],
                ["replay_action_traces", str(bundle2)],
                ["dumpdata", "--format", "json", "-o", str(dump3)],
            ],
        )
        urls = [env.get("DJANGO_DATABASE_URL") for _, env in self.runner.calls]
        self.assertEqual(urls[0], self.db1_url)
        self.assertEqual(urls[1], self.db1_url)
        self.assertEqual(urls[5], self.db2_url)
        self.assertEqual(urls[10], self.db3_url)

        # The dumps are the deliverable: kept even without --keep, while the
        # intermediate databases and bundles are removed.
        for dump in (dump1, dump2, dump3):
            self.assertTrue(dump.exists())
            self.assertIn("auth.user", dump.read_text(encoding="utf-8"))
        self.assertFalse(self.db2.exists())
        self.assertFalse(self.db3.exists())
        self.assertFalse(bundle1.exists())
        self.assertFalse(bundle2.exists())

    def test_source_with_prelude_rows_aborts(self):
        self.runner.export_docs[self.db1_url] = _bundle_doc(prelude=2)
        with self.assertRaises(RoundtripError) as ctx:
            self._run()
        self.assertIn("prelude", str(ctx.exception))
        self.assertFalse(self.db2.exists())  # nothing was replayed yet

    def test_source_without_traces_aborts(self):
        self.runner.export_docs[self.db1_url] = _bundle_doc(traces=0)
        with self.assertRaises(RoundtripError) as ctx:
            self._run()
        self.assertIn("no action traces", str(ctx.exception))

    def test_replay_failure_aborts(self):
        self.runner.fail_arg = "replay_action_traces"
        with self.assertRaises(RoundtripError) as ctx:
            self._run()
        self.assertIn("command failed", str(ctx.exception))

    def test_step2_export_with_skips_aborts(self):
        self.runner.export_docs[self.db2_url] = _bundle_doc(skipped=1)
        with self.assertRaises(RoundtripError) as ctx:
            self._run()
        self.assertIn("zero skips", str(ctx.exception))

    def test_step2_trace_count_mismatch_aborts(self):
        self.runner.export_docs[self.db2_url] = _bundle_doc(traces=1)
        with self.assertRaises(RoundtripError) as ctx:
            self._run()
        self.assertIn("vanished", str(ctx.exception))

    def test_comparison_failure_marks_the_step(self):
        broken = self.directory / "prepared-db2-broken.sqlite3"
        tables = _replayed_db_tables()
        columns, rows = tables["app_inventory_inventorymovementline"]
        rows = [list(row) for row in rows]
        rows[1][-1] = "9.99"  # wrong quantity in the replay
        tables["app_inventory_inventorymovementline"] = (columns, rows)
        _write_db(broken, tables)
        self.runner.replay_files[self.db2_url] = broken

        result = self._run()
        self.assertFalse(result.ok)
        compare_steps = [
            step
            for step in result.steps
            if step.name.startswith(("step 1: compare", "cross-check"))
        ]
        self.assertTrue(any(not step.ok for step in compare_steps))

    def test_user_table_swap_is_accepted_in_step_1(self):
        """The migration roundtrip: legacy auth_user source vs custom table target."""
        legacy = _source_db_tables()
        legacy.pop(USER_TABLE)
        legacy["auth_user"] = (
            ["id", "username", "password", "last_login", "date_joined"],
            [(1, "officer", "src-hash", None, "2026-01-01")],
        )
        self.db1.unlink()  # drop the leftover tables from setUp's write
        _write_db(self.db1, legacy)
        # prepared2/prepared3 use USER_TABLE (the new schema) already.

        result = self._run()
        self.assertTrue(result.ok, result.steps)
        compare_step = next(
            step for step in result.steps if step.name == "step 1: compare db1 vs db2"
        )
        lines = "\n".join(compare_step.lines)
        self.assertIn("schema migration", lines)

    def test_bundle_option_skips_the_step1_export(self):
        provided = self.directory / "provided-bundle.json"
        provided.write_text(
            bundle.dumps(_bundle_doc(traces=2, skipped=1)), encoding="utf-8"
        )

        result = self._run(bundle_path=provided)
        self.assertTrue(result.ok, result.steps)
        names = [step.name for step in result.steps]
        self.assertIn("step 1: bundle", names)
        commands = [args[2:] for args, _ in self.runner.calls]
        self.assertNotIn(
            ["export_action_traces", "-o", str(self.workdir / "roundtrip-step1.json")],
            commands,
        )
        self.assertIn(
            ["export_action_traces", "-o", str(self.workdir / "roundtrip-step2.json")],
            commands,
        )


class RoundtripHelperTests(SimpleTestCase):
    def test_database_url_inside_base_dir_is_relative(self):
        from django.conf import settings

        path = settings.BASE_DIR / "tmp" / "x.sqlite3"
        self.assertEqual(_database_url(path), "sqlite:///tmp/x.sqlite3")

    def test_database_url_outside_base_dir_is_absolute(self):
        path = Path(tempfile.mkdtemp()) / "x.sqlite3"
        self.assertEqual(_database_url(path), f"sqlite:////{path}")

    def test_source_path_from_url(self):
        from django.conf import settings

        self.assertEqual(
            _source_path("sqlite:///db.sqlite3"), str(settings.BASE_DIR / "db.sqlite3")
        )
        self.assertEqual(
            _source_path("sqlite:////var/lib/farm.sqlite3"), "/var/lib/farm.sqlite3"
        )

    def test_source_path_rejects_postgres(self):
        with self.assertRaises(RoundtripError):
            _source_path("postgres://user:pass@host/db")

    def test_operation_content_type_id(self):
        directory = Path(tempfile.mkdtemp())
        path = directory / "db.sqlite3"
        _write_db(
            path,
            {
                "django_content_type": (
                    ["id", "app_label", "model"],
                    [(1, "app_operation", "operation")],
                )
            },
        )
        self.assertEqual(_operation_content_type_id(path), 1)
        path.unlink()
        _write_db(
            path,
            {
                "django_content_type": (
                    ["id", "app_label", "model"],
                    [(2, "auth", "user")],
                )
            },
        )
        with self.assertRaises(RoundtripError):
            _operation_content_type_id(path)

    def test_guard_exportable(self):
        with self.assertRaises(RoundtripError):
            _guard_exportable({"prelude": [1], "traces": [1]}, "x", False)
        with self.assertRaises(RoundtripError):
            _guard_exportable({"prelude": [], "traces": []}, "x", False)
        with self.assertRaises(RoundtripError):
            _guard_exportable(
                {"prelude": [], "traces": [1], "skipped": [1]}, "x", True
            )
        _guard_exportable(
            {"prelude": [], "traces": [1], "skipped": [1]}, "x", False
        )


class VerifyRoundtripCommandTests(SimpleTestCase):
    @mock.patch("apps.app_replay.roundtrip.run_roundtrip")
    def test_success_prints_steps(self, run):
        run.return_value = RoundtripResult(
            [
                StepResult("step 1: export", True, ["2 trace(s)"]),
                StepResult("step 1: compare db1 vs db2", True, ["2/2 table(s) identical"]),
            ]
        )
        out = StringIO()
        call_command("verify_replay_roundtrip", dumpdata=True, stdout=out)
        self.assertIn("Roundtrip verification passed", out.getvalue())
        self.assertTrue(run.call_args.kwargs["dumpdata"])

    @mock.patch("apps.app_replay.roundtrip.run_roundtrip")
    def test_failure_raises_command_error(self, run):
        run.return_value = RoundtripResult(
            [StepResult("step 2: compare db2 vs db3", False, ["1/2 table(s) identical"])]
        )
        with self.assertRaises(CommandError) as ctx:
            call_command("verify_replay_roundtrip", stdout=StringIO())
        self.assertIn("kept in", str(ctx.exception))

    @mock.patch("apps.app_replay.roundtrip.run_roundtrip")
    def test_pipeline_errors_become_command_errors(self, run):
        run.side_effect = RoundtripError("boom")
        with self.assertRaises(CommandError) as ctx:
            call_command("verify_replay_roundtrip", stdout=StringIO())
        self.assertIn("boom", str(ctx.exception))
