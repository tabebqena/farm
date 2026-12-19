"""Build a portable bundle from the provenance journal.

The export is a *snapshot with history*: it carries the seed fingerprint, the
users, the objects that untraced or excluded actions created (the "prelude"),
and the ordered list of successful user actions with enough input to re-submit
them. It never carries files, and it never carries password hashes unless the
caller explicitly asks for them.
"""

import datetime

from django.apps import apps as django_apps
from django.contrib.auth import get_user_model
from django.db.models import Q

from apps.app_audit.models import ActionTrace, SaveLog, TraceStatus
from apps.app_audit.serialization import serialize_instance

from . import adapters, bundle
from .naturals import key_from_instance, key_from_shape, key_text
from .policy import POLICIES, policy_for, seeded_labels

#: Keys stripped from every stored payload (secrets / non-replayable).
DROP_PAYLOAD_KEYS = {"csrfmiddlewaretoken"}
FILE_MARKER = "__files__"

#: Admin URL prefix, used to classify traces as admin-originated.
ADMIN_PATH_PREFIX = "/admin/"


def _label(app_label: str, model: str) -> str:
    return f"{app_label}.{model}".lower()


def _is_admin(trace: ActionTrace) -> bool:
    return ADMIN_PATH_PREFIX in (trace.path or "")


def _is_file(trace: ActionTrace) -> bool:
    return FILE_MARKER in trace.payload or trace.action in adapters.FILE_VIEWS


def _covers_user_state(trace: ActionTrace) -> bool:
    """Whether the bundle's ``users`` section already covers this trace.

    Admin add/change/password-change actions on the user model only mutate
    user rows, and the users section carries the final state of every
    exported user (flags, groups, permissions). Replaying them would collide
    with the users already created from that section, and their captured
    password fields are redacted — so they are skipped instead, regardless
    of ``include_admin``. Both the configured user label and the legacy
    ``auth.user`` label (old journals) are covered.
    """
    if not _is_admin(trace):
        return False
    user_labels = {get_user_model()._meta.label_lower, "auth.user"}
    return any(
        _label(log.app_label, log.model) in user_labels
        for log in trace.saves.all()
    )


def _missing_saves(trace: ActionTrace) -> list[str]:
    """Rows the trace saved that no longer exist.

    ``Operation.hard_delete()`` (the grace-window undo) removes a fresh
    operation and its dependents through Django's collector. Its Undo trace
    now carries ``hard_delete`` SaveLog rows, which are expected to point at
    missing rows and are not counted separately — the trace is skipped because
    its creation saves are missing (its effects were deliberately erased), so
    without this check a replay would try to reproduce them and every later
    balance check would drift.

    User-model saves are skipped: their rows are carried by the bundle's
    ``users`` section (and the deprecated ``auth.user`` alias Django registers
    after the swap would otherwise query the legacy table that no longer
    exists).
    """
    user_labels = {get_user_model()._meta.label_lower, "auth.user"}
    missing = []
    for log in trace.saves.all():
        label = _label(log.app_label, log.model)
        if label in user_labels:
            continue
        try:
            model = django_apps.get_model(log.app_label, log.model)
        except LookupError:
            continue
        if model is None:
            continue
        if not model._base_manager.filter(pk=log.object_id).exists():
            missing.append(f"{log.app_label}.{log.model}#{log.object_id}/{log.kind}")
    return missing


def _clean_payload(payload: dict) -> dict:
    return {
        key: value
        for key, value in (payload or {}).items()
        if key not in DROP_PAYLOAD_KEYS and key != FILE_MARKER
    }


def _read_version() -> str:
    try:
        from pathlib import Path

        return (Path(__file__).resolve().parents[2] / "VERSION").read_text().strip()
    except OSError:
        return ""


