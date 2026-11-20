"""Make ``InventoryMovementLine.group_key`` mandatory (every line has a batch).

Follow-up to 0020: any row that still has no batch number (lines created
before the batch scheme, on any database) gets its own number — continuing
after the operation's existing batches — before the column becomes NOT NULL.
On the production database this is a no-op: 0020 numbered every row.
"""

from django.db import migrations, models


def fill_null_batch_numbers(apps, schema_editor):
    """Number each unnumbered line as a batch of one, per operation."""
    table = "app_inventory_inventorymovementline"
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"SELECT operation_id, MAX(group_key) FROM {table} "
            "WHERE group_key IS NOT NULL GROUP BY operation_id"
        )
        highest = dict(cursor.fetchall())
        cursor.execute(
            f"SELECT id, operation_id FROM {table} "
            "WHERE group_key IS NULL ORDER BY created_at, id"
        )
        rows = cursor.fetchall()

    next_index = dict(highest)
    for line_id, operation_id in rows:
        next_index[operation_id] = next_index.get(operation_id, 0) + 1
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {table} SET group_key = %s WHERE id = %s",
                [next_index[operation_id], line_id],
            )


class Migration(migrations.Migration):

    dependencies = [
        ("app_inventory", "0020_inventorymovementline_batch_numbers"),
    ]

    operations = [
        # Reverse is a no-op: a NOT NULL column cannot re-admit unnumbered rows.
        migrations.RunPython(fill_null_batch_numbers, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="inventorymovementline",
            name="group_key",
            field=models.PositiveIntegerField(
                help_text=(
                    "Sequential batch number within the operation (1, 2, 3, ...). "
                    "Lines created together in one submission share the number; "
                    "a line created on its own is a batch of one."
                ),
                verbose_name="batch number",
            ),
        ),
    ]
