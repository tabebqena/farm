"""Two-step replay-verification pipeline (the "roundtrip" test).

Step 1 — export the source database into a bundle, replay it into a fresh,
seeded database, and compare the two row by row (see ``compare.py`` for the
accepted differences).

Step 2 — export the replayed database, replay that bundle into a third
database, and compare all three pair by pair. The second database has no
hard-delete gaps, no file-upload rows and no skipped traces, so the step-2
comparison includes the ``id`` columns and must be byte-identical.

With ``dumpdata=True`` the pipeline additionally runs ``manage.py dumpdata``
(JSON) on each of the three databases and keeps the results as
``roundtrip-db1.json``/``roundtrip-db2.json``/``roundtrip-db3.json`` in the
work directory, so an external diff tool can compare them. Those raw dumps
carry the same documented differences the comparator accepts (the
hard-delete id ripple in db1, fresh provenance rows, fresh user credentials)
— for a clean external diff, compare db2 against db3, which is
byte-identical, timestamps included.

Guards: a database whose journal contains ``replay_prelude`` rows cannot be
re-exported (prelude rows are not part of any bundle), so the pipeline aborts
instead of silently dropping them; the same goes for step 2 when the replayed
database's export skips traces — the fixed point only holds when everything
replays again.
"""

import dataclasses
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Callable

from django.conf import settings
from django.db import connections

from apps.app_replay import bundle, compare


class RoundtripError(Exception):
    """The verification pipeline cannot complete."""


@dataclasses.dataclass
class StepResult:
    name: str
    ok: bool
    lines: list = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class RoundtripResult:
    steps: list  # list[StepResult]

    @property
    def ok(self) -> bool:
        return all(step.ok for step in self.steps)


def _database_url(path: Path) -> str:
    """The ``DJANGO_DATABASE_URL`` that makes the settings open *path*."""
    try:
        relative = path.relative_to(settings.BASE_DIR)
    except ValueError:
        relative = None
    if relative is not None and not str(relative).startswith(".."):
        return f"sqlite:///{relative}"
    return f"sqlite:////{path}"


def _source_path(db1_url: str | None) -> str:
    """Resolve the source database's file path from its URL."""
    if db1_url:
        from farm.settings import parse_database_url

        parsed = parse_database_url(db1_url)
        if not parsed or parsed["ENGINE"] != "django.db.backends.sqlite3":
            raise RoundtripError(
                "the roundtrip verifier supports SQLite databases only"
            )
        return str(parsed["NAME"])
    return str(connections["default"].settings_dict["NAME"])


def _run(
    runner: Callable,
    args: list,
    env: dict,
    stdout: Callable,
    quiet: bool = False,
):
    completed = runner(
        args,
        env=env,
        cwd=str(settings.BASE_DIR),
        capture_output=True,
        text=True,
    )
    if completed.stdout and not quiet:
        stdout(completed.stdout.strip())
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RoundtripError(
            f"command failed ({completed.returncode}): "
            f"{' '.join(args[-4:])}"
            + (f"\n{detail[-2000:]}" if detail else "")
        )
    return completed


def _guard_exportable(doc: dict, label: str, require_no_skips: bool):
    """Refuse to re-export a journal that the bundle cannot carry fully."""
    if doc.get("prelude"):
        raise RoundtripError(
            f"{label}: the database has {len(doc['prelude'])} prelude row(s), "
            "which bundles cannot carry — aborting instead of dropping them"
        )
    if not doc.get("traces"):
        raise RoundtripError(f"{label}: the database has no action traces")
    if require_no_skips and doc.get("skipped"):
        raise RoundtripError(
            f"{label}: the export skipped {len(doc['skipped'])} trace(s) — "
            "step 2 requires the replayed database to export with zero skips"
        )


def _operation_content_type_id(path: str | Path) -> int:
    """The content-type id of ``app_operation.operation`` in *path*'s DB."""
    con = sqlite3.connect(str(path))
    try:
        row = con.execute(
            "SELECT id FROM django_content_type "
            "WHERE app_label = 'app_operation' AND model = 'operation'"
        ).fetchone()
    finally:
        con.close()
    if row is None:
        raise RoundtripError(
            f"{path}: no app_operation.operation content type — is the "
            "database migrated?"
        )
    return row[0]


def _user_table(path: str | Path) -> str | None:
    """The user table in *path*'s DB (``auth_user`` or the custom table)."""
    con = sqlite3.connect(str(path))
    try:
        row = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('auth_user', 'app_base_user')"
        ).fetchone()
    finally:
        con.close()
    return row[0] if row else None