# --------------------------------------------------------------------------- #
# Users
# --------------------------------------------------------------------------- #
def build_users(usernames: set[str], *, include_password_hashes: bool) -> list[dict]:
    """Serialize the requested users, optionally including password hashes.

    Reads through the default manager (``objects``). Under the custom user
    model (``app_base.User``) the audit timestamps are carried too, so a
    replayed database keeps the source users' ``created_at`` / ``updated_at``.
    Users are never deleted (deactivation only), so none are excluded here.
    """
    user_model = get_user_model()
    rows = []
    for user in user_model.objects.filter(username__in=sorted(usernames)).order_by(
        "username"
    ):
        row = {
            "username": user.username,
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "is_staff": bool(user.is_staff),
            "is_superuser": bool(user.is_superuser),
            "is_active": bool(user.is_active),
            "date_joined": user.date_joined.isoformat() if user.date_joined else None,
            "password_hash": user.password if include_password_hashes else None,
            "groups": sorted(user.groups.values_list("name", flat=True)),
            "permissions": sorted(
                f"{app_label}.{codename}"
                for app_label, codename in user.user_permissions.values_list(
                    "content_type__app_label", "codename"
                )
            ),
        }
        if hasattr(user, "created_at"):
            row["created_at"] = (
                user.created_at.isoformat() if user.created_at else None
            )
            row["updated_at"] = (
                user.updated_at.isoformat() if user.updated_at else None
            )
        rows.append(row)
    return rows


# --------------------------------------------------------------------------- #
# Seed fingerprint
# --------------------------------------------------------------------------- #
def build_seed() -> dict:
    """Collect the seed-owned rows from untraced ``SaveLog`` rows.

    ``manage.py seed`` runs outside any request, so its writes land in the
    journal with ``trace IS NULL``. Those rows are the only evidence of what the
    seed produced, and their natural keys are exactly the fingerprint a target
    database must match before replay.

    Scoped to ``policy.seeded`` models on purpose: an unrelated one-off shell
    write must not make a legitimate target look mismatched.
    """
    labels = seeded_labels()
    rows: dict[tuple[str, tuple], dict] = {}
    queryset = (
        SaveLog.objects.filter(trace__isnull=True)
        .exclude(kind__in=("hard_delete", "soft_delete"))
        .order_by("pk")
    )
    for log in queryset.iterator():
        label = _label(log.app_label, log.model)
        if label not in labels:
            continue
        key = key_from_shape(label, log.new_shape or {})
        if key is None:
            continue
        rows.setdefault((label, tuple(key)), {
            "model": label,
            "source_pk": str(log.object_id),
            "natural_key": key,
            "new_shape": log.new_shape or {},
        })

    # Timestamps: the target seeds its own rows at replay time, so their
    # timestamps are the seed's, not the source's. Read the live rows (not
    # the journal) so a seed row updated out-of-band keeps its final
    # ``updated_at``; the replay patches the values back onto the seeded rows.
    for (label, _key), row in rows.items():
        try:
            model = django_apps.get_model(label)
            live = model._base_manager.filter(pk=row["source_pk"]).first()
        except LookupError:
            continue
        if live is None:
            continue
        for name in ("created_at", "updated_at"):
            value = getattr(live, name, None)
            row[name] = value.isoformat() if value else None

    fingerprint: dict[str, list[str]] = {}
    for (label, _key), row in sorted(rows.items()):
        fingerprint.setdefault(label, []).append(key_text(label, row["natural_key"]))
    return {"rows": list(rows.values()), "fingerprint": fingerprint}


# --------------------------------------------------------------------------- #
# Trace entries
# --------------------------------------------------------------------------- #
def _save_entry(log: SaveLog) -> dict:
    shape = log.new_shape or {}
    return {
        "model": _label(log.app_label, log.model),
        "object_id": str(log.object_id),
        "kind": log.kind,
        "is_derived": bool(log.is_derived),
        "role": log.role,
        "new_shape": shape,
        # Original timestamps for the replay to stamp back onto the row. They
        # come from the journal's post-save shape, so the row's final values
        # are the last save's — exactly what the replayed row converges to.
        "created_at": shape.get("created_at"),
        "updated_at": shape.get("updated_at"),
    }


