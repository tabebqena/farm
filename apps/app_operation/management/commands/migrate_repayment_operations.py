"""Convert legacy repayment transactions into repayment operations.

Before repayment operations existed, LOAN_REPAYMENT /
WORKER_ADVANCE_REPAYMENT transactions were attached directly to the loan or
worker-advance operation. This command preserves the audit trail by reversing
each legacy active repayment transaction and creating the equivalent linked
repayment operation (issuance + repayment pair) on the same date and amount.

Dry-run by default; pass ``--apply`` to write. Runs atomically.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db_transaction
from django.db.models import Q

from apps.app_base.logging_utils import audit_logger
from apps.app_base.mixins import HasRelatedTransactions
from apps.app_operation.models.operation import Operation
from apps.app_operation.models.operation_type import OperationType
from apps.app_transaction.models import Transaction
from apps.app_transaction.transaction_type import TransactionType


class Command(BaseCommand):
    help = (
        "Convert legacy active repayment transactions into linked repayment "
        "operations. Defaults to dry-run; pass --apply to write."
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

        parents = Operation.objects.filter(
            operation_type__in=[
                OperationType.LOAN,
                OperationType.WORKER_ADVANCE,
            ]
        )
        if entity_id is not None:
            parents = parents.filter(
                Q(source_id=entity_id) | Q(destination_id=entity_id)
            )
        parents = parents.order_by("pk")

        legacy_by_parent = {
            OperationType.LOAN: TransactionType.LOAN_REPAYMENT,
            OperationType.WORKER_ADVANCE: TransactionType.WORKER_ADVANCE_REPAYMENT,
        }
        migrated = 0
        skipped_reversed = 0

        with db_transaction.atomic():
            for parent in parents.iterator():
                parent = Operation.objects.cast(parent)
                rep_type = legacy_by_parent[parent.operation_type]
                own_txs = HasRelatedTransactions.get_all_transactions(parent)
                active = own_txs.filter(
                    type=rep_type,
                    reversal_of__isnull=True,
                    reversed_by__isnull=True,
                ).order_by("pk")
                for legacy in active:
                    migrated += 1
                    self.stdout.write(
                        f"migrate_repayment operation:{parent.pk} "
                        f"legacy_transaction:{legacy.pk} "
                        f"amount={legacy.amount} date={legacy.date.isoformat()}"
                    )
                    if dry_run:
                        continue
                    legacy.reverse(
                        officer=legacy.officer,
                        reason="Migrated to repayment operation",
                    )
                    parent.create_repayment_transaction(
                        amount=legacy.amount,
                        officer=legacy.officer,
                        date=legacy.date,
                        description=legacy.description,
                    )
                    audit_logger.info(
                        "repayment_operation_migrated | "
                        f"parent_operation={parent.pk} | "
                        f"legacy_transaction={legacy.pk} | "
                        f"amount={legacy.amount} | date={legacy.date.isoformat()}"
                    )
                skipped_reversed += own_txs.filter(
                    type=rep_type,
                    reversal_of__isnull=True,
                    reversed_by__isnull=False,
                ).count()

        mode = "dry-run" if dry_run else "applied"
        self.stdout.write(
            self.style.SUCCESS(
                f"{mode}: migrated={migrated} "
                f"already_reversed_skipped={skipped_reversed}"
            )
        )
