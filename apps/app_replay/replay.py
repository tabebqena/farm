"""Replay a bundle into this database through the real HTTP stack.

The runner is deliberately unglamorous: create the identity furniture (users,
prelude rows), then re-submit each captured action in chronological order with a
:class:`django.test.Client`, translating source primary keys to target ones as
it goes. Derived rows are never copied — the business code recreates them, and
the new ``SaveLog`` rows are paired with the source ones as evidence that the
action had the same effect.
"""

import datetime
import io
import re
import sys
from dataclasses import dataclass, field

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import Client
from django.urls import NoReverseMatch, reverse
from django.utils import translation

from apps.app_audit import context as audit_context
from apps.app_audit.models import ActionTrace, SaveLog, TraceStatus

from . import adapters, bundle
from .models import ReplayRun
from .naturals import key_text
from .policy import policy_for

LANGUAGE_PREFIX = re.compile(r"^/(?P<lang>[a-z]{2}(?:-[a-z0-9]+)?)/")


class ReplayError(Exception):
    """The bundle cannot be replayed into this database."""


class TraceFailed(Exception):
    """A single trace did not reproduce its source effects."""

    def __init__(self, message, *, trace=None, detail=None):
        super().__init__(message)
        self.trace = trace
        self.detail = detail or {}


@dataclass
class ReplayReport:
    """Outcome of one replay run."""

    traces_ok: int = 0
    traces_skipped: int = 0
    traces_failed: int = 0
    skipped_soft_deleted: int = 0
    users_created: int = 0
    users_without_password: int = 0
    prelude_created: int = 0
    failures: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    mapping: dict = field(default_factory=dict)
    final_user_flags: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.traces_failed == 0


# --------------------------------------------------------------------------- #
# Natural-key resolution
# --------------------------------------------------------------------------- #
def _resolve_natural(label: str, key: list):
    """Return the live target row identified by *key*, or ``None``."""
    try:
        model = django_apps.get_model(label)
    except LookupError:
        return None
    policy = policy_for(label)
    if policy is None or not policy.natural:
        return None
    query = {}
    for name, part in zip(policy.natural, key):
        if isinstance(part, dict) and "model" in part:
            if "key" in part and part["key"] is not None:
                related = _resolve_natural(part["model"], part["key"])
            else:
                related = _resolve_natural(
                    part["model"], [part.get("pk")]
                ) or _by_pk(part["model"], part.get("pk"))
            if related is None:
                return None
            query[name] = related
        else:
            query[name] = part
    try:
        return model._base_manager.filter(**query).first()
    except (LookupError, ValueError, TypeError):
        return None


def _by_pk(label: str, pk):
    try:
        return django_apps.get_model(label)._base_manager.filter(pk=pk).first()
    except (LookupError, ValueError, TypeError):
        return None


# --------------------------------------------------------------------------- #
# Preflight
# --------------------------------------------------------------------------- #
def _check_target_is_empty() -> None:
    if ActionTrace.objects.exists():
        raise ReplayError(
            "target already contains action traces; replay into an empty, freshly "
            "seeded database (or pass --allow-existing to override)"
        )


def _seed_gaps(doc: dict) -> list[str]:
    gaps = []
    for row in doc["seed"].get("rows", []):
        found = _resolve_natural(row["model"], row["natural_key"])
        if found is None:
            gaps.append(key_text(row["model"], row["natural_key"]))
    return gaps


def _map_seed_rows(doc: dict, mapping: dict) -> None:
    """Map the bundle's seed rows onto the target's (already seeded) rows.

    Seed rows are created by ``manage.py seed`` on both sides, so they never
    appear in the prelude nor in any trace's saves. Their source primary keys
    still appear in trace kwargs and payloads (a project setup references a
    seeded category, a template belongs to a seeded project), so the mapping has
    to be primed from natural keys before the first trace runs.
    """
    for row in doc["seed"].get("rows", []):
        source_pk = row.get("source_pk")
        if not source_pk:
            continue
        found = _resolve_natural(row["model"], row["natural_key"])
        if found is None:
            continue
        mapping.setdefault(row["model"], {})[int(source_pk)] = found.pk


