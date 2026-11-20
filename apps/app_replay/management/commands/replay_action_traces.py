"""``manage.py replay_action_traces`` — re-submit a bundle into this database.

The target must be migrated and seeded. Actions are replayed chronologically
through the real HTTP stack, so derived rows are recomputed by current code.
Every trace is verified by pairing its new ``SaveLog`` rows with the source ones.
"""

import datetime

from django.core.management.base import BaseCommand, CommandError

from apps.app_replay import bundle
from apps.app_replay.replay import ReplayError, replay_bundle


def _parse_moment(value: str) -> datetime.datetime:
    """Parse ``YYYY-MM-DD`` or an ISO-8601 timestamp into an aware datetime."""
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError as exc:
        raise CommandError(f"invalid date/time {value!r}: {exc}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


class Command(BaseCommand):
    help = (
        "Replay an export_action_traces bundle into this (empty, seeded) "
        "database by re-submitting the recorded actions."
    )

    def add_arguments(self, parser):
        parser.add_argument("bundle", help="Bundle file written by export_action_traces.")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate the bundle and resolve every URL, without writing.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Replay at most N traces.",
        )
        parser.add_argument(
            "--from",
            dest="start",
            default=None,
            help="Replay traces created at or after this ISO date/time.",
        )
        parser.add_argument(
            "--to",
            dest="end",
            default=None,
            help="Replay traces created at or before this ISO date/time.",
        )
        parser.add_argument(
            "--stop-on-error",
            action="store_true",
            help="Abort at the first failing trace instead of continuing.",
        )
        parser.add_argument(
            "--skip-unsupported",
            action="store_true",
            help="Skip traces that have no replay adapter instead of failing.",
        )
        parser.add_argument(
            "--allow-existing",
            action="store_true",
            help="Allow replaying into a database that already has action traces.",
        )
        parser.add_argument(
            "--run-seed",
            action="store_true",
            help="Run 'manage.py seed' when the target is not seeded.",
        )

    def handle(self, *args, **options):
        try:
            doc = bundle.load(options["bundle"])
        except bundle.BundleError as exc:
            raise CommandError(str(exc)) from exc

        start = _parse_moment(options["start"]) if options["start"] else None
        end = _parse_moment(options["end"]) if options["end"] else None

        try:
            report = replay_bundle(
                doc,
                dry_run=options["dry_run"],
                limit=options["limit"],
                start=start,
                end=end,
                stop_on_error=options["stop_on_error"],
                skip_unsupported=options["skip_unsupported"],
                allow_existing=options["allow_existing"],
                run_seed=options["run_seed"],
                bundle_path=options["bundle"],
                stdout=lambda text: self.stdout.write(text),
            )
        except ReplayError as exc:
            raise CommandError(str(exc)) from exc

        for note in report.notes:
            self.stdout.write(self.style.WARNING(note))

        summary = (
            f"{'Dry run: ' if options['dry_run'] else ''}"
            f"{report.traces_ok} replayed, {report.traces_skipped} skipped, "
            f"{report.traces_failed} failed; "
            f"{report.users_created} user(s) created, "
            f"{report.prelude_created} prelude row(s) created."
        )
        if report.ok:
            self.stdout.write(self.style.SUCCESS(summary))
            return

        self.stdout.write(self.style.ERROR(summary))
        for failure in report.failures:
            self.stdout.write(
                self.style.ERROR(
                    f"  #{failure['source_id']} {failure['action']}: "
                    f"{failure['error']}"
                )
            )
        raise CommandError(
            f"{report.traces_failed} trace(s) failed to replay"
        )
