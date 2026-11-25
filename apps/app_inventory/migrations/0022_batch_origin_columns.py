"""Add ``batch_number``/``origin`` to the invoice tables and backfill them.

- ``InvoiceItem`` and ``ProductCapitalValuation`` gain ``batch_number``
  (write-event number within the operation) and ``origin``.
- ``InventoryMovementLine`` already numbers its events via ``group_key``; it
  only gains ``origin``.

Backfill (raw SQL, deliberately not the ORM so no SaveLog noise is journaled
for a mechanical renumbering): ``origin`` is ``AUTO`` when the row's
create-SaveLog shares its trace with the operation's create-SaveLog, and the
batch numbers are one per trace (event), per operation, in ``created_at``
order — rows without a journal trace each count as their own event.
"""

from django.db import migrations, models


def _backfill_origin(cursor, table, row_app, row_model, parent_col):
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
                AND p.app_label = 'app_operation'
                AND p.model = 'operation'
                AND CAST(p.object_id AS INTEGER) = t.{parent_col}
          )
        """,
        [row_app, row_model],
    )
    # A row whose create-SaveLog was written out-of-band (orphaned, no trace)
    # but which the operation's creation action then updated came into being
    # with the operation — the replay creates it in the creation action, so
    # it must count as AUTO here too.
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
                AND p.app_label = 'app_operation'
                AND p.model = 'operation'
                AND CAST(p.object_id AS INTEGER) = t.{parent_col}
          )
        """,
        [row_app, row_model, row_app, row_model],
    )
    # Rows the join could not prove automatic were written by a later action.
    # Set the value explicitly before the column becomes NOT NULL (the sqlite
    # table rebuild would otherwise fill the leftover NULLs with '').
    cursor.execute(
        f"UPDATE {table} SET origin = 'MANUAL' WHERE origin IS NULL"
    )


def _backfill_batches(cursor, table, row_app, row_model, parent_col):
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
        for table, row_app, row_model in (
            ("app_inventory_invoiceitem", "app_inventory", "invoiceitem"),
            (
                "app_inventory_productcapitalvaluation",
                "app_inventory",
                "productcapitalvaluation",
            ),
        ):
            _backfill_origin(cursor, table, row_app, row_model, "operation_id")
            _backfill_batches(cursor, table, row_app, row_model, "operation_id")
        # Movement lines: origin only (group_key already numbers the batches).
        _backfill_origin(
            cursor,
            "app_inventory_inventorymovementline",
            "app_inventory",
            "inventorymovementline",
            "operation_id",
        )


BATCH_FIELD = models.PositiveIntegerField(
    blank=True,
    editable=False,
    help_text=(
        "Sequential batch number within the operation (1, 2, 3, ...). "
        "Rows created in one action share the number; one created on its own "
        "is a batch of one."
    ),
    null=True,
    verbose_name="batch number",
)
BATCH_FIELD_FINAL = models.PositiveIntegerField(
    blank=True,
    editable=False,
    help_text=(
        "Sequential batch number within the operation (1, 2, 3, ...). "
        "Rows created in one action share the number; one created on its own "
        "is a batch of one."
    ),
    verbose_name="batch number",
)
INVOICEITEM_BATCH_FINAL = models.PositiveIntegerField(
    blank=True,
    editable=False,
    help_text=(
        "Sequential batch number within the operation (1, 2, 3, ...). "
        "Items created in one action share the number; one created on its "
        "own is a batch of one."
    ),
    verbose_name="batch number",
)
VALUATION_BATCH_FINAL = models.PositiveIntegerField(
    blank=True,
    editable=False,
    help_text=(
        "Sequential batch number within the operation (1, 2, 3, ...). "
        "Valuations created in one action share the number; one created on "
        "its own is a batch of one."
    ),
    verbose_name="batch number",
)
ORIGIN_FIELD = models.CharField(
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
)
ORIGIN_FIELD_FINAL = models.CharField(
    blank=True,
    choices=[
        ("AUTO", "automatic — same action as the parent"),
        ("MANUAL", "manual — a later action"),
    ],
    editable=False,
    help_text="AUTO when written with the operation, MANUAL for later actions.",
    max_length=8,
    verbose_name="origin",
)


class Migration(migrations.Migration):

    dependencies = [
        # The backfill joins the audit journal, so it must run after the
        # SaveLog table exists (no-op on a fresh database: tables are empty).
        ("app_audit", "0002_actiontrace_view_kwargs"),
        ("app_inventory", "0021_inventorymovementline_group_key_not_null"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoiceitem",
            name="batch_number",
            field=BATCH_FIELD,
        ),
        migrations.AddField(
            model_name="invoiceitem",
            name="origin",
            field=ORIGIN_FIELD,
        ),
        migrations.AddField(
            model_name="inventorymovementline",
            name="origin",
            field=ORIGIN_FIELD,
        ),
        migrations.AddField(
            model_name="productcapitalvaluation",
            name="batch_number",
            field=BATCH_FIELD,
        ),
        migrations.AddField(
            model_name="productcapitalvaluation",
            name="origin",
            field=ORIGIN_FIELD,
        ),
        # Reverse is a no-op: a NOT NULL column cannot re-admit unnumbered rows.
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="invoiceitem",
            name="batch_number",
            field=INVOICEITEM_BATCH_FINAL,
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="origin",
            field=ORIGIN_FIELD_FINAL,
        ),
        migrations.AlterField(
            model_name="inventorymovementline",
            name="origin",
            field=ORIGIN_FIELD_FINAL,
        ),
        migrations.AlterField(
            model_name="productcapitalvaluation",
            name="batch_number",
            field=VALUATION_BATCH_FINAL,
        ),
        migrations.AlterField(
            model_name="productcapitalvaluation",
            name="origin",
            field=ORIGIN_FIELD_FINAL,
        ),
    ]