def _sqlite_timestamp_text(value: str) -> str:
    """Format an ISO-8601 string the way Django's SQLite backend stores it.

    The comparator reads the raw column text, so a patched timestamp must
    match the exact representation Django writes for ORM saves: a naive UTC
    datetime rendered with ``str()`` (space separator, no offset, trailing
    zeros dropped). The source rows were written by the ORM, so the patched
    values must look identical byte for byte.
    """
    from django.utils import timezone

    parsed = datetime.datetime.fromisoformat(value)
    if timezone.is_aware(parsed):
        parsed = timezone.make_naive(parsed, datetime.timezone.utc)
    return str(parsed)


def _patch_seed_timestamps(doc: dict, out) -> None:
    """Copy the source seed rows' timestamps onto the target's seeded rows.

    The target re-seeds its own rows at replay time, so their timestamps are
    the seed's, not the source's. The bundle's seed section carries the
    original values; here they are written back onto the rows the natural-key
    resolution matched. Deliberately raw SQL: the alternative (ORM re-save)
    would re-run business ``save()`` hooks and
    fabricate rows the source never had, and it would
    also re-stamp ``updated_at``. No provenance rows are touched (provenance
    tables are never compared).
    """
    from django.db import connection

    formatter = _sqlite_timestamp_text if connection.vendor == "sqlite" else lambda value: value
    patched = 0
    with connection.cursor() as cursor:
        for row in doc.get("seed", {}).get("rows", []):
            if not (row.get("created_at") or row.get("updated_at")):
                continue
            target = _resolve_natural(row["model"], row["natural_key"])
            if target is None:
                continue
            sets = []
            params = []
            for column in ("created_at", "updated_at"):
                value = row.get(column)
                if value:
                    sets.append(f"{column} = %s")
                    params.append(formatter(value))
            if not sets:
                continue
            cursor.execute(
                f"UPDATE {target._meta.db_table} "
                f"SET {', '.join(sets)} WHERE id = %s",
                [*params, target.pk],
            )
            patched += 1
    if patched:
        out(f"seed: timestamps restored on {patched} row(s)")


def _apply_seed_tombstones(doc: dict, report: ReplayReport, out) -> None:
    """Strip-and-skip tombstoned seed rows from pre-removal bundles (D8).

    Seed rows are recreated by ``manage.py seed`` on the target, not from
    bundle shapes, so a seed entry recorded soft-deleted means: guarded-delete
    the seeded row before journal replay (counted in the report). A tombstoned
    seed row that is not deletable under the current policy (or is blocked)
    fails loudly instead of being left live. ``deleted_at: null`` seed rows
    are ordinary live seed rows.
    """
    deleted = 0
    for row in doc.get("seed", {}).get("rows", []):
        if not row.get("deleted_at"):
            continue
        target = _resolve_natural(row["model"], row["natural_key"])
        report.skipped_soft_deleted += 1
        if target is None:
            continue
        if not getattr(target, "_hard_delete_allowed", False):
            raise ReplayError(
                f"pre-removal bundle marks seed row {row['model']} "
                f"{row.get('natural_key')} as soft-deleted, but "
                f"{target._meta.label} cannot be hard-deleted under the "
                "current policy; refusing to leave it live"
            )
        blockers = target.get_delete_blockers()
        if blockers:
            raise ReplayError(
                f"pre-removal bundle marks seed row {row['model']} "
                f"{row.get('natural_key')} as soft-deleted, but it is "
                f"blocked by: {', '.join(blockers)}"
            )
        target.delete()
        deleted += 1
    if deleted:
        out(f"seed: deleted {deleted} soft-deleted seed row(s) from the bundle")