def _trace_entry(trace: ActionTrace) -> dict:
    entry = {
        "source_id": trace.pk,
        "created_at": trace.created_at.isoformat(),
        "method": trace.method,
        "path": trace.path,
        "view_name": trace.action,
        "view_kwargs": dict(trace.view_kwargs or {}),
        "actor": trace.actor.username if trace.actor_id else None,
        "status": trace.status,
        "root": [
            trace.root_app,
            trace.root_model,
            trace.root_pk,
        ],
        "payload": _clean_payload(trace.payload),
        "saves": [_save_entry(log) for log in trace.saves.all().order_by("pk")],
        "supported": trace.action in adapters.KWARG_MODELS,
    }
    session = adapters.build_session(trace)
    if session is not None:
        entry["session"] = session
    return entry


def _iter_references(entry: dict):
    """Yield ``(model label, source pk)`` pairs a trace entry depends on."""
    for log in entry["saves"]:
        for value in (log["new_shape"] or {}).values():
            if (
                isinstance(value, dict)
                and value.get("model")
                and value.get("pk") is not None
            ):
                yield value["model"].lower(), str(value["pk"])
        yield log["model"], str(log["object_id"])

    for name, value in entry["view_kwargs"].items():
        model = adapters.KWARG_MODELS.get(entry["view_name"], {}).get(name)
        if model and str(value).isdigit():
            yield model, str(value)

    for name, values in (entry.get("payload") or {}).items():
        model = adapters.payload_model(entry["view_name"], name)
        if not model:
            continue
        for value in values:
            if value not in ("", None) and str(value).isdigit():
                yield model, str(value)

    session = entry.get("session")
    if session:
        data = session["data"]
        if session["kind"] == "project_setup":
            for pk in data.get("categories", []):
                yield "app_entity.financialcategory", str(pk)
            for pk in data.get("templates", []):
                yield "app_inventory.producttemplate", str(pk)
            for section in ("workers", "vendors", "shareholders"):
                for pk in data.get(section, []):
                    yield "app_entity.entity", str(pk)
        else:
            if session.get("project") is not None:
                yield "app_entity.entity", str(session["project"])
            counterpart = data.get("vendor_id") or data.get("client_id")
            if counterpart is not None:
                yield "app_entity.entity", str(counterpart)
            for item in data.get("items", []):
                if item.get("product_template_id"):
                    yield "app_inventory.producttemplate", str(item["product_template_id"])
                if item.get("product_id"):
                    yield "app_inventory.product", str(item["product_id"])


# --------------------------------------------------------------------------- #
# Prelude
# --------------------------------------------------------------------------- #
def _hashable(key) -> tuple:
    """Turn a natural key (possibly containing nested dicts) into a hashable form."""
    parts = []
    for part in key or []:
        if isinstance(part, dict):
            if "key" in part:
                parts.append(("key", part.get("model"), _hashable(part.get("key"))))
            else:
                parts.append(("pk", part.get("model"), part.get("pk")))
        else:
            parts.append(part)
    return tuple(parts)


#: Models that must never be recreated by the prelude: they are created by
#: ``migrate`` (content types, permissions), by the ``users`` section, or they
#: are session storage. The user model's label resolves dynamically (the
#: legacy ``auth.user`` and the custom ``app_base.user`` are both skipped).
PRELUDE_SKIP = {
    "contenttypes.contenttype",
    "auth.group",
    "auth.permission",
    "auth.user",
    "sessions.session",
}


def _prelude_skip_labels() -> set[str]:
    """``PRELUDE_SKIP`` plus the configured user model's label."""
    return PRELUDE_SKIP | {get_user_model()._meta.label_lower}


