"""Shared base model classes used across every app.

:class:`BaseModel` provides the common ``id`` plus ``created_at`` / ``updated_at``
audit fields and full validation on every save. Physical deletion is a guarded
hard delete (see :meth:`BaseModel.delete`): only master-data models opt in via
``_hard_delete_allowed``; financial records are reversed instead, and the single
exception is the grace-window ``Operation.hard_delete``. :class:`ReversableModel`
extends it for records that an officer can reverse, guarding the original record
against mutation and coordinating the reversal of its related transactions.
"""

import re
import typing
from typing import Collection, List

from django.contrib.auth.models import AbstractUser, UserManager
from django.core.exceptions import ValidationError
from django.db import DEFAULT_DB_ALIAS
from django.db import models
from django.db import transaction as db_transaction
from django.db.models.expressions import DatabaseDefault
from django.forms import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

if typing.TYPE_CHECKING:
    from apps.app_transaction.transaction_type import TransactionType

from .cache import LEDGER_MODEL_LABELS, bump_ledger_generation
from .logging_utils import audit_logger, logger
from .managers import DefaultManager, SafeQuerySet
from .mixins import HasRelatedTransactions
from .reversal import active_records_q

# TODO use database level constrains for dataintegrity.
# TODO add finiancial period closing


# Field names that make a record identifiable in the central delete log.
# ``BaseModel.delete()`` includes whichever of these the concrete model exposes
# so the audit line keeps the context the old per-model ``delete()`` overrides
# used to add (operation type/amount/source/destination, contact
# type/value/entity, stakeholder parent/target/role, product
# template/quantity/status, ...). FK targets render through their ``str()``
# (names / usernames) so the line stays flat and greppable.
_DELETE_LOG_CONTEXT_FIELDS = (
    "name",
    "label",
    "value",
    "contact_type",
    "entity",
    "parent",
    "target",
    "role",
    "operation",
    "operation_type",
    "type",
    "source",
    "destination",
    "amount",
    "officer",
    "product_template",
    "quantity",
    "status",
    "active",
)

class _HardDeletePlan:
    """Side-effect-free result of planning a guarded hard delete.

    ``deletion_set`` holds the business rows (roots plus BFS-collected owned
    rows); ``counter_rows`` holds internal ``NumberCounter`` cleanup rows that
    are deleted in the same atomic block but are not business rows (no SaveLog);
    ``m2m_links`` lists ``(through-model label, count)`` for every auto-created
    M2M link the Collector will remove, so previews can list every deletable
    row; ``file_deletions`` lists storage paths removed on commit.
    """

    __slots__ = ("blockers", "deletion_set", "counter_rows", "m2m_links", "file_deletions")

    def __init__(self, blockers, deletion_set, counter_rows, m2m_links, file_deletions):
        self.blockers = blockers
        self.deletion_set = deletion_set
        self.counter_rows = counter_rows
        self.m2m_links = m2m_links
        self.file_deletions = file_deletions


def _camel_to_snake(name: str) -> str:
    """Convert a CamelCase class name into a snake_case audit event token.

    ``ContactInfo`` -> ``contact_info``, ``Operation`` -> ``operation``.
    """
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


