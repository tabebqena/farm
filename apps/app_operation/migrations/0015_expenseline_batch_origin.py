"""Add ``batch_number`` and ``origin`` to ExpenseLine and backfill them.

``batch_number`` numbers the write events of the operation: lines created in
one action share the number (1, 2, 3, ...). ``origin`` is ``AUTO`` when the
line's create-SaveLog shares its trace with the operation's create-SaveLog,
``MANUAL`` otherwise.

Backfill (raw SQL, deliberately not the ORM so no SaveLog noise is journaled
for a mechanical renumbering): origin via the journal join, batches one per
trace (event), per operation, in ``created_at`` order — rows without a
journal trace each count as their own event.
"""

from django.db import migrations, models


def backfill(apps, schema_editor):
    table = "app_operation_expenseline"
    with schema_editor.connection.cursor() as cursor:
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
                  WHERE s.app_label = 'app_operation'
                    AND s.model = 'expenseline'
                    AND s.kind = 'create'
                    AND CAST(s.object_id AS INTEGER) = t.id
                    AND p.app_label = 'app_operation'
                    AND p.model = 'operation'
                    AND CAST(p.object_id AS INTEGER) = t.operation_id
              )
            """
        )
        # A row whose create-SaveLog was written out-of-band (orphaned, no
        # trace) but which the operation's creation action then updated came
        # into being with the operation — the replay creates it in the
        # creation action, so it must count as AUTO here too.
        cursor.execute(
            f"""
            UPDATE {table} AS t
            SET origin = 'AUTO'
            WHERE origin IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM app_audit_savelog c
                  WHERE c.app_label = 'app_operation'
                    AND c.model = 'expenseline'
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
                  WHERE u.app_label = 'app_operation'
                    AND u.model = 'expenseline'
                    AND u.kind = 'update'
                    AND CAST(u.object_id AS INTEGER) = t.id
                    AND p.app_label = 'app_operation'
                    AND p.model = 'operation'
                    AND CAST(p.object_id AS INTEGER) = t.operation_id
              )
            """
        )
        # Rows the join could not prove automatic were written by a later
        # action. Set the value explicitly before the column becomes NOT
        # NULL (the sqlite table rebuild would otherwise fill the leftover
        # NULLs with '').
        cursor.execute(
            f"UPDATE {table} SET origin = 'MANUAL' WHERE origin IS NULL"
        )
        cursor.execute(
            f"""
            SELECT t.id, t.operation_id,
                   (SELECT s.trace_id FROM app_audit_savelog s
                     WHERE s.app_label = 'app_operation'
                       AND s.model = 'expenseline'
                       AND s.kind = 'create'
                       AND CAST(s.object_id AS INTEGER) = t.id
                     ORDER BY s.id LIMIT 1) AS trace_id
            FROM {table} t
            ORDER BY t.operation_id, t.created_at, t.id
            """
        )
        rows = cursor.fetchall()
        current_parent = None
        current_event = None
        batch = 0
        for row_id, operation_id, trace_id in rows:
            event = trace_id if trace_id is not None else ("row", row_id)
            if operation_id != current_parent:
                current_parent = operation_id
                current_event = None
                batch = 0
            if event != current_event:
                current_event = event
                batch += 1
            cursor.execute(
                f"UPDATE {table} SET batch_number = %s WHERE id = %s",
                [batch, row_id],
            )


class Migration(migrations.Migration):

    dependencies = [
        # The backfill joins the audit journal, so it must run after the
        # SaveLog table exists (no-op on a fresh database: tables are empty).
        ("app_audit", "0002_actiontrace_view_kwargs"),
        ("app_operation", "0014_expenseline"),
    ]

    operations = [
        migrations.AddField(
            model_name="expenseline",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the operation (1, 2, 3, ...). "
                    "Lines created in one action share the number; one created "
                    "on its own is a batch of one."
                ),
                null=True,
                verbose_name="batch number",
            ),
        ),
        migrations.AddField(
            model_name="expenseline",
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
        # Reverse is a no-op: a NOT NULL column cannot re-admit unnumbered rows.
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="expenseline",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the operation (1, 2, 3, ...). "
                    "Lines created in one action share the number; one created "
                    "on its own is a batch of one."
                ),
                verbose_name="batch number",
            ),
        ),
        migrations.AlterField(
            model_name="expenseline",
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
    ]
