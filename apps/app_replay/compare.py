"""Row-by-row comparison of two SQLite databases for replay verification.

The two-step replay test compares databases table by table and column by
column, using multiset (``Counter``) equality so rows are matched by content,
not by primary key. Timestamps are compared like every other column: the
export/replay pipeline preserves the source's ``created_at`` / ``updated_at``
(seed rows included), so they must match.

Step 1 compares the live database with a replay of it. The only accepted
differences are the documented ones:

* auto-increment ids — the source may have gaps left by grace-window hard
  deletes, so ids (and the ``operation_id`` references, the
  ``transaction.object_id`` values and the ``transaction.description`` texts
  that embed them) may shift; an ``operation_id`` mapping aligns them;
* ``app_entity_entityfile`` — file-upload traces are skipped on export, so the
  replay has no such rows (``empty_target_tables``);
* the user table's ``password``/``last_login``/``date_joined`` — the user is
  created fresh with a new hash (the table name resolves through
  ``get_user_model()._meta.db_table``, so it follows the custom user model);
* provenance tables (``app_audit_*``, ``app_replay_*``) — never compared; the
  bundle is the archive and SaveLog rows are regenerated on every replay;
* ``app_base_numbercounter`` — persistent batch/tag counters are stateful
  history: replay rebuilds them from live rows, so after a hard-deleted
  product the replay's counter can legitimately be lower than the source's
  (accepted divergence; business tables are compared, counters are not).

Step 1 of the User-model migration also accepts the **user-table swap**
(``accept_user_table_swap``): the source carries the legacy ``auth_user``
while the target carries the custom user table — the pair is noted, not
compared.

Step 2 compares the replay with a replay of the replay: it runs entirely on
the new schema, so the comparison includes the ``id`` columns and must be
byte-identical, timestamps included (the operation-id map it builds is
necessarily the identity map).
"""

import dataclasses
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Mapping

from django.contrib.auth import get_user_model

NULL = "<NULL>"

PROVENANCE_PREFIXES = ("app_audit_", "app_replay_")
IGNORED_TABLE_PREFIXES = ("django_", "sqlite_")
IGNORED_TABLES = frozenset({"app_base_numbercounter"})

#: The legacy ``django.contrib.auth`` user table (pre custom-user-model).
LEGACY_USER_TABLE = "auth_user"

#: ``transaction.description`` embeds operation ids in these shapes, always in
#: the trailing position of the text; a matched number is rewritten only when
#: it is a key of the operation-id map, so other numbers (amounts, quantities,
#: entity ids mid-text) are never touched.
DESCRIPTION_PATTERNS = (
    re.compile(r"\((\d+)\)\s*$"),
    re.compile(r"#(\d+)\s*$"),
    re.compile(r"\b([A-Z][A-Z0-9_]{1,})\s+(\d+)\s*$"),
    re.compile(r"\bOperation\s+(\d+)\s*$"),
)


class ComparisonError(Exception):
    """The databases cannot be compared (e.g. no consistent operation-id map)."""


@dataclasses.dataclass(frozen=True)
class Rules:
    """What a comparison accepts as a difference.

    ``operation_id_map`` maps source operation ids to target operation ids;
    ``None`` means identity. ``operation_content_type_id`` is the content-type
    id of ``app_operation.operation`` (identical in both databases; the caller
    asserts that), used to decide which ``transaction.object_id`` values refer
    to operations. ``ignore_columns`` lists columns skipped everywhere;
    ``empty_target_tables`` lists tables whose source rows come from skipped
    traces and whose target must therefore be empty.

    ``user_ignored`` names the credential columns skipped on the user table;
    ``user_table`` (default: ``get_user_model()._meta.db_table``) names that
    table. ``accept_user_table_swap`` accepts the legacy ``auth_user`` →
    custom-table schema swap (step 1 of the User-model migration): the two
    user tables are noted instead of compared.
    """

    ignore_columns: frozenset = frozenset({"id"})
    empty_target_tables: frozenset = frozenset()
    operation_id_map: Mapping[int, int] | None = None
    operation_content_type_id: int | None = None
    user_ignored: frozenset = frozenset({"password", "last_login", "date_joined"})
    user_table: str | None = None
    accept_user_table_swap: bool = False


#: Step 1: the live database vs its replay — ids may shift (hard-delete gaps),
#: file-upload rows exist only in the source. Timestamps must match: the
#: export/replay pipeline preserves them.
STEP1_RULES = Rules(
    empty_target_tables=frozenset({"app_entity_entityfile"}),
)