# -----------------------------
# Base Model
# -----------------------------
class BaseModel(models.Model):
    """Abstract base model shared by every record in the project.

    Provides the common ``id`` plus the ``created_at`` / ``updated_at`` audit
    timestamps and full validation on every ``save()``. ``delete()`` is a
    guarded hard delete available only to models that opt in with
    ``_hard_delete_allowed = True`` (master data); every other model raises a
    ``ValidationError`` naming the correct path (reversal, grace Undo, parent
    collection, or deactivation).

    The timestamps are plain columns with ``default=timezone.now`` (the former
    ``auto_now_add`` / ``auto_now``): ``created_at`` is filled only at
    creation and ``updated_at`` is re-stamped on every update by ``save()``.
    Because they are ordinary fields, the replay engine can write the original
    values back — see :mod:`apps.app_base.timestamps`.
    """

    id: models.BigAutoField
    # ``editable=False`` is what the auto flags used to imply: the fields stay
    # out of model forms and skip validation (a not-yet-defaulted ``None``
    # must not fail the ``full_clean()`` that runs on every save).
    created_at = models.DateTimeField(
        _("created at"), default=timezone.now, editable=False
    )
    updated_at = models.DateTimeField(
        _("updated at"), default=timezone.now, editable=False
    )

    objects = DefaultManager  # every row; guards live in delete(), not managers

    # --- Hard-delete guard configuration (override per concrete model) ----- #
    # Default-deny: only master-data models opt in. Everything else raises
    # from delete() (reversal / grace Undo / parent-collection only).
    _hard_delete_allowed: bool = False
    # Reverse relation accessor names whose dependents are AUTO-collected
    # (hard-deleted) with this record, and which are therefore excluded from
    # the deletion guard. Used to break circular dependencies
    # (A references B and B references A): declare the side that may cascade.
    _hard_delete_auto_relations: typing.Tuple[str, ...] = ()
    # Reverse relation accessor names to ignore entirely in the guard (neither
    # block nor auto-delete). Reserved for references the caller intentionally
    # leaves behind.
    _delete_guard_ignore_relations: typing.Tuple[str, ...] = ()

    class Meta:
        abstract = True

    def clean_fields(self, exclude: Collection[str] | None = None) -> None:
        """
        Overridden to simulate forms.clean{field_name} Clean all fields and raise a ValidationError containing a dict
        of all validation errors if any occur.
        """
        if exclude is None:
            exclude = set()

        errors = {}
        for f in self._meta.fields:
            if f.name in exclude or f.generated:
                continue
            # Skip validation for empty fields with blank=True. The developer
            # is responsible for making sure they have a valid value.
            raw_value = getattr(self, f.attname)
            if f.blank and raw_value in f.empty_values:
                continue
            # Skip validation for empty fields when db_default is used.
            if isinstance(raw_value, DatabaseDefault):
                continue
            try:
                if getattr(self, f"clean_{f.name}", None) is not None:
                    getattr(self, f"clean_{f.name}")()
            except ValidationError as e:
                errors[f.name] = e.error_list

        if errors:
            raise ValidationError(errors)

        return super().clean_fields(exclude)

    def post_save(self, post_save_tasks):
        """Run the queued post-save tasks after a successful ``save()``."""
        for f, f_args, f_kwargs in post_save_tasks:
            f(*f_args, **f_kwargs)

    def _apply_replay_timestamps(self, kind) -> list:
        """Apply the pending replay timestamp override for this save, if any.

        Returns the list of timestamp field names that were written (empty
        when the queue has no entry for this record). The replay runner
        installs the source's save entries with
        :func:`apps.app_base.timestamps.push_save_timestamps`; each
        ``save()`` consumes the next matching entry so the replayed row
        keeps the source's ``created_at`` / ``updated_at``.
        """
        from .timestamps import parse_iso, pop_save_timestamps

        # The journal (and therefore the queue entries) records proxy models
        # under their concrete model — the same rule `record_save` applies.
        concrete = (self._meta.concrete_model or type(self))._meta
        entry = pop_save_timestamps(concrete.label_lower, kind)
        if entry is None:
            return []
        applied = []
        for name in ("created_at", "updated_at"):
            value = parse_iso(entry.get(name))
            if value is not None:
                setattr(self, name, value)
                applied.append(name)
        return applied

    def _prepare_batch_number(self) -> None:
        """Allocate (or sync) this row's persistent batch number before validation.

        Runs inside ``save()``'s atomic block, before ``full_clean()`` — the
        only place counter writes may happen. Models with a batch number
        override this to allocate when adding without a number, or sync the
        scope counter when an explicit/shared number is saved. The default is
        a no-op. ``full_clean()``, forms and GET paths never write counters.
        """

    def save(self, *args, **kwargs):
        """Validate, save, record provenance and run post-save tasks atomically.

        The whole sequence runs inside one transaction so the row, its audit
        ``SaveLog`` (and the ``ActionTrace`` flushed on the first write of a
        traced request) commit or roll back together.

        ``updated_at`` is re-stamped on every update (the former ``auto_now``);
        ``created_at`` keeps its creation-time default (the former
        ``auto_now_add``). A replay override — installed by the replay engine
        via :mod:`apps.app_base.timestamps` — wins over the stamp so replayed
        rows carry the source's original timestamps.
        """
        with db_transaction.atomic():
            self._prepare_batch_number()
            self.full_clean()
            provenance_kind = kwargs.pop("provenance_kind", None)
            kind = provenance_kind or ("create" if self._state.adding else "update")
            stamped = self._apply_replay_timestamps(kind)
            if not stamped and not self._state.adding:
                self.updated_at = timezone.now()
                stamped = ["updated_at"]
            update_fields = kwargs.get("update_fields")
            if update_fields is not None and stamped:
                kwargs["update_fields"] = set(update_fields) | set(stamped)
            rv = super().save(
                force_insert=kwargs.get("force_insert", False),
                force_update=kwargs.get("force_update", False),
                using=kwargs.get("using", None),
                update_fields=kwargs.get("update_fields", None),
            )

            # Ledger write: cached money figures (reports, balances) are
            # stale from here on. Defer the invalidation to commit — the
            # post-save tasks below may still write more rows in this
            # transaction, and a rollback must not invalidate (nor may a
            # reader cache pre-commit data under the new generation).
            concrete = (self._meta.concrete_model or type(self))._meta
            if concrete.label_lower in LEDGER_MODEL_LABELS:
                db_transaction.on_commit(bump_ledger_generation)

            self._record_provenance(kind)
            self.post_save(kwargs.get("post_save_tasks", []))
            return rv

    def _record_provenance(self, kind):
        """Record this save in the audit trail (no-op when tracking is off).

        Delegates to :mod:`apps.app_audit.context`; on the first tracked write
        of a request this also flushes the pending ``ActionTrace``. Failures
        are intentionally **not** swallowed here: the audit write and the
        business write share the surrounding transaction, so a broken audit
        write fails the whole save instead of silently diverging.
        """
        from apps.app_audit import context as provenance

        provenance.record_save(self, kind)

    # ------------------------------------------------------------------ #
    # Hard-delete guard (mirror of DB PROTECT)
    # ------------------------------------------------------------------ #

    def get_delete_blockers(self) -> List[str]:
        """Human labels of dependent records that must be removed first.

        Considers every reverse FK / one-to-one relation whose child FK
        ``on_delete`` is CASCADE/PROTECT (not SET_NULL / SET_DEFAULT) and that
        is not declared in ``_hard_delete_auto_relations`` or
        ``_delete_guard_ignore_relations``, for this record and every row the
        hard-delete plan would auto-collect with it. Returns ``[]`` when
        nothing blocks.
        """
        return _build_hard_delete_plan([self]).blockers

    def _dependent_relations(self):
        """Yield the reverse FK / one-to-one relations that represent dependents.

        Skipped: auto-created many-to-many join tables (removed by the
        Collector with either side) and relations the model opted out of via
        ``_hard_delete_auto_relations`` / ``_delete_guard_ignore_relations``.
        """
        for field in self._meta.get_fields():
            if not (field.is_relation and field.auto_created):
                continue
            if not (field.one_to_many or field.one_to_one):
                continue
            if self._rel_on_delete(field) in (
                models.SET_NULL,
                models.SET_DEFAULT,
                models.DO_NOTHING,
            ):
                continue
            accessor = field.get_accessor_name()
            if (
                accessor in self._hard_delete_auto_relations
                or accessor in self._delete_guard_ignore_relations
            ):
                continue
            yield field

    @staticmethod
    def _rel_on_delete(field):
        """Resolve the child FK's ``on_delete`` from a reverse relation field."""
        fwd = getattr(field, "field", None)
        if fwd is None or getattr(fwd, "remote_field", None) is None:
            return None
        return getattr(fwd.remote_field, "on_delete", None)

    def _dependents_qs(self, field, using=None):
        """Queryset of this parent's children behind *field*."""
        child = field.related_model
        fwd = getattr(field, "field", None)
        manager = child._default_manager.using(using) if using else child._default_manager
        if fwd is None:
            return manager.none()
        return manager.filter(**{fwd.name: self})

    def _hard_delete_plan(self, using=None):
        """Side-effect-free deletion plan for this record (see module helper)."""
        return _build_hard_delete_plan([self], using=using)

    def deletion_preview(self):
        """Serialisable preview of :meth:`delete` — identical to execution.

        Returns blockers, every business row that would be deleted (label,
        pk, repr), per-model counts, M2M link rows removed, counter cleanup
        count and file paths removed on commit. Writes nothing.
        """
        plan = self._hard_delete_plan()
        counts: typing.Dict[str, int] = {}
        rows = []
        for obj in plan.deletion_set:
            label = obj._meta.label_lower
            counts[label] = counts.get(label, 0) + 1
            try:
                rep = str(obj)
            except Exception:
                rep = ""
            rows.append({"label": label, "pk": str(obj.pk), "repr": rep[:255]})
        return {
            "blockers": list(plan.blockers),
            "rows": rows,
            "counts": counts,
            "m2m_links": [{"label": label, "count": count} for label, count in plan.m2m_links],
            "counter_rows": len(plan.counter_rows),
            "files": list(plan.file_deletions),
        }

    def _hard_delete_restricted_message(self) -> str:
        """Why this model cannot be deleted directly, and what to do instead."""
        # Proxies (operation types) report their proxy name; the concrete
        # model decides (Operation proxies must hit the grace-window branch).
        model_name = (self._meta.concrete_model or type(self))._meta.model_name
        if model_name == "user":
            return _(
                "Users cannot be deleted; deactivate instead (is_active=False)."
            )
        if model_name == "operation":
            return _(
                "Operations cannot be deleted directly; reverse it instead, "
                "or use the grace-window hard_delete() from the creating officer."
            )
        if model_name == "transaction":
            return _(
                "Transactions cannot be deleted directly; reverse it, or remove "
                "it via its document's safe path."
            )
        if model_name == "product":
            return _(
                "Products cannot be deleted directly; they are removed only via "
                "their origin operation's grace-window hard_delete()."
            )
        if model_name == "operationattachment":
            return _(
                "Attachments cannot be deleted directly; remove them via their "
                "operation's grace-window hard_delete()."
            )
        if isinstance(self, ReversableModel):
            return _(
                "%(model)s cannot be deleted directly; reverse it instead."
                % {"model": self._meta.verbose_name or type(self).__name__}
            )
        return _(
            "%(model)s cannot be deleted directly; reverse it or remove it via "
            "its parent's safe path."
            % {"model": self._meta.verbose_name or type(self).__name__}
        )

    def delete(self, *args, **kwargs):
        """Guarded hard delete (master-data models only).

        Raises ``ValidationError`` naming the correct path when the model is
        not ``_hard_delete_allowed``, a ``ValidationError`` naming blockers
        when dependents outside the deletion set still reference any row in
        it, and never deletes partially: the plan, the ``hard_delete``
        SaveLog rows and the single Collector run inside one transaction.
        Accepts Django's ``using`` / ``keep_parents`` keyword arguments.
        Returns the Collector's ``(count, {label: count})`` result.
        """
        if self.pk is None:
            raise ValidationError(_("Cannot delete a record that has not been saved."))
        if not self._hard_delete_allowed:
            raise ValidationError(self._hard_delete_restricted_message())
        using = kwargs.get("using") or self._state.db
        keep_parents = kwargs.get("keep_parents", False)
        context = self._delete_log_context()
        concrete = self._meta.concrete_model or type(self)
        result = execute_guarded_hard_delete(
            [self], using=using, keep_parents=keep_parents
        )
        # Success-only central audit line (shell actor = OS user).
        import getpass

        logger.warning(
            f"Deleting {concrete.__name__} | pk={self.pk} | {context}"
        )
        audit_logger.info(
            f"{_camel_to_snake(concrete.__name__)}_deleted | "
            f"{concrete.__name__}:{self.pk} | user={getpass.getuser()} | {context}"
        )
        return result

    def _delete_log_context(self) -> str:
        """Build the flat ``key=value`` context for the central delete log.

        Includes only the attributes from ``_DELETE_LOG_CONTEXT_FIELDS`` that
        the concrete model actually exposes and that hold a value; FK targets
        are rendered through ``str()``. Never raises — a logging helper must
        not prevent the delete itself.
        """
        parts = []
        for attr in _DELETE_LOG_CONTEXT_FIELDS:
            if not hasattr(self, attr):
                continue
            try:
                value = getattr(self, attr)
            except Exception:
                continue
            if value is None or value == "" or callable(value):
                continue
            parts.append(f"{attr}={value}")
        return " | ".join(parts)


