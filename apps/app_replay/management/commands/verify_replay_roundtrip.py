"""``manage.py verify_replay_roundtrip`` — the two-step replay test.

Step 1: export the current database, replay it into a fresh database and
compare the two row by row (accepted differences are documented in
``apps/app_replay/compare.py``).

Step 2: export the replayed database, replay it into a second fresh database
and compare all three pair by pair — the replay-of-the-replay must be
byte-identical to the replay, ids included.

Run it with the normal ``DJANGO_DATABASE_URL`` (or pass ``--db1`` to verify a
different source database). Intermediate files live in ``tmp/`` and are
removed on success; pass ``--keep`` to retain them.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.app_replay import bundle, compare, roundtrip


class Command(BaseCommand):
    help = (
        "Verify the audit replay engine: export, replay, then compare the "
        "databases row by row — twice, so the replay of the replay must be "
        "byte-identical to the replay."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--workdir",
            default=str(settings.BASE_DIR / "tmp"),
            help="Directory for the intermediate databases and bundles "
            "(default: tmp/).",
        )
        parser.add_argument(
            "--keep",
            action="store_true",
            help="Keep the intermediate databases and bundles after the run.",
        )
        parser.add_argument(
            "--dumpdata",
            action="store_true",
            help=(
                "Also run 'manage.py dumpdata' (JSON) on each of the three "
                "databases. The files (roundtrip-db1.json, roundtrip-db2.json, "
                "roundtrip-db3.json in the work directory) are kept so an "
                "external diff tool can compare them; db2 vs db3 is the clean "
                "pair (db1 carries the hard-delete id ripple)."
            ),
        )
        parser.add_argument(
            "--db1",
            default=None,
            help="Database URL of the source database (default: the database "
            "configured by DJANGO_DATABASE_URL).",
        )
        parser.add_argument(
            "--bundle",
            default=None,
            help=(
                "Skip the step-1 export and replay this existing bundle "
                "instead. The User-model migration mode: the bundle was "
                "exported under the old schema (old code), so exporting the "
                "source again with the new code is impossible; the step-1 "
                "comparison then accepts the user-table swap."
            ),
        )

    def handle(self, *args, **options):
        try:
            result = roundtrip.run_roundtrip(
                db1_url=options["db1"],
                workdir=Path(options["workdir"]),
                keep=options["keep"],
                dumpdata=options["dumpdata"],
                bundle_path=(
                    Path(options["bundle"]) if options["bundle"] else None
                ),
                stdout=lambda text: self.stdout.write(text),
            )
        except (roundtrip.RoundtripError, compare.ComparisonError, bundle.BundleError) as exc:
            raise CommandError(str(exc)) from exc

        for step in result.steps:
            self.stdout.write(
                (self.style.SUCCESS if step.ok else self.style.ERROR)(step.name)
            )
            for line in step.lines:
                self.stdout.write(f"    {line}")
        if not result.ok:
            raise CommandError(
                "roundtrip verification failed — intermediate files were kept "
                f"in {options['workdir']}"
            )
        self.stdout.write(
            self.style.SUCCESS("Roundtrip verification passed (both steps).")
        )