def run_roundtrip(
    *,
    db1_url: str | None,
    workdir: Path,
    keep: bool = False,
    dumpdata: bool = False,
    bundle_path: Path | None = None,
    runner: Callable = subprocess.run,
    stdout: Callable = print,
) -> RoundtripResult:
    """Run both verification steps and return the per-step results.

    ``runner`` receives ``(args, env, cwd, capture_output, text)`` like
    :func:`subprocess.run`; tests inject a fake. On success the intermediate
    databases and bundles are removed unless *keep* is set; on failure they
    are kept for inspection. With *dumpdata*, a ``manage.py dumpdata`` JSON
    file is written for each database and always kept.

    With *bundle_path*, step 1 does not export ``db1`` — it replays the given
    bundle instead. That is the User-model migration mode: the bundle was
    exported under the old schema (old code), while the replay runs under the
    new one, so exporting from the old database with the new code is
    impossible. The step-1 comparison then accepts the user-table swap.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    manage = [sys.executable, str(settings.BASE_DIR / "manage.py")]
    bundle1_path = workdir / "roundtrip-step1.json"
    bundle2_path = workdir / "roundtrip-step2.json"
    db2_path = workdir / "roundtrip-step1.sqlite3"
    db3_path = workdir / "roundtrip-step2.sqlite3"
    db1_path = _source_path(db1_url)
    db1_env = {"DJANGO_DATABASE_URL": db1_url} if db1_url else {}
    db2_env = {"DJANGO_DATABASE_URL": _database_url(db2_path)}
    db3_env = {"DJANGO_DATABASE_URL": _database_url(db3_path)}
    steps: list[StepResult] = []

    def record(name: str, ok: bool, *lines: str):
        steps.append(StepResult(name, ok, list(lines)))

    def run(db_path_env: dict, *args: str, quiet: bool = False):
        return _run(
            runner,
            manage + list(args),
            {**os.environ, **db_path_env},
            stdout,
            quiet=quiet,
        )

    def dump(db_path_env: dict, name: str) -> Path:
        """Run ``manage.py dumpdata`` against one database and keep the file."""
        path = workdir / f"roundtrip-{name}.json"
        run(
            db_path_env,
            "dumpdata",
            "--format",
            "json",
            "-o",
            str(path),
            quiet=True,
        )
        stdout(f"Wrote {path}")
        return path

    # ── Step 1: export DB1 → replay into DB2 → compare ────────────────────
    if bundle_path is not None:
        bundle1_path = bundle_path
        record("step 1: bundle", True, f"replaying {bundle1_path}")
    else:
        run(db1_env, "export_action_traces", "-o", str(bundle1_path))
        record(
            "step 1: export",
            True,
            f"{len(bundle.load(bundle1_path)['traces'])} trace(s) exported",
        )
    doc1 = bundle.load(bundle1_path)
    _guard_exportable(doc1, "step 1 bundle", require_no_skips=False)
    record(
        "step 1: bundle check",
        True,
        f"{len(doc1['traces'])} trace(s), "
        f"{len(doc1.get('skipped', []))} skipped, "
        f"{len(doc1.get('prelude', []))} prelude row(s)",
    )
    if dumpdata:
        dump(db1_env, "db1")

    db2_path.unlink(missing_ok=True)
    run(db2_env, "migrate", "--no-input", quiet=True)
    run(db2_env, "seed", quiet=True)
    run(db2_env, "replay_action_traces", str(bundle1_path))
    record("step 1: replay into db2", True)
    if dumpdata:
        dump(db2_env, "db2")

    operation_ct = _operation_content_type_id(db1_path)
    if _operation_content_type_id(db2_path) != operation_ct:
        raise RoundtripError(
            "operation content-type id drifted between db1 and db2"
        )
    mapping = compare.build_operation_id_map(db1_path, db2_path)
    db1_user = _user_table(db1_path)
    db2_user = _user_table(db2_path)
    user_swap = (
        db1_user is not None
        and db2_user is not None
        and db1_user != db2_user
    )
    report1 = compare.compare_databases(
        db1_path,
        db2_path,
        dataclasses.replace(
            compare.STEP1_RULES,
            operation_id_map=mapping,
            operation_content_type_id=operation_ct,
            accept_user_table_swap=user_swap,
        ),
    )
    _record_report(record, "step 1: compare db1 vs db2", report1)

    # ── Step 2: export DB2 → replay into DB3 → compare all three ──────────
    run(db2_env, "export_action_traces", "-o", str(bundle2_path))
    doc2 = bundle.load(bundle2_path)
    _guard_exportable(doc2, "step 2 export", require_no_skips=True)
    if len(doc2["traces"]) != len(doc1["traces"]):
        raise RoundtripError(
            f"step 2 export: {len(doc2['traces'])} trace(s) vs "
            f"{len(doc1['traces'])} in step 1 — a trace vanished in the "
            "replay"
        )
    record(
        "step 2: export",
        True,
        f"{len(doc2['traces'])} trace(s), 0 skipped, 0 prelude row(s)",
    )

    db3_path.unlink(missing_ok=True)
    run(db3_env, "migrate", "--no-input", quiet=True)
    run(db3_env, "seed", quiet=True)
    run(db3_env, "replay_action_traces", str(bundle2_path))
    record("step 2: replay into db3", True)
    if dumpdata:
        dump(db3_env, "db3")

    if _operation_content_type_id(db3_path) != operation_ct:
        raise RoundtripError(
            "operation content-type id drifted between db2 and db3"
        )
    mapping2 = compare.build_operation_id_map(db2_path, db3_path)
    report2 = compare.compare_databases(
        db2_path,
        db3_path,
        dataclasses.replace(
            compare.STEP2_RULES,
            operation_id_map=mapping2,
            operation_content_type_id=operation_ct,
        ),
    )
    _record_report(record, "step 2: compare db2 vs db3", report2)
    report3 = compare.compare_databases(
        db1_path,
        db3_path,
        dataclasses.replace(
            compare.STEP1_RULES,
            operation_id_map=mapping,
            operation_content_type_id=operation_ct,
            accept_user_table_swap=user_swap,
        ),
    )
    _record_report(record, "cross-check: compare db1 vs db3", report3)

    if not keep:
        for path in (bundle1_path, bundle2_path, db2_path, db3_path):
            path.unlink(missing_ok=True)
    return RoundtripResult(steps)


def _record_report(
    record: Callable, name: str, report: compare.ComparisonReport
) -> None:
    """Turn a comparison report into one recorded step."""
    identical = sum(1 for table in report.tables if table.ok)
    lines = [f"{identical}/{len(report.tables)} table(s) identical"]
    for table in report.tables:
        status = "OK" if table.ok else "DIFF"
        detail = table.note if table.ok else "; ".join(table.diffs or [table.note])
        lines.append(
            f"  {table.table}: {status}"
            + (f" — {detail}" if detail else "")
        )
    record(name, report.ok, *lines)