def _counter_cleanup_rows(instances, using=None):
    """Product-tag counter rows owned by any Entity/ProductTemplate in *instances*."""
    from django.contrib.contenttypes.models import ContentType

    rows = []
    seen = set()
    for obj in instances:
        label = obj._meta.label_lower
        if label == "app_entity.entity":
            qs = NumberCounter.objects.using(using).filter(
                kind=NumberCounter.Kind.PRODUCT_TAG,
                scope_content_type_id=ContentType.objects.get_for_model(
                    obj.__class__, for_concrete_model=True
                ).pk,
                scope_id=obj.pk,
            )
        elif label == "app_inventory.producttemplate":
            qs = NumberCounter.objects.using(using).filter(
                kind=NumberCounter.Kind.PRODUCT_TAG,
                scope_id_2=obj.pk,
            )
        else:
            continue
        for row in qs:
            if row.pk not in seen:
                seen.add(row.pk)
                rows.append(row)
    return rows


def _file_deletion_paths(instances):
    """Storage paths of every FileField value held by *instances*."""
    paths = []
    for obj in instances:
        for field in obj._meta.concrete_fields:
            if field.get_internal_type() != "FileField":
                continue
            value = getattr(obj, field.name, None)
            if value and getattr(value, "name", None):
                paths.append(value)
    return paths


