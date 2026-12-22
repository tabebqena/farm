"""Align legacy operation creation-batch transactions with their operation date.

Editing an operation date used to move only the operation row, leaving its
origin=AUTO issuance/payment transactions on the old day. That made the
operation list's end-of-day balance disagree with the row date. Manual payments
and repayments (origin=MANUAL) are intentionally left on their own cash dates.

Dry-run by default; pass ``--apply`` to write. Runs atomically.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db_transaction
from django.db.models import Q

from apps.app_base.batch import Origin
from apps.app_base.dates import to_utc
from apps.app_base.logging_utils import audit_logger
from apps.app_base.mixins import HasRelatedTransactions
from apps.app_operation.models.operation import Operation


class Command(BaseCommand):
    help = (
        "Align operation origin=AUTO transactions with the operation date. "
        "Defaults to dry-run; pass --apply to write."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Report only (default)."
        )
        parser.add_argument("--apply", action="store_true", help="Write changes.")
        parser.add_argument(
            "--entity-id",
            type=int,
            help="Limit to operations involving this entity id.",
        )

    def handle(self, *args, **options):
        if options["dry_run"] and options["apply"]:
            raise CommandError("Use either --dry-run or --apply, not both.")
        dry_run = not options["apply"]
        entity_id = options.get("entity_id")

        operations = (
            Operation.objects.filter(reversed_by__isnull=True)
            .select_related("source", "destination")
            .order_by("pk")
        )
        if entity_id is not None:
            operations = operations.filter(
                Q(source_id=entity_id) | Q(destination_id=entity_id)
            )

        tx_fixes = 0
        with db_transaction.atomic():
            for operation in operations.iterator():
                own_txs = HasRelatedTransactions.get_all_transactions(
                    operation
                ).filter(origin=Origin.AUTO)
                for tx in own_txs.order_by("pk"):
                    if to_utc(tx.date) == to_utc(operation.date):
                        continue
                    old_date = tx.date
                    tx_fixes += 1
                    self.stdout.write(
                        f"fix_transaction transaction:{tx.pk} "
                        f"operation:{operation.pk} "
                        f"old={old_date.isoformat()} "
                        f"new={operation.date.isoformat()}"
                    )
                    if not dry_run:
                        tx.date = operation.date
                        tx.save(update_fields=["date"])
                        audit_logger.info(
                            "operation_transaction_date_repaired | "
                            f"transaction={tx.pk} | operation={operation.pk} | "
                            f"old={old_date.isoformat()} | "
                            f"new={operation.date.isoformat()}"
                        )

        mode = "dry-run" if dry_run else "applied"
        self.stdout.write(
            self.style.SUCCESS(f"{mode}: transaction_fixes={tx_fixes}")
        )
