"""``manage.py export_action_traces`` — write a portable replay bundle.

The bundle is the transport form of the provenance journal: seed fingerprint,
users, prelude rows and the ordered list of replayable actions. It is JSON so it
can be reviewed, diffed and archived.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.app_replay import bundle
from apps.app_replay.export import build_bundle


class Command(BaseCommand):
    help = (
        "Export successful user actions (plus seed/users/prelude) into a "
        "portable JSON bundle for replay_action_traces."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            "-o",
            default="audit-bundle.json",
            help="Bundle file to write (default: audit-bundle.json).",
        )
        parser.add_argument(
            "--exclude-admin",
            dest="include_admin",
            action="store_false",
            help=(
                "Skip Django-admin requests and carry their rows in the prelude "
                "instead. Admin actions are exported by default."
            ),
        )
        parser.add_argument(
            "--include-failed",
            action="store_true",
            help="Include failed traces (their writes normally rolled back).",
        )
        parser.add_argument(
            "--users",
            choices=["referenced", "all"],
            default="referenced",
            help=(
                "Export only the actors referenced by traces, or every user. "
                "'all' is the migration mode: it preserves every user's final "
                "state, so users created on the command line or in the admin "
                "are recreated on replay. Passwords are never exported unless "
                "--include-password-hashes is given — reset them after replay."
            ),
        )
        parser.add_argument(
            "--include-password-hashes",
            action="store_true",
            help=(
                "Export password hashes. Off by default: a bundle with hashes is "
                "a credential file."
            ),
        )
        parser.add_argument(
            "--to-stdout",
            dest="to_stdout",
            action="store_true",
            help="Write the bundle to stdout instead of a file.",
        )

    def handle(self, *args, **options):
        doc = build_bundle(
            include_admin=options["include_admin"],
            include_failed=options["include_failed"],
            users=options["users"],
            include_password_hashes=options["include_password_hashes"],
        )

        if options["to_stdout"]:
            self.stdout.write(bundle.dumps(doc), ending="")
            return

        path = options["output"]
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(bundle.dumps(doc))
        except OSError as exc:
            raise CommandError(f"cannot write bundle: {exc}") from exc

        source = doc["source"]
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {path}: {source['trace_count']} trace(s), "
                f"{source['skipped_count']} skipped, "
                f"{len(doc['users'])} user(s), "
                f"{len(doc['prelude'])} prelude row(s), "
                f"{len(doc['seed']['rows'])} seed row(s)."
            )
        )
        if doc["notes"].get("unresolved_references"):
            self.stdout.write(
                self.style.WARNING(
                    "Unresolved references: "
                    + ", ".join(doc["notes"]["unresolved_references"][:10])
                )
            )
        if doc["notes"].get("user_state_skipped"):
            self.stdout.write(
                self.style.WARNING(
                    f"{doc['notes']['user_state_skipped']} admin "
                    "user-management trace(s) skipped — the bundle's users "
                    "section carries the final user state (use --users all "
                    "to preserve every user)."
                )
            )