def _m2m_link_counts(instances, using):
    """Counts of auto-created M2M through rows the Collector would remove.

    Computed directly off the through tables (``Collector.collect`` needs
    homogeneous per-model batches and raises on PROTECT dependents).
    """
    by_through: typing.Dict[str, set] = {}
    for obj in instances:
        concrete = obj._meta.concrete_model
        for field in obj._meta.get_fields():
            if not getattr(field, "many_to_many", False):
                continue
            remote = getattr(field, "remote_field", None)
            through = getattr(remote, "through", None) if remote else None
            if through is None or not through._meta.auto_created:
                continue
            fk_name = None
            for through_field in through._meta.fields:
                target = through_field.remote_field.model if through_field.is_relation else None
                if target is not None and target._meta.concrete_model is concrete:
                    fk_name = through_field.name
                    break
            if fk_name is None:
                continue
            pks = (
                through.objects.using(using)
                .filter(**{fk_name: obj})
                .values_list("pk", flat=True)
            )
            by_through.setdefault(through._meta.label_lower, set()).update(pks)
    return sorted((label, len(pks)) for label, pks in by_through.items() if pks)


def _build_hard_delete_plan(instances, using=None):
    """Build the whole-set hard-delete plan for *instances* (read-only).

    BFS-collects owned rows over each row's ``_hard_delete_auto_relations``,
    then reports external dependents of *every* row in the set as blockers
    (relations to rows inside the set do not block). Also collects product-tag
    counter cleanup rows, M2M link counts and file paths for preview/on-commit
    cleanup. Writes nothing.
    """
    using = using or DEFAULT_DB_ALIAS

    def _key(obj):
        return (obj._meta.label_lower, obj.pk)

    deletion_set: list = []
    seen: set = set()
    queue = list(instances)
    while queue:
        node = queue.pop(0)
        if node.pk is None or _key(node) in seen:
            continue
        seen.add(_key(node))
        deletion_set.append(node)
        for accessor in node._hard_delete_auto_relations:
            try:
                field = node._meta.get_field(accessor)
            except Exception:
                continue
            if not (
                field.is_relation
                and field.auto_created
                and (field.one_to_many or field.one_to_one)
            ):
                continue
            for child in list(node._dependents_qs(field, using=using)):
                if _key(child) not in seen:
                    queue.append(child)

    pks_by_label: typing.Dict[str, set] = {}
    for obj in deletion_set:
        pks_by_label.setdefault(obj._meta.label_lower, set()).add(obj.pk)

    live_by_model: typing.Dict[typing.Any, typing.Set[int]] = {}
    for node in deletion_set:
        for field in node._dependent_relations():
            child = field.related_model
            internal = pks_by_label.get(child._meta.label_lower, set())
            pks = set(node._dependents_qs(field, using=using).values_list("pk", flat=True))
            pks.difference_update(internal)
            if pks:
                live_by_model.setdefault(child, set()).update(pks)
        # Forward one-to-one fields (e.g. ``Entity.user``) have their reverse
        # accessor on the target model, so the reverse-relation scan above
        # never sees them; query the other side explicitly so such dependents
        # are named blockers instead of a late Collector refusal.
        for field in node._meta.concrete_fields:
            if not (field.is_relation and field.one_to_one and not field.auto_created):
                continue
            child = field.related_model
            if child is node.__class__:
                continue  # self-referential O2O (reversal_of) — handled elsewhere
            accessor = field.remote_field.get_accessor_name()
            pks = set(
                child._default_manager.using(using)
                .filter(**{accessor: node})
                .values_list("pk", flat=True)
            )
            if pks:
                live_by_model.setdefault(child, set()).update(pks)

    blockers = []
    for child in sorted(live_by_model, key=lambda m: m._meta.label_lower):
        count = len(live_by_model[child])
        label = (
            child._meta.verbose_name if count == 1 else child._meta.verbose_name_plural
        )
        blockers.append(f"{count} {label}")

    counter_rows = _counter_cleanup_rows(deletion_set, using=using)
    return _HardDeletePlan(
        blockers=blockers,
        deletion_set=deletion_set,
        counter_rows=counter_rows,
        # Collector.collect() raises ProtectedError on blocked sets; link
        # counts only matter for a delete that will actually run.
        m2m_links=(
            [] if blockers else _m2m_link_counts(deletion_set + counter_rows, using)
        ),
        file_deletions=_file_deletion_paths(deletion_set),
    )


