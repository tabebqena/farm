"""Snapshot current database rows into DB_Event as baseline create events."""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db_transaction
from django.utils import timezone

from apps.app_audit.audit_tools import (
    applied_migrations,
    current_git_commit,
    current_version,
    sequence_high_water,
    state_hash,
    tracked_model_order,
)
from apps.app_audit.models import AuditRevision, DB_Event, DBEventAction
from apps.app_audit.serialization import serialize_instance


class Command(BaseCommand):
    help = (
        "Fill DB_Event with create events representing every current row "
        "(baseline snapshot). Refuses non-empty DB_Event unless --force."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count only.")
        parser.add_argument(
            "--force",
            action="store_true",
            help="Replace existing DB_Event rows before snapshotting.",
        )
        parser.add_argument("--label", default="baseline snapshot")

    def handle(self, *args, **options):
        if options["dry_run"] and DB_Event.objects.exists():
            self.stdout.write(
                self.style.WARNING("DB_Event already has rows; --force would replace them.")
            )
        if not options["dry_run"] and DB_Event.objects.exists():
            if not options["force"]:
                raise CommandError(
                    "DB_Event is not empty; pass --force to replace it with a new baseline."
                )

        models = tracked_model_order()
        total = 0
        for model in models:
            total += model._base_manager.count()

        if options["dry_run"]:
            self.stdout.write(
                self.style.SUCCESS(
                    f"dry-run: models={len(models)} rows={total}"
                )
            )
            return

        with db_transaction.atomic():
            if options["force"]:
                DB_Event.objects.all().delete()
                AuditRevision.objects.all().delete()
            revision = AuditRevision.objects.create(
                git_commit=current_git_commit(),
                version=current_version(),
                applied_migrations=applied_migrations(),
                sequence_high_water=sequence_high_water(models),
                is_baseline=True,
                label=options["label"],
            )
            created = 0
            for model in models:
                meta = model._meta
                for obj in model._base_manager.order_by("pk").iterator():
                    state = serialize_instance(obj, truncate=False)
                    DB_Event.objects.create(
                        revision=revision,
                        action=DBEventAction.CREATE,
                        app_label=meta.app_label,
                        model=meta.model_name,
                        object_id=str(obj.pk),
                        object_repr=str(obj)[:255],
                        new_state=state,
                        state_hash=state_hash(state),
                        origin="baseline",
                        is_baseline=True,
                        occurred_at=timezone.now(),
                    )
                    created += 1
        self.stdout.write(
            self.style.SUCCESS(
                f"Baseline AuditRevision #{revision.pk}: "
                f"models={len(models)} events={created}"
            )
        )