#: Step 2: replay vs replay of the replay — ids are compared; the only accepted
#: differences are the fresh user credential/date columns. Timestamps are
#: compared and must be byte-identical.
STEP2_RULES = Rules(ignore_columns=frozenset())


def _connect(path: Path | str) -> sqlite3.Connection:
    return sqlite3.connect(str(path))


def _table_names(con: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}


def _is_ignored_table(name: str) -> bool:
    return (
        name in IGNORED_TABLES
        or name.startswith(IGNORED_TABLE_PREFIXES)
        or name.startswith(PROVENANCE_PREFIXES)
    )


def normalize_description(text: str, id_map: Mapping[int, int] | None) -> str:
    """Rewrite the operation ids embedded in *text* through *id_map*.

    Only numbers that are keys of *id_map* are rewritten, in four well-known
    shapes (``(9)``, ``#25``, ``EXPENSE 28``, ``Operation 13``), so unrelated
    digits (amounts, quantities) survive untouched.
    """
    if not text or not id_map:
        return text

    for pattern in DESCRIPTION_PATTERNS:
        def replace(match, pattern=pattern):
            groups = match.groups()
            digits = groups[-1]
            mapped = id_map.get(int(digits))
            if mapped is None:
                return match.group(0)
            start, end = match.span(len(groups))
            return (
                match.group(0)[: start - match.start()]
                + str(mapped)
                + match.group(0)[end - match.start() :]
            )

        text = pattern.sub(replace, text)
    return text


def _map_operation_id(value, id_map: Mapping[int, int] | None) -> str:
    if value is None:
        return NULL
    if not id_map:
        return str(value)
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value)
    return str(id_map.get(number, number))


def build_operation_id_map(
    src_path: Path | str, tgt_path: Path | str
) -> dict[int, int]:
    """Pair operations by creation order and map source ids to target ids.

    Both sides list the same operations in the same creation order (a
    grace-window hard delete removes whole operations on the source, which is
    exactly the gap this map realigns). The pairing is verified pairwise: every
    column except ``id`` — the three timestamps included — must be equal for
    each pair, otherwise the databases are too different for the map to be
    trustworthy.
    """
    src = _connect(src_path)
    tgt = _connect(tgt_path)
    try:
        src_ids = [
            row[0]
            for row in src.execute(
                "SELECT id FROM app_operation_operation ORDER BY id"
            )
        ]
        tgt_ids = [
            row[0]
            for row in tgt.execute(
                "SELECT id FROM app_operation_operation ORDER BY id"
            )
        ]
        if len(src_ids) != len(tgt_ids):
            raise ComparisonError(
                "cannot build an operation-id map: "
                f"{len(src_ids)} source operations vs {len(tgt_ids)} target "
                "operations"
            )

        check_columns = sorted(
            _columns(src, "app_operation_operation") - {"id"}
        )
        if not check_columns:
            raise ComparisonError(
                "cannot verify the operation-id map: the operation table has "
                "no comparable columns"
            )
        quoted = ", ".join(check_columns)
        src_rows = {
            row[0]: row[1:]
            for row in src.execute(
                f"SELECT id, {quoted} FROM app_operation_operation ORDER BY id"
            )
        }
        tgt_rows = {
            row[0]: row[1:]
            for row in tgt.execute(
                f"SELECT id, {quoted} FROM app_operation_operation ORDER BY id"
            )
        }
        mapping: dict[int, int] = {}
        for src_id, tgt_id in zip(src_ids, tgt_ids):
            if src_rows[src_id] != tgt_rows[tgt_id]:
                raise ComparisonError(
                    "cannot build a consistent operation-id map: operation "
                    f"{src_id} (source) and {tgt_id} (target) differ on "
                    f"{', '.join(check_columns)}"
                )
            mapping[src_id] = tgt_id
        return mapping
    finally:
        src.close()
        tgt.close()


@dataclasses.dataclass
class TableResult:
    """The outcome for one table."""

    table: str
    ok: bool
    note: str = ""
    diffs: list = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class ComparisonReport:
    """The outcome of one database-to-database comparison."""

    src: str
    tgt: str
    tables: list  # list[TableResult]

    @property
    def ok(self) -> bool:
        return all(table.ok for table in self.tables)

    @property
    def diff_count(self) -> int:
        return sum(1 for table in self.tables if not table.ok)