def record_hard_delete_rows(instances, *, actor=None, using=None):
    """Write one ``hard_delete`` SaveLog row per business row in *instances*.

    Unconditional (even when tracking is disabled) and fail-loud: callers run
    this inside the delete transaction after every guard passes, so a failure
    rolls the whole delete back. Records the pre-delete shape under the
    concrete model label, reusing the request trace when one exists.
    """
    from apps.app_audit import context as provenance

    for instance in instances:
        provenance.record_hard_delete(instance, actor=actor, using=using)


def execute_guarded_hard_delete(instances, using=None, keep_parents=False, *, actor=None):
    """Execute a whole-set guarded hard delete; returns the Collector result.

    Restricted models raise ``ValidationError`` naming the correct path (the
    first restricted instance wins, nothing is deleted); blockers anywhere in
    the set refuse the whole delete. SaveLog write failures and PROTECT
    backstops surface as ``ValidationError`` after rollback.
    """
    from django.db.models.deletion import Collector, ProtectedError
    from django.db import DEFAULT_DB_ALIAS, IntegrityError

    instances = [obj for obj in instances if obj.pk is not None]
    if not instances:
        return (0, {})
    using = using or instances[0]._state.db or DEFAULT_DB_ALIAS
    for obj in instances:
        if not getattr(obj, "_hard_delete_allowed", False):
            raise ValidationError(obj._hard_delete_restricted_message())

    with db_transaction.atomic(using=using):
        plan = _build_hard_delete_plan(instances, using=using)
        if plan.blockers:
            root = instances[0]
            raise ValidationError(
                _(
                    "%(model)s cannot be deleted because the following records "
                    "still reference it; delete (or reverse) them first: "
                    "%(dependents)s."
                )
                % {
                    "model": root._meta.verbose_name or type(root).__name__,
                    "dependents": ", ".join(plan.blockers),
                },
                code="delete_blocked",
            )
        try:
            record_hard_delete_rows(plan.deletion_set, actor=actor, using=using)
        except Exception as exc:
            raise ValidationError(
                _("Audit write failed; nothing was deleted.")
            ) from exc
        # Collector.collect() needs homogeneous per-model batches: delete
        # leaf-up (reverse BFS discovery order), one model group at a time,
        # inside this same atomic block (all-or-nothing).
        groups: typing.Dict[str, list] = {}
        for obj in plan.deletion_set:
            groups.setdefault(obj._meta.label_lower, []).append(obj)
        total = 0
        per_model: typing.Dict[str, int] = {}
        try:
            for objs in reversed(list(groups.values())):
                collector = Collector(using=using)
                collector.collect(objs, keep_parents=keep_parents)
                count, label_counts = collector.delete()
                total += count
                for label, n in label_counts.items():
                    per_model[label] = per_model.get(label, 0) + n
            if plan.counter_rows:
                collector = Collector(using=using)
                collector.collect(plan.counter_rows, keep_parents=keep_parents)
                count, label_counts = collector.delete()
                total += count
                for label, n in label_counts.items():
                    per_model[label] = per_model.get(label, 0) + n
        except (ProtectedError, IntegrityError) as exc:
            raise ValidationError(
                _(
                    "Cannot delete: protected dependents still reference the "
                    "record(s) to be deleted."
                )
            ) from exc
        result = (total, per_model)
        for file_value in plan.file_deletions:
            def _delete_file(value=file_value):
                try:
                    value.storage.delete(value.name)
                except Exception:
                    logger.warning(
                        "Failed to delete file after hard delete | file=%s",
                        getattr(value, "name", ""),
                    )

            db_transaction.on_commit(_delete_file, using=using)
        return result


