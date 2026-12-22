"""Record the current deployment commit/version/migrations for audit only."""

from django.core.management.base import BaseCommand, CommandError

from apps.app_audit.audit_tools import (
    applied_migrations,
    current_git_commit,
    current_version,
)
from apps.app_audit.models import AuditRevision


class Command(BaseCommand):
    help = "Record an AuditRevision row with commit, version and applied migrations."

    def add_arguments(self, parser):
        parser.add_argument("--commit", default="", help="Git commit SHA.")
        parser.add_argument(
            "--app-version", dest="app_version", default="", help="Application version."
        )
        parser.add_argument("--label", default="", help="Optional label/note.")

    def handle(self, *args, **options):
        commit = (options["commit"] or current_git_commit())[:80]
        version = (options["app_version"] or current_version())[:40]
        migrations = applied_migrations()
        latest = AuditRevision.objects.order_by("-recorded_at", "-pk").first()
        if (
            latest is not None
            and not latest.is_baseline
            and latest.git_commit == commit
            and latest.version == version
            and latest.applied_migrations == migrations
        ):
            self.stdout.write(
                self.style.SUCCESS("AuditRevision already up to date; nothing recorded.")
            )
            return
        revision = AuditRevision.objects.create(
            git_commit=commit,
            version=version,
            applied_migrations=migrations,
            label=options["label"],
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Recorded AuditRevision #{revision.pk}: "
                f"commit={commit or 'unknown'} version={version or 'unknown'} "
                f"migrations={len(migrations)}"
            )
        )