def _counter(con: sqlite3.Connection, table: str, column: str, rules: Rules):
    """Multiset of a column's values, normalized through the rules.

    ``rules.operation_id_map`` maps *this side's* operation ids to the other
    side's, so callers pass it for the source connection and ``None`` for the
    target (whose ids are already contiguous).
    """
    if table == "app_transaction_transaction" and column == "object_id":
        if (
            rules.operation_id_map is not None
            and rules.operation_content_type_id is None
        ):
            raise ComparisonError(
                "transaction.object_id cannot be aligned without the "
                "operation content-type id"
            )
        counter: Counter = Counter()
        for ct_id, object_id in con.execute(
            "SELECT content_type_id, object_id "
            "FROM app_transaction_transaction"
        ):
            if (
                rules.operation_id_map is not None
                and ct_id == rules.operation_content_type_id
            ):
                object_id = _map_operation_id(object_id, rules.operation_id_map)
            counter[f"{ct_id}:{object_id}"] += 1
        return counter

    counter = Counter()
    for (value,) in con.execute(f"SELECT {column} FROM {table}"):
        if column == "operation_id":
            value = _map_operation_id(value, rules.operation_id_map)
        elif table == "app_transaction_transaction" and column == "description":
            value = normalize_description(value, rules.operation_id_map)
        counter[NULL if value is None else str(value)] += 1
    return counter


def _diff_samples(a: Counter, b: Counter, limit: int = 4) -> tuple[list, list]:
    """A few examples of the values that differ (source-only, target-only)."""
    only_a = list((a - b).elements())
    only_b = list((b - a).elements())
    return only_a[:limit], only_b[:limit]


def compare_databases(
    src_path: Path | str, tgt_path: Path | str, rules: Rules
) -> ComparisonReport:
    """Compare *src_path* with *tgt_path* under *rules*."""
    user_table = rules.user_table or get_user_model()._meta.db_table
    src = _connect(src_path)
    tgt = _connect(tgt_path)
    try:
        src_tables = {name for name in _table_names(src) if not _is_ignored_table(name)}
        tgt_tables = {name for name in _table_names(tgt) if not _is_ignored_table(name)}
        results: list[TableResult] = []

        for table in sorted(src_tables):
            if (
                table == LEGACY_USER_TABLE
                and rules.accept_user_table_swap
                and user_table != LEGACY_USER_TABLE
            ):
                results.append(
                    TableResult(
                        table,
                        True,
                        note=f"legacy user table replaced by {user_table} "
                        "(schema migration)",
                    )
                )
                continue
            if table not in tgt_tables:
                results.append(
                    TableResult(table, False, note="table missing in target")
                )
                continue

            if table in rules.empty_target_tables:
                count = tgt.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
                if count == 0:
                    results.append(
                        TableResult(
                            table,
                            True,
                            note="source-only rows (skipped traces); "
                            "target empty, as expected",
                        )
                    )
                else:
                    results.append(
                        TableResult(
                            table,
                            False,
                            note=f"target has {count} row(s); expected none "
                            "(file-upload traces are skipped on export)",
                        )
                    )
                continue

            src_cols = _columns(src, table)
            tgt_cols = _columns(tgt, table)
            diffs: list[str] = []
            for column in sorted(src_cols & tgt_cols):
                if column in rules.ignore_columns:
                    continue
                if table in (user_table, LEGACY_USER_TABLE) and column in rules.user_ignored:
                    continue
                a = _counter(src, table, column, rules)
                b = _counter(
                    tgt,
                    table,
                    column,
                    dataclasses.replace(rules, operation_id_map=None),
                )
                if a != b:
                    only_a, only_b = _diff_samples(a, b)
                    diffs.append(f"{column}: src-only {only_a} tgt-only {only_b}")
            for column in sorted(src_cols - tgt_cols):
                diffs.append(f"{column}: column missing in target")
            for column in sorted(tgt_cols - src_cols):
                diffs.append(f"{column}: column only in target")

            results.append(TableResult(table, not diffs, diffs=diffs))

        for table in sorted(tgt_tables - src_tables):
            if (
                table == user_table
                and rules.accept_user_table_swap
                and LEGACY_USER_TABLE in src_tables
            ):
                results.append(
                    TableResult(
                        table,
                        True,
                        note=f"custom user table replaces {LEGACY_USER_TABLE} "
                        "(schema migration)",
                    )
                )
                continue
            results.append(
                TableResult(table, False, note="table only in target")
            )

        return ComparisonReport(
            src=str(src_path), tgt=str(tgt_path), tables=results
        )
    finally:
        src.close()
        tgt.close()