class ReversableModel(HasRelatedTransactions, BaseModel):
    """Abstract base for records that an officer can reverse.

    Ties the record to its counterpart through ``reversal_of`` / ``reversed_by``
    and provides the reversal guards plus the generic ``reverse()`` that creates
    a mirror record and reverses its related transactions.
    """

    reversal_of = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reversed_by",
        verbose_name=_("reversal of"),
    )

    @property
    def is_reversed(self) -> bool:
        """True when this record already has a reversal counter-document."""
        return getattr(self, "reversed_by", None) is not None

    @property
    def is_reversal(self) -> bool:
        """True when this record is itself a reversal counter-document."""
        return getattr(self, "reversal_of", None) is not None

    def _get_issuance_transaction_type(self):
        """returns the issuance transaction type."""
        return getattr(self, "_issuance_transaction_type", None)

    def _get_payment_transaction_type(self):
        """returns the payment transaction type."""
        return getattr(self, "_payment_transaction_type", None)

    def _validate_requires_not_reversed(self):
        """Raise if this record has already been reversed."""
        if self.is_reversed:
            raise ValidationError(
                _("This invoice is reversed by %(reversed_by)s.")
                % {"reversed_by": self.reversed_by}
            )

    def _validate_requires_not_reversal(self):
        """Raise if this record is itself a reversal counter-document."""
        if self.is_reversal:
            raise ValidationError(_("This invoice is a reversal."))

    def _validate_can_be_reversed(self):
        """Raise unless this record may be reversed (not a reversal, not reversed)."""
        if self.reversal_of is not None:
            raise ValidationError(
                _(
                    "You can't reverse this record as it is a reversal of %(reversal_of)s."
                )
                % {"reversal_of": self.reversal_of}
            )

        if getattr(self, "reversed_by", None) is not None:
            # TODO: correct the error msg
            raise ValidationError(_("The transaction is already reversed."))

    def _get_reverse_kwargs(self, **overwrite):
        """Build the field kwargs for a mirror record, honouring ``_reverse_*`` hooks."""
        fields = self._meta.concrete_fields
        kwargs = {}

        for field in fields:
            if field.primary_key:
                continue
            name = field.name

            # Timestamps are per-record: a reversal is a new record and must
            # get its own created_at / updated_at. The former auto_now flags
            # used to mask this clone; the fields are plain now, so the skip
            # is required.
            if name in {"created_at", "updated_at"}:
                continue

            if name in overwrite:
                kwargs[name] = overwrite[name]
            elif getattr(self, f"_reverse_{name}", None) is not None:
                kwargs[name] = getattr(self, f"_reverse_{name}")()
            else:
                kwargs[name] = getattr(self, name, None)
        kwargs["reversal_of"] = self
        kwargs["pk"] = None
        return kwargs

    def _requires_transaction_reversal(self, all_txs: models.QuerySet) -> bool:
        """True when active explicit transactions still block the reversal."""
        # All transactions that are reversable and
        # should be explicity reversed
        # by the user before reversing thier document.
        # Only *active* explicit transactions block reversal: a transaction that
        # has already been reversed (its counter-transaction exists) or a
        # reversal (mirror) transaction itself no longer needs reversing, so
        # they must not block the document reversal.
        explicit_reversing_transactions = (
            all_txs.filter(type__in=self._reversable_transaction_types)
            .exclude(type__in=self._implicit_reversable_transaction_types)
            .filter(active_records_q())
        )

        if explicit_reversing_transactions.count() > 0:
            return True

        return False

    @property
    def _reversable_transaction_types(self) -> List["TransactionType"]:
        """returns a list of transaction types that should be reversed
        during the reverse process of this document.
        Default all payment transactions of this document are reversable
        """
        payment = self._get_payment_transaction_type()
        if payment:
            return [payment]
        return []

    @property
    def _implicit_reversable_transaction_types(self) -> List["TransactionType"]:
        """returns a list of transaction that can be implicity reversed during this object
        reversal. Any transaction not listed here, should be explicity reversed by the user.
        Default: The user should reverse all transactions explicity.
        """
        return []

    def reverse(self, officer, date=None, reason=None):
        """Reverse this record: guards, mirrors it and reverses its transactions.

        Validates that no explicit transactions or adjustments remain active,
        reverses the reversible ones, then clones the record linked via
        ``reversal_of``.
        """
        self._validate_can_be_reversed()
        date = date or timezone.now()
        original_date = getattr(self, "date", None)
        if original_date is not None:
            from apps.app_base.dates import as_business_date

            if as_business_date(date) < as_business_date(original_date):
                raise ValidationError(
                    _("The reversal date cannot be before the original date.")
                )
        # Identify related transactions (payments/collections/transactions)
        all_txs = self.get_all_transactions()
        if self._requires_transaction_reversal(all_txs):
            raise ValidationError(
                _(
                    "You can't reverse this object as it has non-reversed transactions. "
                    "To continue, you should manually reverse all the related transactions."
                )
            )

        if hasattr(self, "adjustments"):
            adjs = self.adjustments.filter(  # type: ignore
                reversed_by__isnull=True,
            ).all()
            if len(adjs) > 0:
                raise ValidationError(
                    _(
                        "You can't reverse this object as it has non-reversed adjustments. To continue, you should manually reverse all of them."
                    )
                )
        from apps.app_audit import context as provenance
        from apps.app_audit import reasons

        with provenance.derived(reasons.ROLE_REVERSAL, reasons.REASON_REVERSAL):
            for tx in all_txs.filter(
                type__in=self._reversable_transaction_types
            ).all():
                if not tx.is_reversal and not tx.is_reversed:
                    tx._reverse_from_document(
                        officer=officer,
                        reason=reason or "",
                        date=date,
                    )
            kwargs = self._get_reverse_kwargs(
                officer=officer,
                date=date or timezone.now(),
                description=reason
                or _("reversal of %(model)s (%(pk)s)")
                % {"model": self.__class__.__name__, "pk": self.pk},
            )
            # We clone the object and link it back via reversal_of
            with db_transaction.atomic():
                reversal_record = self.__class__(**kwargs)
                reversal_record.save()
                self.reversed_by = reversal_record
                return reversal_record

    def save(self, *args, **kwargs) -> None:
        return super().save(*args, **kwargs)

    class Meta:
        abstract = True