# --------------------------------------------------------------------------- #
# Users
# --------------------------------------------------------------------------- #
def _apply_users(doc: dict, report: ReplayReport) -> dict:
    """Create or reconcile the bundle's users. Returns ``{username: user}``.

    The bundle's ``users`` section is the single source of truth for user
    state. Users missing from the target are created — with an unusable
    password unless the bundle carries a hash (the reset-after-replay policy
    never transports hashes by default). Users that already exist (e.g. the
    seed-created admin/officer) are reconciled to the bundle: identity
    fields, flags, groups and permissions all follow it, including removals
    (a group or permission revoked in the source is revoked here).

    ``is_active`` is forced to True while traces replay — an actor may have
    been deactivated *after* their last action — and the bundle's final value
    is recorded in ``report.final_user_flags`` for
    :func:`_apply_final_user_flags` to apply once the traces are done.

    Users are never deleted (deactivation only), so the plain ``objects``
    manager is sufficient for the username lookup.
    """
    from apps.app_base.timestamps import clear_save_timestamps, push_save_timestamps

    user_model = get_user_model()
    mapping: dict = {}
    for row in doc.get("users", []):
        username = row["username"]
        user = user_model.objects.filter(username=username).first()
        created = user is None
        if created:
            user = user_model(username=username)
            if row.get("password_hash"):
                user.password = row["password_hash"]
            else:
                user.set_unusable_password()
                report.users_without_password += 1

        wanted = {
            "email": row.get("email") or "",
            "first_name": row.get("first_name") or "",
            "last_name": row.get("last_name") or "",
            "is_staff": bool(row.get("is_staff")),
            "is_superuser": bool(row.get("is_superuser")),
        }
        changed = [
            name for name, value in wanted.items() if getattr(user, name) != value
        ]
        for name, value in wanted.items():
            setattr(user, name, value)
        if not user.is_active:
            user.is_active = True
            changed.append("is_active (forced active for replay)")
        if created or changed:
            # The custom user model carries BaseModel timestamps: carry the
            # source values on create *and* reconcile (a seed-created user is
            # reconciled, and the save() would otherwise re-stamp updated_at).
            # Old bundles and the legacy schema simply lack the keys.
            push_save_timestamps(
                [
                    {
                        "model": user_model._meta.label_lower,
                        "kind": "create" if created else "update",
                        "created_at": row.get("created_at"),
                        "updated_at": row.get("updated_at"),
                    }
                ]
            )
            try:
                user.save()
            finally:
                clear_save_timestamps()
        if created:
            report.users_created += 1
        elif changed:
            report.notes.append(
                f"user {username}: reconciled to the bundle "
                f"({', '.join(changed)})"
            )
        report.final_user_flags[username] = bool(row.get("is_active", True))

        wanted_groups = set(row.get("groups", []))
        current_groups = set(user.groups.values_list("name", flat=True))
        for name in sorted(wanted_groups - current_groups):
            group, _ = Group.objects.get_or_create(name=name)
            user.groups.add(group)
        for name in sorted(current_groups - wanted_groups):
            user.groups.remove(Group.objects.get(name=name))

        wanted_permissions = set(row.get("permissions", []))
        current_permissions = set(
            f"{perm.content_type.app_label}.{perm.codename}"
            for perm in user.user_permissions.all()
        )
        for permission in sorted(wanted_permissions - current_permissions):
            app_label, _, codename = permission.partition(".")
            perm = Permission.objects.filter(
                content_type__app_label=app_label, codename=codename
            ).first()
            if perm is None:
                report.notes.append(f"user {username}: unknown permission {permission}")
                continue
            user.user_permissions.add(perm)
        for permission in sorted(current_permissions - wanted_permissions):
            app_label, _, codename = permission.partition(".")
            perm = Permission.objects.filter(
                content_type__app_label=app_label, codename=codename
            ).first()
            if perm is not None:
                user.user_permissions.remove(perm)
        mapping[username] = user
    return mapping


