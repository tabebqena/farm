"""``manage.py entity_notebook_mark_exported`` — save an uploaded export range.

Called by the host sync script after a NotebookLM source reaches ``ACTIVE``.
Persists the change-time range on the entity's ``EntityNotebookExport`` row so
the next export is a delta from the new watermark.
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.app_base.management.commands.export_markdown import (
    parse_export_timestamp,
)
from apps.app_entity.models import Entity


class Command(BaseCommand):
    help = "Record the successfully uploaded NotebookLM export range for an entity."

    def add_arguments(self, parser):
        parser.add_argument("--entity-id", type=int, required=True)
        parser.add_argument(
            "--exported-from",
            default=None,
            help="Start of the uploaded range (ISO timestamp; omit for a base export).",
        )
        parser.add_argument(
            "--exported-through",
            required=True,
            help="End of the uploaded range / new delta watermark (ISO timestamp).",
        )
        parser.add_argument("--source-name", default="", help="Uploaded source resource.")

    def handle(self, *args, **options):
        entity = Entity.objects.filter(pk=options["entity_id"]).first()
        if entity is None:
            raise CommandError(f"entity #{options['entity_id']} does not exist")
        try:
            exported_from = parse_export_timestamp(
                options.get("exported_from"), "--exported-from"
            )
            exported_through = parse_export_timestamp(
                options["exported_through"], "--exported-through"
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        if exported_through is None:
            raise CommandError("--exported-through is required")
        if exported_from is not None and exported_through < exported_from:
            raise CommandError(
                "--exported-through must not be before --exported-from"
            )
        state = entity.get_notebook_export_state()
        if (
            state is not None
            and state.exported_through is not None
            and exported_through < state.exported_through
        ):
            raise CommandError(
                "refusing to move exported_through backwards "
                f"({exported_through.isoformat()} < "
                f"{state.exported_through.isoformat()})"
            )
        state = entity.record_notebook_export_range(
            exported_from=exported_from,
            exported_through=exported_through,
            source_name=options.get("source_name") or "",
        )
        self.stdout.write(
            "recorded NotebookLM export range "
            f"entity=#{entity.pk} "
            f"from={state.exported_from.isoformat() if state.exported_from else '-'} "
            f"through={state.exported_through.isoformat()} "
            f"at={timezone.now().isoformat()}"
        )
