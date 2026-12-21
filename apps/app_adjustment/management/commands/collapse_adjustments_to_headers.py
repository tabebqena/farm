"""One-time normalization: collapse legacy per-row Adjustment documents into
one active generic header per operation (reverse-and-replace at run datetime).
"""

from datetime import datetime, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db_transaction
from django.utils import timezone

from apps.app_adjustment.models import Adjustment, AdjustmentType
from apps.app_operation.models.operation_type import OperationType


class Command(BaseCommand):
    help = (
        "Collapse legacy per-row adjustments into one active generic "
        "Adjustment header per operation. Defaults to dry-run; pass --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report only.")
        parser.add_argument("--apply", action="store_true", help="Write changes.")
        parser.add_argument(
            "--at",
            help="ISO datetime for the reversal/header pair (default now UTC).",
        )
        parser.add_argument("--officer", help="Staff username to attribute rows.")

    def handle(self, *args, **options):
        if options["dry_run"] and options["apply"]:
            raise CommandError("Use either --dry-run or --apply, not both.")
        dry_run = not options["apply"]
        if options.get("at"):
            run_at = datetime.fromisoformat(options["at"])
            if timezone.is_naive(run_at):
                run_at = run_at.replace(tzinfo=dt_timezone.utc)
        else:
            run_at = timezone.now()

        User = get_user_model()
        if options.get("officer"):
            officer = User.objects.filter(
                username=options["officer"], is_staff=True
            ).first()
            if officer is None:
                raise CommandError("Staff officer not found.")
        else:
            officer = User.objects.filter(is_staff=True).order_by("pk").first()
            if officer is None:
                raise CommandError("No staff officer available.")

        operations = (
            OperationObjects()
            .filter(
                operation_type__in=(
                    OperationType.PURCHASE,
                    OperationType.SALE,
                    OperationType.EXPENSE,
                ),
                adjustments__is_active=True,
            )
            .distinct()
            .order_by("pk")
        )

        converted = 0
        skipped = 0
        for operation in operations:
            with db_transaction.atomic():
                op = operation.__class__.objects.select_for_update().get(
                    pk=operation.pk
                )
                active_headers = list(
                    op.adjustments.filter(is_active=True).order_by("pk")
                )
                if not active_headers:
                    continue
                already_normalized = len(active_headers) == 1 and (
                    AdjustmentType.is_header(active_headers[0].type)
                )
                if already_normalized:
                    skipped += 1
                    continue
                net = sum(
                    (header.signed_amount for header in active_headers),
                    start=header_amount_zero(),
                )
                self.stdout.write(
                    f"operation={op.pk} active_headers={len(active_headers)} net={net}"
                )
                if dry_run:
                    converted += 1
                    continue
                for header in active_headers:
                    header.reverse(
                        officer=officer,
                        date=run_at,
                        reason="Collapsed into one operation adjustment header.",
                        _internal=True,
                    )
                if net:
                    new_type = AdjustmentType.header_type_for(
                        op.operation_type, net > 0
                    )
                    new_header = Adjustment(
                        operation=op,
                        type=new_type,
                        amount=abs(net),
                        reason="Collapsed legacy adjustments.",
                        date=run_at,
                        officer=officer,
                        is_active=True,
                    )
                    new_header.full_clean()
                    new_header.save()
                converted += 1
        mode = "dry-run" if dry_run else "applied"
        self.stdout.write(
            self.style.SUCCESS(
                f"{mode}: converted={converted} skipped={skipped}"
            )
        )


def header_amount_zero():
    from decimal import Decimal

    return Decimal("0")


def OperationObjects():
    from apps.app_operation.models.operation import Operation

    return Operation.objects.all()