# -----------------------------
# User
# -----------------------------
class SafeUserManager(UserManager):
    """User manager keeping the project's ``SafeQuerySet`` bulk-write guards.

    ``UserManager`` methods (``create_user``, ``create_superuser``,
    ``get_by_natural_key``) are preserved; only the queryset type carries the
    guards, so user rows cannot be changed through unvalidated bulk writes.
    Deactivated users (``is_active=False``) cannot authenticate — Django
    already enforces that; users are never deleted.
    """

    def get_queryset(self):
        return SafeQuerySet(self.model, using=self._db)


# Historical migrations serialize the user manager by this path; keep the
# alias so old migration files still load (state rendering only).
ActiveUserManager = SafeUserManager


class User(AbstractUser, BaseModel):
    """Custom user model: ``AbstractUser`` plus the ``BaseModel`` machinery.

    - ``objects`` is the default manager with the ``SafeQuerySet`` guards.
    - ``save()`` runs ``full_clean()``, stamps ``created_at``/``updated_at``
      and journals the write like every other record.
    - Users are never deleted (``_hard_delete_allowed`` stays ``False``);
      deactivate with ``is_active=False`` instead.
    """

    objects = SafeUserManager()

    @property
    def can_write(self) -> bool:
        """Whether this account may change ledger data.

        Staff users are the operators (officers) of the system; every other
        authenticated account is read-only. The UI uses this to hide write
        controls and :class:`farm.middlewares.ReadOnlyMiddleware` enforces it
        on every unsafe HTTP method.
        """
        return bool(self.is_staff)

    @property
    def is_read_only(self) -> bool:
        """True for an authenticated account limited to read-only access."""
        return not self.can_write

    class Meta:
        db_table = "app_base_user"
        verbose_name = _("user")
        verbose_name_plural = _("users")