def _apply_final_user_flags(
    doc: dict, mapping: dict, report: ReplayReport
) -> None:
    """Apply the bundle's final ``is_active`` after the traces have replayed.

    Actors are kept active while their traces replay (they were active when
    they acted); the recorded final flag lands only afterwards, so the target
    database ends with the source's user state. The source timestamps are
    re-applied around the save so this final write does not re-stamp
    ``updated_at`` with the replay time.
    """
    from apps.app_base.timestamps import clear_save_timestamps, push_save_timestamps

    user_model = get_user_model()
    for row in doc.get("users", []):
        user = mapping.get(row["username"])
        if user is None:
            continue
        final = bool(row.get("is_active", True))
        if user.is_active != final:
            user.is_active = final
            push_save_timestamps(
                [
                    {
                        "model": user_model._meta.label_lower,
                        "kind": "update",
                        "created_at": row.get("created_at"),
                        "updated_at": row.get("updated_at"),
                    }
                ]
            )
            try:
                user.save()
            finally:
                clear_save_timestamps()
            report.notes.append(
                f"user {user.username}: is_active set to {final} (final state)"
            )


# --------------------------------------------------------------------------- #
# Prelude
# --------------------------------------------------------------------------- #
def _shape_kwargs(label: str, shape: dict, mapping: dict) -> dict:
    model = django_apps.get_model(label)
    kwargs = {}
    for field in model._meta.concrete_fields:
        if field.name == "id":
            continue
        if field.name not in shape:
            continue
        value = shape[field.name]
        if field.name in {"created_at", "updated_at"}:
            # The shape stores ISO strings; parse them so the create keeps
            # the source row's timestamps. (Tombstoned prelude rows are
            # skipped in _apply_prelude before shapes are built.)
            if value:
                kwargs[field.name] = datetime.datetime.fromisoformat(value)
            continue
        if field.is_relation:
            if isinstance(value, dict) and value.get("pk") is not None:
                related_label = (value.get("model") or "").lower()
                mapped = mapping.get(related_label, {}).get(int(value["pk"]))
                if mapped is None:
                    raise adapters.MissingReference(
                        f"prelude {label}: {field.name} -> "
                        f"{related_label}#{value['pk']} not mapped"
                    )
                kwargs[field.attname] = mapped
            else:
                kwargs[field.attname] = None
        else:
            kwargs[field.name] = value
    return kwargs


def _apply_prelude(rows: list[dict], mapping: dict, report: ReplayReport) -> list[dict]:
    """Create every prelude row whose dependencies are already mapped.

    Returns the rows still waiting for a dependency (they are retried before
    each trace, because some prelude rows depend on business rows that only
    appear while the replay runs).
    """
    # Strip-and-skip (plan D8): a pre-removal row recorded with a non-null
    # ``deleted_at`` is not recreated; live rows referencing it surface as
    # loud missing references instead of resurrecting a tombstone.
    live_rows = []
    for row in rows:
        if (row.get("new_shape") or {}).get("deleted_at"):
            report.skipped_soft_deleted += 1
            continue
        live_rows.append(row)
    pending = live_rows
    while True:
        deferred = []
        progress = False
        for row in pending:
            label = row["model"]
            try:
                model = django_apps.get_model(label)
            except LookupError:
                deferred.append(row)
                continue
            policy = policy_for(label)
            if policy and policy.natural:
                key = [
                    part.get("pk") if isinstance(part, dict) else part
                    for part in (
                        row["new_shape"].get(name) for name in policy.natural
                    )
                ]
                existing = _resolve_natural(label, key) if key else None
                if existing is not None:
                    mapping.setdefault(label, {})[int(row["source_pk"])] = existing.pk
                    progress = True
                    continue
            try:
                kwargs = _shape_kwargs(label, row["new_shape"], mapping)
                obj = model(**kwargs)
                obj.save()
            except (adapters.MissingReference, LookupError, ValueError):
                deferred.append(row)
                continue
            mapping.setdefault(label, {})[int(row["source_pk"])] = obj.pk
            report.prelude_created += 1
            progress = True
        if not deferred or not progress:
            return deferred
        pending = deferred


