"""Replay DB_Event rows into the database in chronological order.

Preserves primary keys, bypasses model validation (restore mode), suppresses
new audit events during the replay, verifies delete targets by state hash, and
resets auto-increment sequences to the recorded baseline high-water marks.
"""

from django.apps import apps as django_apps
from django.core.management.base import BaseCommand, CommandError
from django.db import models as django_models
from django.db import transaction as db_transaction

from apps.app_audit import context as provenance
from apps.app_audit.audit_tools import (
    reset_sequence_high_water,
    state_hash,
)
from apps.app_audit.models import AuditRevision, DB_Event, DBEventAction
from apps.app_audit.serialization import serialize_instance


def _shape_kwargs(model, state: dict) -> dict:
    kwargs = {}
    for field in model._meta.concrete_fields:
        if field.name not in state:
            continue
        raw = state[field.name]
        if getattr(field, "is_relation", False):
            if isinstance(raw, dict) and "pk" in raw:
                value = raw.get("pk")
            else:
                value = raw
            if value is not None:
                target = field.target_field
                try:
                    value = target.to_python(value)
                except Exception:
                    pass
            kwargs[field.attname] = value
        else:
            if field.primary_key:
                try:
                    raw = field.to_python(raw)
                except Exception:
                    pass
                kwargs[field.attname] = raw
                continue
            try:
                kwargs[field.attname] = field.to_python(raw)
            except Exception:
                kwargs[field.attname] = raw
    return kwargs


class Command(BaseCommand):
    help = (
        "Replay DB_Event rows (including baseline create events) into an empty "
        "database. Dry-run by default; pass --apply to write."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report only (default).")
        parser.add_argument("--apply", action="store_true", help="Write changes.")

    def handle(self, *args, **options):
        if options["dry_run"] and options["apply"]:
            raise CommandError("Use either --dry-run or --apply, not both.")
        dry_run = not options["apply"]
        events = list(DB_Event.objects.order_by("occurred_at", "pk"))
        if not events:
            self.stdout.write(self.style.SUCCESS("No DB_Event rows to replay."))
            return
        if dry_run:
            by_action = {}
            for event in events:
                by_action[event.action] = by_action.get(event.action, 0) + 1
            self.stdout.write(
                self.style.SUCCESS(
                    f"dry-run: events={len(events)} actions={by_action}"
                )
            )
            return

        applied = 0
        max_ids = {}
        with db_transaction.atomic(), provenance.suppress_events():
            for event in events:
                try:
                    model = django_apps.get_model(event.app_label, event.model)
                except LookupError as exc:
                    raise CommandError(
                        f"DB_Event #{event.pk}: unknown model "
                        f"{event.app_label}.{event.model}"
                    ) from exc
                if event.action == DBEventAction.CREATE:
                    existing = model._base_manager.filter(pk=event.object_id).first()
                    if existing is not None:
                        raise CommandError(
                            f"DB_Event #{event.pk}: {event.app_label}.{event.model}"
                            f"#{event.object_id} already exists"
                        )
                    kwargs = _shape_kwargs(model, event.new_state or {})
                    kwargs[model._meta.pk.attname] = model._meta.pk.to_python(
                        event.object_id
                    )
                    obj = model(**kwargs)
                    obj.save_base(raw=True, force_insert=True)
                elif event.action == DBEventAction.UPDATE:
                    obj = model._base_manager.filter(pk=event.object_id).first()
                    if obj is None:
                        raise CommandError(
                            f"DB_Event #{event.pk}: update target "
                            f"{event.app_label}.{event.model}#{event.object_id} missing"
                        )
                    kwargs = _shape_kwargs(model, event.new_state or {})
                    for name, value in kwargs.items():
                        setattr(obj, name, value)
                    obj.save_base(raw=True)
                elif event.action == DBEventAction.DELETE:
                    obj = model._base_manager.filter(pk=event.object_id).first()
                    if obj is None:
                        raise CommandError(
                            f"DB_Event #{event.pk}: delete target "
                            f"{event.app_label}.{event.model}#{event.object_id} missing"
                        )
                    current_hash = state_hash(serialize_instance(obj, truncate=False))
                    if event.state_hash and current_hash != event.state_hash:
                        raise CommandError(
                            f"DB_Event #{event.pk}: state mismatch before delete of "
                            f"{event.app_label}.{event.model}#{event.object_id}"
                        )
                    django_models.Model.delete(obj)
                else:
                    raise CommandError(
                        f"DB_Event #{event.pk}: unsupported action {event.action!r}"
                    )
                try:
                    max_ids[model._meta.label_lower] = max(
                        max_ids.get(model._meta.label_lower, 0),
                        int(event.object_id),
                    )
                except (TypeError, ValueError):
                    pass
                applied += 1

            baseline = (
                AuditRevision.objects.filter(is_baseline=True)
                .order_by("-recorded_at", "-pk")
                .first()
            )
            high_water = dict(baseline.sequence_high_water or {}) if baseline else {}
            for label, value in max_ids.items():
                high_water[label] = max(int(high_water.get(label, 0) or 0), value)
            reset_sequence_high_water(high_water)

        self.stdout.write(
            self.style.SUCCESS(
                f"Replayed {applied} DB_Event row(s) with preserved primary keys."
            )
        )
