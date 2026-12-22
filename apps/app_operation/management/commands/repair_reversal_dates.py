"""Repair legacy reversal dates so reversals mirror their originals.

Every reversal record must carry the original record's date, and every mirror
transaction must carry its original transaction's date. Older data could have
a reversed original and its mirror on different days, which corrupted the
entity operation list's end-of-day balances.

Dry-run by default; pass ``--apply`` to write. Every change runs inside one
atomic block, so a validation failure leaves the database untouched.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction as db_transaction
from django.db.models import Q

from apps.app_base.dates import to_utc
from apps.app_base.logging_utils import audit_logger
from apps.app_transaction.models import Transaction


class Command(BaseCommand):
    help = (
        "Align reversal documents and mirror transactions to their original "
        "dates. Defaults to dry-run; pass --apply to write."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Report only (default)."
        )
        parser.add_argument("--apply", action="store_true", help="Write changes.")
        parser.add_argument(
            "--entity-id",
            type=int,
            help="Limit to reversals involving this entity id.",
        )

    def handle(self, *args, **options):
        if options["dry_run"] and options["apply"]:
            raise CommandError("Use either --dry-run or --apply, not both.")
        dry_run = not options["apply"]
        entity_id = options.get("entity_id")

        mirrors = (
            Transaction.objects.filter(reversal_of__isnull=False)
            .select_related("reversal_of", "content_type")
            .order_by("pk")
        )
        if entity_id is not None:
            mirrors = mirrors.filter(
                Q(source_id=entity_id) | Q(target_id=entity_id)
            )

        doc_fixes = 0
        mirror_fixes = 0
        seen_docs = set()

        with db_transaction.atomic():
            for mirror in mirrors.iterator():
                original = mirror.reversal_of
                document = mirror.document
                if document is not None:
                    reversal_doc = getattr(document, "reversed_by", None)
                    doc_key = (
                        (reversal_doc._meta.label_lower, reversal_doc.pk)
                        if reversal_doc is not None
                        else None
                    )
                    if (
                        reversal_doc is not None
                        and doc_key not in seen_docs
                        and getattr(document, "date", None)
                        and getattr(reversal_doc, "date", None)
                    ):
                        seen_docs.add(doc_key)
                        target_doc_date = document.date
                        if to_utc(reversal_doc.date) != to_utc(target_doc_date):
                            old_date = reversal_doc.date
                            doc_fixes += 1
                            self.stdout.write(
                                "fix_document "
                                f"{reversal_doc._meta.label_lower}:{reversal_doc.pk} "
                                f"old={old_date.isoformat()} "
                                f"new={target_doc_date.isoformat()}"
                            )
                            if not dry_run:
                                reversal_doc.date = target_doc_date
                                reversal_doc.save(update_fields=["date"])
                                audit_logger.info(
                                    "reversal_date_repaired | "
                                    f"document={reversal_doc._meta.label_lower}:"
                                    f"{reversal_doc.pk} | original={document.pk} | "
                                    f"old={old_date.isoformat()} | "
                                    f"new={target_doc_date.isoformat()}"
                                )

                target = original.date
                if to_utc(mirror.date) == to_utc(target):
                    continue

                old_mirror_date = mirror.date
                mirror_fixes += 1
                self.stdout.write(
                    f"fix_transaction transaction:{mirror.pk} "
                    f"original={original.pk} "
                    f"old={old_mirror_date.isoformat()} "
                    f"new={target.isoformat()}"
                )
                if not dry_run:
                    mirror.date = target
                    mirror.save(update_fields=["date"])
                    audit_logger.info(
                        "reversal_mirror_date_repaired | "
                        f"transaction={mirror.pk} | original={original.pk} | "
                        f"old={old_mirror_date.isoformat()} | "
                        f"new={target.isoformat()}"
                    )

        mode = "dry-run" if dry_run else "applied"
        self.stdout.write(
            self.style.SUCCESS(
                f"{mode}: document_fixes={doc_fixes} mirror_fixes={mirror_fixes}"
            )
        )
