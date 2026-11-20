"""Replace random ``group_key`` hex strings with per-operation batch numbers.

``InventoryMovementLine.group_key`` becomes a ``PositiveIntegerField``: lines
created together in one submission share a sequential batch number within
their operation (1, 2, 3, ...), which is deterministic across replays.

Existing rows are backfilled with raw SQL (deliberately not the ORM, so no
``SaveLog`` noise is journaled for a mechanical renumbering): for each
operation, batches keep their creation order and are renumbered 1..N.
Lines without a batch stay NULL.
"""

from django.db import migrations, models


def backfill_batch_numbers(apps, schema_editor):
    """Renumber each operation's batches 1..N in creation order."""
    table = "app_inventory_inventorymovementline"
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id, operation_id, group_key FROM {table} ORDER BY created_at, id"
        )
        rows = cursor.fetchall()

    next_index: dict[int, int] = {}
    seen: dict[tuple[int, str], int] = {}
    for line_id, operation_id, old_key in rows:
        if not old_key:
            continue  # lines without a batch stay NULL
        batch = seen.get((operation_id, old_key))
        if batch is None:
            batch = next_index.get(operation_id, 0) + 1
            next_index[operation_id] = batch
            seen[(operation_id, old_key)] = batch
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {table} SET group_key = %s WHERE id = %s",
                [batch, line_id],
            )


class Migration(migrations.Migration):

    dependencies = [
        ("app_inventory", "0019_remove_inventorymovementline_deletable_and_more"),
    ]

    operations = [
        # Reverse is a no-op: the original random keys are not recoverable.
        migrations.RunPython(backfill_batch_numbers, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="inventorymovementline",
            name="group_key",
            field=models.PositiveIntegerField(
                blank=True,
                null=True,
                help_text=(
                    "Sequential batch number within the operation (1, 2, 3, ...). "
                    "Lines created together in one submission share the number; "
                    "lines without a batch stay empty."
                ),
                verbose_name="batch number",
            ),
        ),
    ]
