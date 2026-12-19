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
        self.stdout.write(
            json.dumps(
                {
                    "entity_id": entity.pk,
                    "name": entity.name,
                    "entity_type": entity.entity_type,
                    "notebook_uid": entity.notebook_uid,
                },
                ensure_ascii=False,
            )
        )
