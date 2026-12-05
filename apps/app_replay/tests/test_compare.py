"""Tests for the row-by-row database comparator (``app_replay.compare``)."""

import dataclasses
import shutil
import sqlite3
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase

from apps.app_replay import compare
from apps.app_replay.compare import (
    STEP1_RULES,
    STEP2_RULES,
    ComparisonError,
    Rules,
    build_operation_id_map,
    compare_databases,
    normalize_description,
)

#: The configured user model's table (``app_base_user`` under the custom model).
USER_TABLE = get_user_model()._meta.db_table


def _write_db(path, tables):
    """Create a SQLite file at *path* with the given ``{table: (cols, rows)}``."""
    con = sqlite3.connect(str(path))
    try:
        for name, (columns, rows) in tables.items():
            con.execute(f"DROP TABLE IF EXISTS {name}")
            con.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
            for row in rows:
                marks = ", ".join("?" * len(row))
                con.execute(f"INSERT INTO {name} VALUES ({marks})", row)
        con.commit()
    finally:
        con.close()


class DescriptionNormalizationTests(SimpleTestCase):
    def test_maps_the_known_shapes(self):
        mapping = {9: 8, 25: 22, 28: 26, 13: 12}
        self.assertEqual(
            normalize_description("Issuance transaction for (LoanOperation) (9)", mapping),
            "Issuance transaction for (LoanOperation) (8)",
        )
        self.assertEqual(
            normalize_description("Payment for Purchase #25", mapping),
            "Payment for Purchase #22",
        )
        self.assertEqual(
            normalize_description("Instant payment for the operation EXPENSE 28", mapping),
            "Instant payment for the operation EXPENSE 26",
        )
        self.assertEqual(
            normalize_description("Reverse of Operation 13", mapping),
            "Reverse of Operation 12",
        )

    def test_leaves_unmapped_numbers_alone(self):
        mapping = {8: 5}
        self.assertEqual(
            normalize_description("Amount (1500.00) paid in cash #42", mapping),
            "Amount (1500.00) paid in cash #42",
        )
        # Only trailing ids are rewritten: a mid-text number is not an id, and
        # only the all-caps keyword shape matches ("Section" is mixed case).
        self.assertEqual(
            normalize_description("Section (8) closed", mapping),
            "Section (8) closed",
        )
        self.assertEqual(
            normalize_description("Section 8", mapping), "Section 8"
        )
        self.assertEqual(
            normalize_description("operation EXPENSE 8", mapping),
            "operation EXPENSE 5",
        )

    def test_no_map_or_no_text_is_unchanged(self):
        self.assertEqual(
            normalize_description("Purchase #8", None), "Purchase #8"
        )
        self.assertEqual(normalize_description("", {8: 5}), "")
        self.assertEqual(normalize_description(None, {8: 5}), None)


