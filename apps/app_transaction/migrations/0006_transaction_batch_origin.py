"""Add ``batch_number`` and ``origin`` to Transaction and backfill them.

``batch_number`` numbers the write events of each document (operation or
adjustment): transactions created in one action share the number (1, 2, 3,
...). ``origin`` is ``AUTO`` when the transaction's create-SaveLog shares its
trace with the document's create-SaveLog (the action that created the
document), ``MANUAL`` for later actions (payments, repayments, reversals).

Backfill (raw SQL, deliberately not the ORM so no SaveLog noise is journaled
for a mechanical renumbering):
- origin — journal join: the row's create SaveLog against the document's
  create SaveLog on the same trace, resolved through the content type;
- batch — per document, one number per trace (write event) in ``created_at``
  order; rows without a journal trace each count as their own event.
"""

from django.db import migrations, models


def backfill(apps, schema_editor):
    table = "app_transaction_transaction"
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
                  JOIN django_content_type ct ON ct.id = t.content_type_id
                  WHERE s.app_label = 'app_transaction'
                    AND s.model = 'transaction'
                    AND s.kind = 'create'
                    AND CAST(s.object_id AS INTEGER) = t.id
                    AND CAST(p.object_id AS INTEGER) = t.object_id
                    AND (
                      (ct.app_label = 'app_operation'
                       AND p.app_label = 'app_operation'
                       AND p.model = 'operation')
                      OR
                      (ct.app_label = 'app_adjustment'
                       AND p.app_label = 'app_adjustment'
                       AND p.model = 'adjustment')
                    )
              )
            """
        )
        # A row whose create-SaveLog was written out-of-band (orphaned, no
        # trace) but which the parent's creation action then updated came
        # into being with the parent — the replay creates it in the creation
        # action, so it must count as AUTO here too.
        cursor.execute(
            f"""
            UPDATE {table} AS t
            SET origin = 'AUTO'
            WHERE origin IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM app_audit_savelog c
                  WHERE c.app_label = 'app_transaction'
                    AND c.model = 'transaction'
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
                  JOIN django_content_type ct ON ct.id = t.content_type_id
                  WHERE u.app_label = 'app_transaction'
                    AND u.model = 'transaction'
                    AND u.kind = 'update'
                    AND CAST(u.object_id AS INTEGER) = t.id
                    AND CAST(p.object_id AS INTEGER) = t.object_id
                    AND (
                      (ct.app_label = 'app_operation'
                       AND p.app_label = 'app_operation'
                       AND p.model = 'operation')
                      OR
                      (ct.app_label = 'app_adjustment'
                       AND p.app_label = 'app_adjustment'
                       AND p.model = 'adjustment')
                    )
              )
            """
        )
        # Rows the join could not prove automatic were written by a later
        # action. Set the value explicitly before the column becomes NOT
        # NULL (the sqlite table rebuild would otherwise fill the leftover
        # NULLs with the CharField default '').
        cursor.execute(
            f"UPDATE {table} SET origin = 'MANUAL' WHERE origin IS NULL"
        )
        cursor.execute(
            f"""
            SELECT t.id, t.content_type_id, t.object_id,
                   (SELECT s.trace_id FROM app_audit_savelog s
                     WHERE s.app_label = 'app_transaction'
                       AND s.model = 'transaction'
                       AND s.kind = 'create'
                       AND CAST(s.object_id AS INTEGER) = t.id
                     ORDER BY s.id LIMIT 1) AS trace_id
            FROM {table} t
            ORDER BY t.content_type_id, t.object_id, t.created_at, t.id
            """
        )
        rows = cursor.fetchall()

        current_parent = None
        current_event = None
        batch = 0
        for row_id, content_type_id, object_id, trace_id in rows:
            parent = (content_type_id, object_id)
            event = trace_id if trace_id is not None else ("row", row_id)
            if parent != current_parent:
                current_parent = parent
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
        ("app_transaction", "0005_remove_transaction_deletable"),
    ]

    operations = [
        migrations.AddField(
            model_name="transaction",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the document (1, 2, 3, ...). "
                    "Transactions created in one action share the number; one "
                    "created on its own is a batch of one."
                ),
                null=True,
                verbose_name="batch number",
            ),
        ),
        migrations.AddField(
            model_name="transaction",
            name="origin",
            field=models.CharField(
                blank=True,
                choices=[("AUTO", "automatic — same action as the parent"), ("MANUAL", "manual — a later action")],
                editable=False,
                help_text="AUTO when written with the document, MANUAL for later actions.",
                max_length=8,
                null=True,
                verbose_name="origin",
            ),
        ),
        # Reverse is a no-op: a NOT NULL column cannot re-admit unnumbered rows.
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="transaction",
            name="batch_number",
            field=models.PositiveIntegerField(
                blank=True,
                editable=False,
                help_text=(
                    "Sequential batch number within the document (1, 2, 3, ...). "
                    "Transactions created in one action share the number; one "
                    "created on its own is a batch of one."
                ),
                verbose_name="batch number",
            ),
        ),
        migrations.AlterField(
            model_name="transaction",
            name="origin",
            field=models.CharField(
                blank=True,
                choices=[("AUTO", "automatic — same action as the parent"), ("MANUAL", "manual — a later action")],
                editable=False,
                help_text="AUTO when written with the document, MANUAL for later actions.",
                max_length=8,
                verbose_name="origin",
            ),
        ),
    ]