# --------------------------------------------------------------------------- #
# Submission building
# --------------------------------------------------------------------------- #
def _language_for(path: str) -> str:
    match = LANGUAGE_PREFIX.match(path or "")
    return match.group("lang") if match else "en"


def _remap_kwargs(entry: dict, mapping: dict, *, allow_unmapped: bool = False) -> dict:
    view = entry["view_name"]
    models = adapters.KWARG_MODELS.get(view, {})
    kwargs = {}
    for name, value in (entry.get("view_kwargs") or {}).items():
        label = models.get(name)
        if label is None:
            kwargs[name] = int(value) if str(value).isdigit() else value
            continue
        mapped = mapping.get(label, {}).get(int(value))
        if mapped is None and allow_unmapped:
            mapped = int(value)
        if mapped is None:
            raise adapters.MissingReference(
                f"{view}: kwarg {name} -> {label}#{value} was never created"
            )
        kwargs[name] = mapped
    return kwargs


def _remap_payload(entry: dict, mapping: dict) -> dict:
    view = entry["view_name"]
    data = {}
    for name, values in (entry.get("payload") or {}).items():
        label = adapters.payload_model(view, name)
        if label is None:
            data[name] = values
            continue
        translated = []
        for value in values:
            if value in ("", None):
                translated.append(value)
                continue
            mapped = mapping.get(label, {}).get(int(value))
            if mapped is None:
                raise adapters.MissingReference(
                    f"{view}: payload {name} -> {label}#{value} was never created"
                )
            translated.append(str(mapped))
        data[name] = translated
    return data


def _url_for(entry: dict, mapping: dict, language: str, *, allow_unmapped: bool = False) -> str:
    view = entry["view_name"]
    kwargs = _remap_kwargs(entry, mapping, allow_unmapped=allow_unmapped)
    candidates = [view]
    if "/admin/" in (entry.get("path") or ""):
        candidates.insert(0, f"admin:{view}")
    with translation.override(language):
        for candidate in candidates:
            try:
                return reverse(candidate, kwargs=kwargs)
            except NoReverseMatch:
                continue
    raise TraceFailed(f"cannot reverse {view!r} with {kwargs!r}", trace=entry)


def _pair_saves(source_saves: list[dict], new_logs: list[SaveLog]) -> dict:
    """Pair source saves with the replay's saves by (model, kind) in order.

    A row created before the journal existed can appear as ``update`` on the
    source side and ``create`` on the target side; the second pass matches by
    model alone so such drift is tolerated instead of failing the whole trace.
    """
    remaining = list(new_logs)
    mapping: dict = {}
    unmatched = []
    for save in source_saves:
        model = save["model"]
        found = None
        for index, log in enumerate(remaining):
            if f"{log.app_label}.{log.model}".lower() == model and log.kind == save["kind"]:
                found = remaining.pop(index)
                break
        if found is None:
            for index, log in enumerate(remaining):
                if f"{log.app_label}.{log.model}".lower() == model:
                    found = remaining.pop(index)
                    break
        if found is None:
            unmatched.append(save)
            continue
        mapping.setdefault(model, {})[int(save["object_id"])] = _pk_value(
            found.object_id
        )
    return {"mapping": mapping, "unmatched": unmatched, "extra": remaining}