def _build_prelude(selected: list[dict], seed: dict) -> tuple[list[dict], list[str]]:
    """Recreate rows that selected traces reference but never created.

    This happens when an action was skipped (admin excluded, file upload,
    failed) or performed outside a request (a CLI command). The prelude records
    enough of each row to recreate it before the traces run. Seed-owned rows are
    excluded: the target is expected to have them already (the fingerprint
    enforces it), so they must not be recreated here.
    """
    seed_keys = {
        (row["model"], _hashable(row["natural_key"])) for row in seed.get("rows", [])
    }
    prelude: list[dict] = []
    seen: set[tuple[str, str]] = set()
    missing: list[str] = []

    for entry in selected:
        # Rows this trace writes itself are never prelude candidates: the trace
        # is about to create them (a row that predates the journal can be
        # logged as an update while being inserted by this very request).
        for log in entry["saves"]:
            seen.add((log["model"], str(log["object_id"])))
        for label, pk in _iter_references(entry):
            if (label, pk) in seen:
                continue
            seen.add((label, pk))
            if label in _prelude_skip_labels():
                continue
            policy = policy_for(label)
            model = None
            try:
                model = django_apps.get_model(label)
                row = model._base_manager.filter(pk=pk).first()
            except (LookupError, ValueError):
                row = None
            if row is None:
                missing.append(f"{label}#{pk} (not found)")
                continue
            key = key_from_instance(row, policy)
            if key is not None and (label, _hashable(key)) in seed_keys:
                continue
            prelude.append(
                {
                    "model": label,
                    "source_pk": pk,
                    "new_shape": serialize_instance(row),
                }
            )
    return prelude, missing


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def build_bundle(
    *,
    include_admin: bool = True,
    include_failed: bool = False,
    users: str = "referenced",
    include_password_hashes: bool = False,
    source_version: str = "",
) -> dict:
    """Assemble the full bundle document (unsealed)."""
    queryset = ActionTrace.objects.select_related("actor").prefetch_related(
        "saves"
    ).order_by("created_at", "pk")
    if not include_failed:
        queryset = queryset.filter(status=TraceStatus.SUCCESS)
    else:
        queryset = queryset.filter(
            Q(status=TraceStatus.SUCCESS) | Q(status=TraceStatus.FAILED)
        )

    selected: list[dict] = []
    skipped: list[dict] = []
    actors: set[str] = set()
    user_state_skipped = 0

    for trace in queryset.iterator(chunk_size=200):
        if not include_admin and _is_admin(trace):
            skipped.append(
                {
                    "source_id": trace.pk,
                    "action": trace.action,
                    "reason": "admin path excluded",
                }
            )
            continue
        if _covers_user_state(trace):
            user_state_skipped += 1
            skipped.append(
                {
                    "source_id": trace.pk,
                    "action": trace.action,
                    "reason": "user state is covered by the bundle's users section",
                }
            )
            continue
        if _is_file(trace):
            skipped.append(
                {
                    "source_id": trace.pk,
                    "action": trace.action,
                    "reason": "file upload (contents are not journaled)",
                }
            )
            continue
        undone = _missing_saves(trace)
        if undone:
            skipped.append(
                {
                    "source_id": trace.pk,
                    "action": trace.action,
                    "reason": (
                        "rows were hard-deleted after this action "
                        f"({len(undone)} missing, first: {undone[0]})"
                    ),
                }
            )
            continue
        try:
            entry = _trace_entry(trace)
        except Exception as exc:  # a trace we cannot describe is not replayable
            skipped.append(
                {
                    "source_id": trace.pk,
                    "action": trace.action,
                    "reason": f"session reconstruction failed: {exc}",
                }
            )
            continue
        if not entry["supported"]:
            skipped.append(
                {
                    "source_id": trace.pk,
                    "action": trace.action,
                    "reason": "no replay adapter for this view",
                }
            )
            continue
        selected.append(entry)
        if entry["actor"]:
            actors.add(entry["actor"])

    seed = build_seed()
    prelude, missing = _build_prelude(selected, seed)

    user_model = get_user_model()
    if users == "all":
        usernames = set(user_model.objects.values_list("username", flat=True))
    else:
        usernames = actors

    doc = {
        "format": bundle.FORMAT,
        "version": bundle.VERSION,
        "source": {
            "version": source_version or _read_version(),
            "exported_at": datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat(),
            "trace_count": len(selected),
            "skipped_count": len(skipped),
        },
        "seed": seed,
        "users": build_users(
            usernames, include_password_hashes=include_password_hashes
        ),
        "prelude": prelude,
        "traces": selected,
        "skipped": skipped,
        "notes": {
            "unresolved_references": missing,
            "capture": "save-log reconstruction (session drafts are not journaled)",
            "user_state_skipped": user_state_skipped,
        },
    }
    if include_password_hashes:
        doc["secrets"] = True
    return doc
