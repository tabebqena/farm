"""Add ``batch_number`` and ``origin`` to the invoice-item adjustments.

- ``InvoiceItemAdjustment`` numbers its write events within the operation;
  its ``origin`` is ``AUTO`` when written with the operation — which never
  happens today (item adjustments are always a later action), but the join
  is the same for every table.
- ``InvoiceItemAdjustmentLine`` numbers its events within the item
  adjustment; ``origin`` is ``AUTO`` when the line's create-SaveLog shares
  its trace with the item adjustment's create-SaveLog (``finalize`` writes
  both in one action).

Backfill (raw SQL, deliberately not the ORM so no SaveLog noise is journaled
for a mechanical renumbering): origin via the journal join, batches one per
trace (event), per parent, in ``created_at`` order — rows without a journal
trace each count as their own event.
"""

from django.db import migrations, models


def _backfill(cursor, table, row_app, row_model, parent_col, parent_app, parent_model):
    cursor.execute(
        f"""
        UPDATE {table} AS t
        SET origin = 'AUTO'
        WHERE origin IS NULL
          AND EXISTS (
              SELECT 1
              FROM app_audit_savelog s
              JOIN app_audit_savelog p
                ON p.trace_id = s.trace_id
               AND p.kind = 'create'
              WHERE s.app_label = %s AND s.model = %s
                AND s.kind = 'create'
                AND CAST(s.object_id AS INTEGER) = t.id
                AND p.app_label = %s AND p.model = %s
                AND CAST(p.object_id AS INTEGER) = t.{parent_col}
          )
        """,
        [row_app, row_model, parent_app, parent_model],
    )
    # A row whose create-SaveLog was written out-of-band (orphaned, no trace)
    # but which the parent's creation action then updated came into being
    # with the parent — the replay creates it in the creation action, so it
    # must count as AUTO here too.
    cursor.execute(
        f"""
        UPDATE {table} AS t
        SET origin = 'AUTO'
        WHERE origin IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM app_audit_savelog c
              WHERE c.app_label = %s AND c.model = %s
                AND c.kind = 'create'
                AND CAST(c.object_id AS INTEGER) = t.id
                AND c.trace_id IS NOT NULL
          )
          AND EXISTS (
              SELECT 1
              FROM app_audit_savelog u
              JOIN app_audit_savelog p
                ON p.trace_id = u.trace_id
               AND p.kind = 'create'
              WHERE u.app_label = %s AND u.model = %s
                AND u.kind = 'update'
                AND CAST(u.object_id AS INTEGER) = t.id
                AND p.app_label = %s AND p.model = %s
                AND CAST(p.object_id AS INTEGER) = t.{parent_col}
          )
        """,
        [row_app, row_model, row_app, row_model, parent_app, parent_model],
    )
    # Rows the join could not prove automatic were written by a later action.
    # Set the value explicitly before the column becomes NOT NULL (the sqlite
    # table rebuild would otherwise fill the leftover NULLs with '').
    cursor.execute(
        f"UPDATE {table} SET origin = 'MANUAL' WHERE origin IS NULL"
    )
    cursor.execute(
        f"""
        SELECT t.id, t.{parent_col},
               (SELECT s.trace_id FROM app_audit_savelog s
                 WHERE s.app_label = %s AND s.model = %s
                   AND s.kind = 'create'
                   AND CAST(s.object_id AS INTEGER) = t.id
                 ORDER BY s.id LIMIT 1) AS trace_id
        FROM {table} t
        ORDER BY t.{parent_col}, t.created_at, t.id
        """,
        [row_app, row_model],
    )
    rows = cursor.fetchall()
    current_parent = None
    current_event = None
    batch = 0
    for row_id, parent_id, trace_id in rows:
        event = trace_id if trace_id is not None else ("row", row_id)
        if parent_id != current_parent:
            current_parent = parent_id
            current_event = None
            batch = 0
        if event != current_event:
            current_event = event
            batch += 1
        cursor.execute(
            f"UPDATE {table} SET batch_number = %s WHERE id = %s",
            [batch, row_id],
        )


def backfill(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        _backfill(
            cursor,
            "app_adjustment_invoiceitemadjustment",
            "app_adjustment",
            "invoiceitemadjustment",
            "operation_id",
            "app_operation",
            "operation",
        )
        _backfill(
            cursor,
            "app_adjustment_invoiceitemadjustmentline",
            "app_adjustment",
            "invoiceitemadjustmentline",
            "adjustment_id",
            "app_adjustment",
            "invoiceitemadjustment",
        )


class Migration(migrations.Migration):

    dependencies = [
        # The backfill joins the audit journal, so it must run after the
        # SaveLog table exists (no-op on a fresh database: tables are empty).
        ("app_audit", "0002_actiontrace_view_kwargs"),
        ("app_adjustment", "0006_remove_adjustment_deletable_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoiceitemadjustment",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the operation (1, 2, 3, ...). "
                    "Adjustments created in one action share the number; one "
                    "created on its own is a batch of one."
                ),
                null=True,
                verbose_name="batch number",
            ),
        ),
        migrations.AddField(
            model_name="invoiceitemadjustment",
            name="origin",
            field=models.CharField(
                blank=True,
                choices=[
                    ("AUTO", "automatic — same action as the parent"),
                    ("MANUAL", "manual — a later action"),
                ],
                editable=False,
                help_text="AUTO when written with the operation, MANUAL for later actions.",
                max_length=8,
                null=True,
                verbose_name="origin",
            ),
        ),
        migrations.AddField(
            model_name="invoiceitemadjustmentline",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the item adjustment (1, 2, "
                    "3, ...). Lines created in one action share the number; one "
                    "created on its own is a batch of one."
                ),
                null=True,
                verbose_name="batch number",
            ),
        ),
        migrations.AddField(
            model_name="invoiceitemadjustmentline",
            name="origin",
            field=models.CharField(
                blank=True,
                choices=[
                    ("AUTO", "automatic — same action as the parent"),
                    ("MANUAL", "manual — a later action"),
                ],
                editable=False,
                help_text=(
                    "AUTO when written with the item adjustment, MANUAL for "
                    "later actions."
                ),
                max_length=8,
                null=True,
                verbose_name="origin",
            ),
        ),
        # Reverse is a no-op: a NOT NULL column cannot re-admit unnumbered rows.
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="invoiceitemadjustment",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the operation (1, 2, 3, ...). "
                    "Adjustments created in one action share the number; one "
                    "created on its own is a batch of one."
                ),
                verbose_name="batch number",
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitemadjustment",
            name="origin",
            field=models.CharField(
                blank=True,
                choices=[
                    ("AUTO", "automatic — same action as the parent"),
                    ("MANUAL", "manual — a later action"),
                ],
                editable=False,
                help_text="AUTO when written with the operation, MANUAL for later actions.",
                max_length=8,
                verbose_name="origin",
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitemadjustmentline",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the item adjustment (1, 2, "
                    "3, ...). Lines created in one action share the number; one "
                    "created on its own is a batch of one."
                ),
                verbose_name="batch number",
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitemadjustmentline",
            name="origin",
            field=models.CharField(
                blank=True,
                choices=[
                    ("AUTO", "automatic — same action as the parent"),
                    ("MANUAL", "manual — a later action"),
                ],
                editable=False,
                help_text=(
                    "AUTO when written with the item adjustment, MANUAL for "
                    "later actions."
                ),
                max_length=8,
                verbose_name="origin",
            ),
        ),
    ]
