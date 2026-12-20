"""``manage.py entity_notebook_target`` — resolve one entity's notebook target.

Used by the host sync script inside the ``web`` container: given an entity id,
prints one JSON object with the entity's type, name and registered
``notebook_uid`` so the script can target ``notebooks/<uid>`` without a
notebook environment variable.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.app_entity.models import Entity


class Command(BaseCommand):
    help = "Print the notebook target (JSON) for one Entity id."

    def add_arguments(self, parser):
        parser.add_argument("--entity-id", type=int, required=True)

    def handle(self, *args, **options):
        entity_id = options["entity_id"]
        entity = Entity.objects.filter(pk=entity_id).first()
        if entity is None:
            raise CommandError(f"entity #{entity_id} does not exist")
        state = entity.get_notebook_export_state()
        self.stdout.write(
            json.dumps(
                {
                    "entity_id": entity.pk,
                    "name": entity.name,
                    "entity_type": entity.entity_type,
                    "notebook_uid": entity.notebook_uid,
                    "exported_from": (
                        state.exported_from.isoformat()
                        if state is not None and state.exported_from
                        else None
                    ),
                    "exported_through": (
                        state.exported_through.isoformat()
                        if state is not None and state.exported_through
                        else None
                    ),
                    "last_source_name": (
                        state.last_source_name if state is not None else ""
                    ),
                },
                ensure_ascii=False,
            )
        )