def _pk_value(value):
    """Return *value* as an ``int`` when it is numeric, else unchanged."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


# --------------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------------- #
def replay_bundle(
    doc: dict,
    *,
    dry_run: bool = False,
    limit: int | None = None,
    start: datetime.datetime | None = None,
    end: datetime.datetime | None = None,
    stop_on_error: bool = False,
    skip_unsupported: bool = False,
    allow_existing: bool = False,
    run_seed: bool = False,
    bundle_path: str = "",
    stdout=None,
) -> ReplayReport:
    """Replay *doc* into the current database and return a report."""
    out = stdout or (lambda text: sys.stdout.write(text + "\n"))
    report = ReplayReport()
    bundle.validate(doc)

    if not allow_existing:
        _check_target_is_empty()

    gaps = _seed_gaps(doc)
    if gaps:
        if run_seed:
            out(f"seed: {len(gaps)} row(s) missing, running 'manage.py seed'")
            call_command("seed", stdout=io.StringIO())
            gaps = _seed_gaps(doc)
        if gaps:
            raise ReplayError(
                "target is not seeded for this bundle; missing "
                f"{len(gaps)} natural key(s): " + ", ".join(gaps[:20])
                + (" ..." if len(gaps) > 20 else "")
                + "\nRun 'manage.py seed' first (or pass --run-seed)."
            )

    if not dry_run:
        _patch_seed_timestamps(doc, out)

    users = _apply_users(doc, report) if not dry_run else {}
    if report.users_without_password:
        report.notes.append(
            f"{report.users_without_password} user(s) recreated without a "
            "password hash — reset their passwords after the replay"
        )

    mapping: dict = {}
    report.mapping = mapping
    _map_seed_rows(doc, mapping)
    if not dry_run:
        _apply_seed_tombstones(doc, report, out)
    pending_prelude = list(doc.get("prelude", [])) if not dry_run else []

    def flush_prelude():
        """Create the prelude rows that are now unblocked.

        The prelude rows only exist because some action was not replayed, but
        they may depend on rows an earlier trace creates, so this is retried
        before every trace. The synthetic trace is bound only for the duration
        of the call: leaving it bound would make every request afterwards
        journal its saves into the prelude trace instead of its own.
        """
        nonlocal pending_prelude
        if not pending_prelude:
            return
        trace = ActionTrace.objects.create(
            method="CLI",
            path="manage.py replay_action_traces",
            action="replay_prelude",
            payload={"rows": len(pending_prelude)},
            status=TraceStatus.IN_PROGRESS,
        )
        token = audit_context.set_trace(trace)
        try:
            pending_prelude = _apply_prelude(pending_prelude, mapping, report)
        finally:
            audit_context.reset_trace(token)
            audit_context.finish_trace(
                trace,
                status=(
                    TraceStatus.SUCCESS
                    if not pending_prelude
                    else TraceStatus.FAILED
                ),
            )

    client = Client(SERVER_NAME="localhost")
    replayed = 0
    flush_prelude()
    for entry in doc["traces"]:
        flush_prelude()
        created = datetime.datetime.fromisoformat(entry["created_at"])
        if start and created < start:
            report.traces_skipped += 1
            continue
        if end and created > end:
            report.traces_skipped += 1
            continue
        if limit is not None and replayed >= limit:
            report.traces_skipped += 1
            continue
        replayed += 1

        if not entry.get("supported", True):
            if skip_unsupported:
                report.traces_skipped += 1
                out(
                    f"skip  #{entry['source_id']} {entry['view_name']} "
                    "(unsupported)"
                )
                continue
            report.traces_failed += 1
            report.failures.append(
                {
                    "source_id": entry["source_id"],
                    "action": entry["view_name"],
                    "error": "unsupported view (pass --skip-unsupported to skip)",
                }
            )
            if stop_on_error:
                break
            continue

        try:
            if dry_run:
                language = _language_for(entry.get("path", ""))
                url = _url_for(entry, mapping, language, allow_unmapped=True)
                out(f"dry   #{entry['source_id']} {entry['method']} {url}")
                report.traces_ok += 1
                continue
            _replay_trace(entry, mapping, users, client, report)
            report.traces_ok += 1
        except TraceFailed as exc:
            report.traces_failed += 1
            report.failures.append(
                {
                    "source_id": entry["source_id"],
                    "action": entry["view_name"],
                    "error": str(exc),
                    "detail": exc.detail,
                }
            )
            out(f"FAIL  #{entry['source_id']} {entry['view_name']}: {exc}")
            if stop_on_error:
                break
        except adapters.MissingReference as exc:
            report.traces_failed += 1
            report.failures.append(
                {
                    "source_id": entry["source_id"],
                    "action": entry["view_name"],
                    "error": f"missing reference: {exc}",
                }
            )
            out(f"FAIL  #{entry['source_id']} {entry['view_name']}: {exc}")
            if stop_on_error:
                break

    if report.skipped_soft_deleted:
        report.notes.append(
            f"skipped {report.skipped_soft_deleted} soft-deleted row(s) "
            "from the pre-removal bundle"
        )

    if not dry_run:
        _apply_final_user_flags(doc, users, report)

    if pending_prelude:
        report.notes.append(
            "prelude rows still unresolved: "
            + ", ".join(
                f"{row['model']}#{row['source_pk']}" for row in pending_prelude[:10]
            )
        )

    if not dry_run:
        ReplayRun.objects.create(
            bundle_sha256=bundle.compute_sha256(doc),
            bundle_path=bundle_path,
            source_version=(doc.get("source") or {}).get("version", ""),
            traces_ok=report.traces_ok,
            traces_skipped=report.traces_skipped,
            traces_failed=report.traces_failed,
            users_created=report.users_created,
            prelude_created=report.prelude_created,
            notes={
                "failures": report.failures[:50],
                "notes": report.notes[:50],
            },
        )
    return report


def _form_errors(response) -> dict:
    """Collect bound-form errors from a rendered response, if any.

    A rejected submission answers ``200`` and re-renders the page, so the only
    diagnostic is the form state the view left behind. Reading it here turns
    "did not reproduce every saved row" into an actionable message.
    """
    errors: dict = {}
    context = getattr(response, "context", None)
    if context is None:
        return errors
    stack = [context]
    inspected = 0
    while stack and inspected < 5000:
        value = stack.pop()
        inspected += 1
        if value is None:
            continue
        parts = getattr(value, "dicts", None)
        if parts:
            stack.extend(parts)
            continue
        if isinstance(value, dict):
            stack.extend(value.values())
            continue
        if isinstance(value, (list, tuple)):
            stack.extend(value)
            continue
        forms = getattr(value, "forms", None)
        if isinstance(forms, (list, tuple)):
            stack.extend(forms)
            continue
        formset = getattr(value, "formset", None)
        if formset is not None:
            stack.append(formset)
            continue
        if hasattr(value, "fields") and hasattr(value, "errors"):
            for field, messages in value.errors.items():
                errors.setdefault(field, []).extend(
                    str(message) for message in messages
                )
    return errors


def _is_tombstoned_save(save: dict) -> bool:
    """True for a pre-removal journal save recorded soft-deleted (strip-and-skip)."""
    if save.get("kind") == "soft_delete":
        return True
    return bool((save.get("new_shape") or {}).get("deleted_at"))


def _replay_trace(entry, mapping, users, client, report=None) -> None:
    """Re-submit one captured action and verify its effects."""
    actor_name = entry.get("actor")
    actor = users.get(actor_name) if actor_name else None
    if actor_name and actor is None:
        raise TraceFailed(f"actor {actor_name!r} is not in the bundle", trace=entry)
    if actor is not None:
        client.force_login(actor)

    language = _language_for(entry.get("path", ""))
    url = _url_for(entry, mapping, language)
    data = _remap_payload(entry, mapping)

    session = entry.get("session")
    if session:
        session_key, session_data = adapters.remap_session(session, mapping)
        store = client.session
        store[session_key] = session_data
        store.save()

    last_id = (
        SaveLog.objects.order_by("-id").values_list("id", flat=True).first() or 0
    )
    last_trace_id = (
        ActionTrace.objects.order_by("-id").values_list("id", flat=True).first() or 0
    )

    # The source's save entries carry their original timestamps; install them
    # so every BaseModel.save() the replayed request performs re-stamps the
    # row with the source's values instead of the replay time. The queue is
    # consumed save-by-save (model+kind, model-only fallback) and cleared
    # even when the submission raises.
    from apps.app_base.timestamps import clear_save_timestamps, push_save_timestamps

    # Strip-and-skip (D8): pre-removal saves recorded soft-deleted are removed
    # from pairing/timestamp queues; the recreated rows are guarded-deleted
    # after a successful submission below (counted once per distinct row).
    _all_saves = entry.get("saves", [])
    _tombstoned_saves = [s for s in _all_saves if _is_tombstoned_save(s)]
    _entry_saves = [s for s in _all_saves if not _is_tombstoned_save(s)]

    push_save_timestamps(_entry_saves)
    try:
        with translation.override(language):
            response = client.post(url, data=data)
    finally:
        clear_save_timestamps()

    # The replayed action's provenance trace is stamped with the replay time;
    # point it back at the source time so a later export reconstructs wizard
    # sessions with the same "rows that existed when the trace ran" filter as
    # the source (business rows now carry their original timestamps, and the
    # filter compares them against the trace's created_at).
    source_created = entry.get("created_at")
    if source_created:
        trace = ActionTrace.objects.filter(id__gt=last_trace_id).order_by("id").first()
        if trace is not None:
            trace.created_at = datetime.datetime.fromisoformat(source_created)
            trace.save(update_fields=["created_at"])

    if response.status_code not in (200, 302, 303):
        raise TraceFailed(
            f"HTTP {response.status_code} for {url}", trace=entry
        )

    new_logs = [
        log
        for log in SaveLog.objects.filter(id__gt=last_id).order_by("id")
        if log.kind != "hard_delete"
    ]
    source_saves = _entry_saves
    pairing = _pair_saves(source_saves, new_logs)
    for label, pairs in pairing["mapping"].items():
        mapping.setdefault(label, {}).update(pairs)

    if _tombstoned_saves:
        _seen_tombstones = set()
        for _save in _tombstoned_saves:
            _key = (_save["model"], str(_save["object_id"]))
            if _key in _seen_tombstones:
                continue
            _seen_tombstones.add(_key)
            if report is not None:
                report.skipped_soft_deleted += 1
            _target_pk = mapping.get(_save["model"], {}).get(int(_save["object_id"]))
            if _target_pk is None:
                continue
            _model = django_apps.get_model(_save["model"])
            _obj = _model.objects.filter(pk=_target_pk).first()
            if _obj is None:
                continue
            if not getattr(_obj, "_hard_delete_allowed", False) or _obj.get_delete_blockers():
                raise TraceFailed(
                    f"pre-removal bundle records {_save['model']}#{_save['object_id']} "
                    "as soft-deleted, but the replayed row cannot be "
                    "hard-deleted under the current policy",
                    trace=entry,
                )
            _obj.delete()

    if pairing["unmatched"]:
        first = pairing["unmatched"][0]
        form_errors = _form_errors(response)
        raise TraceFailed(
            "replay did not reproduce every saved row "
            f"({len(pairing['unmatched'])} missing, first: "
            f"{first['model']}/{first['kind']})"
            + (f"; form errors: {form_errors}" if form_errors else ""),
            trace=entry,
            detail={
                "unmatched": [
                    {"model": save["model"], "kind": save["kind"]}
                    for save in pairing["unmatched"]
                ],
                "unmatched_extra": [
                    {"model": f"{log.app_label}.{log.model}", "kind": log.kind}
                    for log in pairing["extra"]
                ],
                "form_errors": form_errors,
                "http_status": response.status_code,
            },
        )