class OperationIdMapTests(SimpleTestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.src = Path(self.directory) / "src.sqlite3"
        self.tgt = Path(self.directory) / "tgt.sqlite3"

    def _ops(self, path, rows):
        _write_db(
            path,
            {
                "app_operation_operation": (
                    [
                        "id",
                        "created_at",
                        "updated_at",
                        "deleted_at",
                        "operation_type",
                        "amount",
                    ],
                    rows,
                )
            },
        )

    def test_pairs_by_creation_order_across_gaps(self):
        self._ops(
            self.src,
            [
                (1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100),
                (3, "2026-01-03", "2026-01-03", None, "PURCHASE", 300),
            ],
        )
        self._ops(
            self.tgt,
            [
                (1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100),
                (2, "2026-01-03", "2026-01-03", None, "PURCHASE", 300),
            ],
        )
        self.assertEqual(build_operation_id_map(self.src, self.tgt), {1: 1, 3: 2})

    def test_identity_map_when_there_are_no_gaps(self):
        self._ops(
            self.src, [(1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100)]
        )
        self._ops(
            self.tgt, [(1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100)]
        )
        self.assertEqual(build_operation_id_map(self.src, self.tgt), {1: 1})

    def test_mismatched_counts_raise(self):
        self._ops(
            self.src, [(1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100)]
        )
        self._ops(self.tgt, [])
        with self.assertRaises(ComparisonError):
            build_operation_id_map(self.src, self.tgt)

    def test_inconsistent_pairing_raises(self):
        self._ops(
            self.src, [(1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100)]
        )
        self._ops(
            self.tgt, [(1, "2026-01-01", "2026-01-01", None, "EXPENSE", 100)]
        )
        with self.assertRaises(ComparisonError):
            build_operation_id_map(self.src, self.tgt)


class CompareDatabasesTests(SimpleTestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.src = Path(self.directory) / "src.sqlite3"
        self.tgt = Path(self.directory) / "tgt.sqlite3"

    def _gap_scenario(self):
        """Step-1 shape: source op 2 was hard-deleted, plus the accepted diffs."""
        base = {
            "django_content_type": (
                ["id", "app_label", "model"],
                [(1, "app_operation", "operation")],
            ),
            USER_TABLE: (
                ["id", "username", "password", "last_login", "date_joined"],
                [
                    (
                        1,
                        "officer",
                        "pbkdf2-src-salt",
                        "2026-01-01 10:00:00",
                        "2026-01-01 10:00:00",
                    )
                ],
            ),
            "app_audit_savelog": (
                ["id", "payload"],
                [(1, "src-only-payload"), (2, "other")],
            ),
        }
        src = {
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
                [
                    (1, "2026-01-01", "2026-01-01", None, 1, "1", "Payment for Purchase #1"),
                    (2, "2026-01-03", "2026-01-03", None, 1, "3", "Issuance transaction for (PurchaseOperation) (3)"),
                    (3, "2026-01-03", "2026-01-03", None, 33, "3", "Adjustment for item 3"),
                ],
            ),
            "app_entity_entityfile": (
                ["id", "title"],
                [(1, "ملخص مشروع موسى")],
            ),
        }
        tgt = {
            "app_operation_operation": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_type", "amount"],
                [
                    (1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100),
                    (2, "2026-01-03", "2026-01-03", None, "PURCHASE", 300),
                ],
            ),
            "app_inventory_inventorymovementline": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_id", "quantity"],
                [
                    (1, "2026-01-01", "2026-01-01", None, 1, "1.00"),
                    (2, "2026-01-03", "2026-01-03", None, 2, "2.00"),
                ],
            ),
            "app_transaction_transaction": (
                ["id", "created_at", "updated_at", "deleted_at", "content_type_id", "object_id", "description"],
                [
                    (1, "2026-01-01", "2026-01-01", None, 1, "1", "Payment for Purchase #1"),
                    (2, "2026-01-03", "2026-01-03", None, 1, "2", "Issuance transaction for (PurchaseOperation) (2)"),
                    (3, "2026-01-03", "2026-01-03", None, 33, "3", "Adjustment for item 3"),
                ],
            ),
            "app_entity_entityfile": (["id", "title"], []),
        }
        tgt_user = {
            USER_TABLE: (
                ["id", "username", "password", "last_login", "date_joined"],
                [
                    (
                        1,
                        "officer",
                        "pbkdf2-tgt-salt",
                        "2026-11-20 11:00:00",
                        "2026-11-20 11:00:00",
                    )
                ],
            ),
        }
        return src, tgt, base, tgt_user

    def _step1_rules(self):
        mapping = {1: 1, 3: 2}
        return Rules(
            empty_target_tables=STEP1_RULES.empty_target_tables,
            operation_id_map=mapping,
            operation_content_type_id=1,
        )

    def _write_both(self, src_tables, tgt_tables):
        _write_db(self.src, src_tables)
        _write_db(self.tgt, tgt_tables)

    def test_step1_gap_scenario_passes(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        self._write_both({**base, **src}, {**base, **tgt_user, **tgt})
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertTrue(report.ok, report.tables)
        names = {table.table for table in report.tables}
        self.assertIn("app_entity_entityfile", names)
        entityfile = next(
            table for table in report.tables if table.table == "app_entity_entityfile"
        )
        self.assertIn("source-only rows", entityfile.note)

    def test_identical_databases_pass(self):
        tables = {
            "app_operation_operation": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_type", "amount"],
                [(1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100)],
            ),
            "app_inventory_inventorymovementline": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_id", "quantity"],
                [(1, "2026-01-01", "2026-01-01", None, 1, "1.00")],
            ),
            "app_audit_savelog": (["id", "payload"], [(1, "noise")]),
        }
        _write_db(self.src, tables)
        shutil.copy(self.src, self.tgt)
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertTrue(report.ok)
        names = {table.table for table in report.tables}
        self.assertNotIn("app_audit_savelog", names)

    def test_timestamp_differences_are_reported(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        identical = {**base, **src}
        drifted = {**base, **src}  # everything identical, timestamps differ
        # The entityfile rule demands an empty target, so this timestamp-only
        # pair drops the skipped-trace table from both sides.
        del identical["app_entity_entityfile"]
        del drifted["app_entity_entityfile"]
        columns, rows = drifted["app_operation_operation"]
        rows = [list(row) for row in rows]
        rows[0][1] = "2026-11-20 12:00:00"  # created_at drift
        rows[0][2] = "2026-11-20 12:00:01"  # updated_at drift
        drifted["app_operation_operation"] = (columns, rows)
        self._write_both(identical, drifted)
        report = compare_databases(self.src, self.tgt, Rules())
        self.assertFalse(report.ok)
        lines = next(
            table
            for table in report.tables
            if table.table == "app_operation_operation"
        )
        self.assertTrue(any("created_at" in diff for diff in lines.diffs))

    def test_business_diff_is_reported(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        wrong = {**base, **tgt}
        columns, rows = wrong["app_inventory_inventorymovementline"]
        rows = [list(row) for row in rows]
        rows[0][-1] = "9.99"  # quantity
        wrong["app_inventory_inventorymovementline"] = (columns, rows)
        self._write_both({**base, **src}, wrong)
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertFalse(report.ok)
        lines = next(
            table
            for table in report.tables
            if table.table == "app_inventory_inventorymovementline"
        )
        self.assertTrue(any("quantity" in diff for diff in lines.diffs))

    def test_entityfile_rows_in_target_fail(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        target = {**base, **tgt_user, **tgt, "app_entity_entityfile": (["id", "title"], [(1, "x")])}
        self._write_both({**base, **src}, target)
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertFalse(report.ok)
        entityfile = next(
            table for table in report.tables if table.table == "app_entity_entityfile"
        )
        self.assertIn("expected none", entityfile.note)

    def test_user_credentials_ignored_but_username_not(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        self._write_both({**base, **src}, {**base, **tgt_user, **tgt})
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertTrue(report.ok)

        renamed = dict(tgt_user)
        renamed[USER_TABLE] = (
            renamed[USER_TABLE][0],
            [(1, "someone-else", "x", "y", "z")],
        )
        self._write_both({**base, **src}, {**base, **renamed, **tgt})
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertFalse(report.ok)
        auth = next(table for table in report.tables if table.table == USER_TABLE)
        self.assertTrue(any("username" in diff for diff in auth.diffs))

    def test_user_table_swap_is_accepted_with_the_swap_flag(self):
        """Step 1 of the User-model migration: legacy auth_user vs custom table."""
        src, tgt, base, tgt_user = self._gap_scenario()
        # Source carries the legacy table; target carries the custom one.
        legacy_src = {**base, **src}
        legacy_src.pop(USER_TABLE, None)
        legacy_src["auth_user"] = (
            ["id", "username", "password", "last_login", "date_joined"],
            [(1, "officer", "pbkdf2-src", "2026-01-01 10:00:00", "2026-01-01 10:00:00")],
        )
        new_tgt = {**base, **tgt_user, **tgt}
        new_tgt[USER_TABLE] = (
            ["id", "username", "password", "last_login", "date_joined",
             "created_at", "updated_at", "deleted_at"],
            [(1, "officer", "!unusable", None, "2026-11-25 20:00:00",
              "2026-11-25 20:00:00", "2026-11-25 20:00:00", None)],
        )
        self._write_both(legacy_src, new_tgt)
        rules = dataclasses.replace(self._step1_rules(), accept_user_table_swap=True)
        report = compare_databases(self.src, self.tgt, rules)
        self.assertTrue(report.ok, report.tables)
        legacy = next(
            table for table in report.tables if table.table == "auth_user"
        )
        self.assertIn("schema migration", legacy.note)
        custom = next(
            table for table in report.tables if table.table == USER_TABLE
        )
        self.assertIn("schema migration", custom.note)

    def test_user_table_swap_without_the_flag_fails(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        legacy_src = {**base, **src}
        legacy_src.pop(USER_TABLE, None)
        legacy_src["auth_user"] = (
            ["id", "username", "password", "last_login", "date_joined"],
            [(1, "officer", "pbkdf2-src", "2026-01-01 10:00:00", "2026-01-01 10:00:00")],
        )
        new_tgt = {**base, **tgt_user, **tgt}
        new_tgt[USER_TABLE] = (
            ["id", "username", "password", "last_login", "date_joined"],
            [(1, "officer", "!unusable", None, "2026-11-25 20:00:00")],
        )
        self._write_both(legacy_src, new_tgt)
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertFalse(report.ok)

    def test_step2_rules_compare_ids(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        # Identical business data but a shifted id must fail under STEP2_RULES.
        shifted = {**base, **tgt}
        columns, rows = shifted["app_inventory_inventorymovementline"]
        rows = [list(row) for row in rows]
        rows[0][0] = 9  # id shift
        shifted["app_inventory_inventorymovementline"] = (columns, rows)
        self._write_both({**base, **src}, shifted)
        mapping = build_operation_id_map(self.src, self.tgt)
        report = compare_databases(
            self.src,
            self.tgt,
            Rules(
                ignore_columns=STEP2_RULES.ignore_columns,
                operation_id_map=mapping,
                operation_content_type_id=1,
            ),
        )
        self.assertFalse(report.ok)
        lines = next(
            table
            for table in report.tables
            if table.table == "app_inventory_inventorymovementline"
        )
        self.assertTrue(any("id" in diff for diff in lines.diffs))

    def test_object_id_not_mapped_for_other_content_types(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        # A non-operation row whose object_id collides with an operation id.
        extra_src = {**base, **src}
        extra_src["app_transaction_transaction"][1].append(
            (4, "2026-01-01", "2026-01-01", None, 33, "3", "Entity #3 note")
        )
        extra_tgt = {**base, **tgt_user, **tgt}
        extra_tgt["app_transaction_transaction"][1].append(
            (4, "2026-01-01", "2026-01-01", None, 33, "3", "Entity #3 note")
        )
        self._write_both(extra_src, extra_tgt)
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertTrue(report.ok, report.tables)

    def test_missing_table_in_target_fails(self):
        src, tgt, base, _ = self._gap_scenario()
        del tgt["app_entity_entityfile"]
        self._write_both({**base, **src}, {**base, **tgt})
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertFalse(report.ok)
        missing = next(
            table for table in report.tables if table.table == "app_entity_entityfile"
        )
        self.assertIn("missing", missing.note)

    def test_table_only_in_target_fails(self):
        src, tgt, base, tgt_user = self._gap_scenario()
        extra = {**base, **tgt_user, **tgt}
        extra["app_extra_thing"] = (["id"], [(1,)])
        self._write_both({**base, **src}, extra)
        report = compare_databases(self.src, self.tgt, self._step1_rules())
        self.assertFalse(report.ok)
        self.assertTrue(any(t.table == "app_extra_thing" for t in report.tables))

    def test_object_id_without_content_type_raises(self):
        src, tgt, base, _ = self._gap_scenario()
        self._write_both({**base, **src}, {**base, **tgt})
        rules = Rules(
            empty_target_tables=STEP1_RULES.empty_target_tables,
            operation_id_map={1: 1, 3: 2},
        )
        with self.assertRaises(ComparisonError):
            compare_databases(self.src, self.tgt, rules)

    def test_map_applies_to_source_side_only(self):
        """A target id that is also a source id must not be double-mapped."""
        # Source ops 1, 3, 4 (gap at 2) -> target ops 1, 2, 3. A movement line
        # on target op 3 must stay 3, not be mapped through 4 -> 3's map.
        src_tables = {
            "app_operation_operation": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_type", "amount"],
                [
                    (1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100),
                    (3, "2026-01-01", "2026-01-01", None, "PURCHASE", 200),
                    (4, "2026-01-01", "2026-01-01", None, "PURCHASE", 300),
                ],
            ),
            "app_inventory_inventorymovementline": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_id", "quantity"],
                [
                    (1, "2026-01-01", "2026-01-01", None, 3, "1.00"),
                    (2, "2026-01-01", "2026-01-01", None, 4, "2.00"),
                ],
            ),
        }
        tgt_tables = {
            "app_operation_operation": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_type", "amount"],
                [
                    (1, "2026-01-01", "2026-01-01", None, "PURCHASE", 100),
                    (2, "2026-01-01", "2026-01-01", None, "PURCHASE", 200),
                    (3, "2026-01-01", "2026-01-01", None, "PURCHASE", 300),
                ],
            ),
            "app_inventory_inventorymovementline": (
                ["id", "created_at", "updated_at", "deleted_at", "operation_id", "quantity"],
                [
                    (1, "2026-01-01", "2026-01-01", None, 2, "1.00"),
                    (2, "2026-01-01", "2026-01-01", None, 3, "2.00"),
                ],
            ),
        }
        self._write_both(src_tables, tgt_tables)
        rules = Rules(operation_id_map={1: 1, 3: 2, 4: 3})
        report = compare_databases(self.src, self.tgt, rules)
        self.assertTrue(report.ok, report.tables)