# -----------------------------
# Persistent batch/tag counters
# -----------------------------
class NumberCounter(models.Model):
    """Persistent next-value counter for one batch/tag scope.

    Deliberately a plain ``Model`` (not ``BaseModel``): allocation must not
    journal a SaveLog or run ``full_clean`` per number. Scopes are generic
    (content type + ids, no FK to the scope document — the documented
    exception to the PROTECT convention) because scopes span models and a
    counter must outlive the rows it counted. ``scope_id_2`` is non-null with
    sentinel ``0`` so the unique constraint enforces on SQLite. Counter rows
    are internal cleanup rows: excluded from replay bundles and ``compare``,
    but included in the backup ``fingerprint`` (persistent state), and deleted
    with their scope document — never journaled as hard-delete SaveLog rows.
    Allocation lives in :mod:`apps.app_base.counters`.
    """

    class Kind(models.TextChoices):
        TRANSACTION_BATCH = "transaction_batch", _("Transaction batch")
        ADJUSTMENT_BATCH = "adjustment_batch", _("Adjustment batch")
        ITEM_ADJUSTMENT_LINE_BATCH = "item_adjustment_line_batch", _("Item adjustment line batch")
        INVOICE_ITEM_BATCH = "invoice_item_batch", _("Invoice item batch")
        MOVEMENT_GROUP = "movement_group", _("Movement group")
        CAPITAL_VALUATION_BATCH = "capital_valuation_batch", _("Capital valuation batch")
        EXPENSE_LINE_BATCH = "expense_line_batch", _("Expense line batch")
        PRODUCT_TAG = "product_tag", _("Product tag")

    scope_content_type = models.ForeignKey(
        "contenttypes.ContentType",
        on_delete=models.PROTECT,
        related_name="number_counters",
        verbose_name=_("scope content type"),
    )
    scope_id = models.BigIntegerField(_("scope id"))
    scope_id_2 = models.BigIntegerField(_("scope id 2"), default=0)
    kind = models.CharField(_("kind"), max_length=40, choices=Kind.choices)
    next_value = models.PositiveBigIntegerField(_("next value"), default=1)

    class Meta:
        verbose_name = _("number counter")
        verbose_name_plural = _("number counters")
        constraints = [
            models.UniqueConstraint(
                fields=["scope_content_type", "scope_id", "scope_id_2", "kind"],
                name="unique_number_counter_scope",
            )
        ]

    def __str__(self):
        return f"{self.kind} scope={self.scope_content_type_id}:{self.scope_id}/{self.scope_id_2} next={self.next_value}"
