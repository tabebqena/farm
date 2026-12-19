# Model Conventions — guarded hard delete & `on_delete=PROTECT`

This document explains the project's model conventions around deletion. It is
the canonical reference for the mandatory rule stated in
[`AGENTS.md`](../../AGENTS.md): **every new relationship must use
`on_delete=models.PROTECT`**.

---

> **No admin delete.** Deletion is banned in Django admin for every model
> (`has_delete_permission=False`, enforced by a system check). The only ways a
> row is removed are: reversal (UI), the grace-window `Operation.hard_delete`
> Undo confirm page (creating officer, within window), and the guarded code-path
> `BaseModel.delete()` in a shell session for master-data models that opt in
> with `_hard_delete_allowed`. The project UI must not expose any other delete
> control. `User` is never deleted — deactivate with `is_active=False`.

## 1. Why hard delete is guarded

Every record inherits from [`BaseModel`](../../apps/app_base/models.py). There
is no soft-delete column any more (`deleted_at` was removed; production had
zero tombstones ever):

- [`BaseModel.delete()`](../../apps/app_base/models.py) **physically removes**
  the row through Django's deletion `Collector`, but only for models with
  `_hard_delete_allowed = True` (master data). Every other model raises a
  `ValidationError` naming the correct path (reversal, grace Undo, parent
  collection, deactivation).
- Every physical deletion writes one `SaveLog` row per business row with
  `kind=hard_delete` and the row's pre-delete JSON shape, inside the same
  transaction — the audit trail survives the row.
- [`BaseModel.save()`](../../apps/app_base/models.py) runs `full_clean()` on
  every save.
- `objects` is the only project manager and sees every row. Bulk writes are
  restricted by [`SafeQuerySet`](../../apps/app_base/managers.py) — bulk
  `update`/`bulk_create` are blocked, and queryset `delete()` plans the whole
  selected set through the guarded path in one atomic block.
- Batch numbers and product tags come from persistent
  [`NumberCounter`](../../apps/app_base/models.py) scopes (see §6), so numbers
  are never reused after a hard delete.

`on_delete` declarations now have real teeth for hard deletes: the Collector
fires for M2M through-rows, and `PROTECT` is the backstop that refuses a delete
whose dependents were not collected. No `CASCADE`/`SET_NULL` FKs exist in
runtime models (verified), so nothing cascades silently.

---

## 2. The rule (mandatory)

> Every new relationship — `models.ForeignKey`, `models.OneToOneField`, and the
> `models.ForeignKey` fields of any many-to-many `through` model — **MUST**
> declare `on_delete=models.PROTECT`.

> Do **NOT** use `on_delete=models.CASCADE`, `SET_NULL`, or `SET_DEFAULT` in
> new code.

> `null=True` stays allowed for optional relationships. **Optionality is
> expressed by nullability, never by `SET_NULL`.**

### Good

```python
entity = models.ForeignKey(
    "Entity",
    on_delete=models.PROTECT,   # required
    related_name="invoices",
)

# Optional relationship: still PROTECT; nullability expresses "not set".
officer = models.ForeignKey(
    User,
    on_delete=models.PROTECT,   # required
    null=True,
    blank=True,
)
```

### Bad

```python
entity = models.ForeignKey("Entity", on_delete=models.CASCADE, ...)  # silent cascade
officer = models.ForeignKey(User, on_delete=models.SET_NULL, ...)    # silent null-out
```

---

## 3. Why `PROTECT`

1. **Dependents stay visible and protected.** A parent with dependents outside
   its deletion set is refused with a `ValidationError` naming what to delete
   (or reverse) first; the DB `PROTECT` backstop catches anything the guard
   missed. Children are never silently swept away.

2. **Uniform, predictable semantics.** Every FK behaves the same way — there is
   no split between "owned children that vanish" (cascade) and "optional links
   that disappear" (set null) outside the explicitly declared auto-collect
   relations (§5).

3. **Leaf-up deletion.** To delete a parent you first delete (where allowed) or
   reverse its dependents, one level at a time. This is the intended, audited
   workflow and mirrors the DB `PROTECT` semantics the schema declares
   everywhere.

---

## 4. How deletion actually works

To remove a record:

1. Check `obj.deletion_preview()` — it lists every row that would be deleted
   (business rows, M2M links, counter cleanups, files) plus blockers.
2. Remove or reverse blockers first, deepest first (financial records are
   reversed, never deleted).
3. Call `obj.delete()` from a shell/code path — master-data models only. There
   is no undo: the `hard_delete` SaveLog rows and backups are the recovery
   story.

Do not write code that relies on cascade-removal or null-out side effects: they
do not exist in this schema. If a workflow genuinely needs to "detach" an
optional link, set the field to `None` and `save()` explicitly in the
view/model logic — that is an application decision, not an `on_delete`
decision.

---

## 5. The hard-delete guard (parent with children)

[`BaseModel.delete()`](../../apps/app_base/models.py) refuses to delete a parent
while dependents **outside the deletion set** still reference it — reverse FK /
one-to-one relations whose `on_delete` is not `SET_NULL`/`SET_DEFAULT`. It
raises a `ValidationError` (`code="delete_blocked"`) that lists, per dependent
type, what to delete (or reverse) first. [`get_delete_blockers()`](../../apps/app_base/models.py)
exposes the same list, evaluated for the root **and** every auto-collected
child. The whole delete runs in one transaction, so a failed delete leaves no
partial deletes (and no SaveLog rows) behind.

Each model may opt relations out of the guard and **auto-collect** them
instead. This is how circular references are broken, so two models that point
at each other do not deadlock the guard (the owning side declares the cascade):

- `_hard_delete_auto_relations` — tuple of reverse-relation (accessor) names
  whose rows are hard-deleted automatically with the record. Those relations
  never block.
- `_delete_guard_ignore_relations` — tuple of reverse-relation names to ignore
  entirely (neither block nor auto-delete). Reserved for references the caller
  intentionally leaves behind.

Example — `Entity` auto-collects its owned light rows (contacts, stakeholder /
membership links, category relations, notes) while its financial history
(products, operations, transactions, files) still blocks:

```python
class Entity(BaseModel):
    _hard_delete_allowed = True
    _hard_delete_auto_relations = (
        "contacts",
        "stakeholders",
        "memberships",
        "financial_categories_entities_relations",
        "notes",
    )
```

GenericForeignKey children (an `Operation`'s ledger `Transaction`s) have no
reverse FK for the guard to discover; they are collected only by
`Operation.hard_delete`'s explicit plan.

### 5.1 Django admin

Admin delete is banned outright: [`NoDeleteModelAdminMixin`](../../apps/app_base/admin_guard.py)
returns `has_delete_permission() → False` on every `ModelAdmin` and inline, and
a system check fails the build if any registered admin/inline allows deletion.
There is no admin delete page and no safe-collect admin UI — deletion is a
deliberate code-path action with a preview.

---

## 6. Persistent counters & generic scopes

[`NumberCounter`](../../apps/app_base/models.py) is the documented exception to
the FK-to-scope pattern: scopes are generic (content type + id(s), no FK to the
scope document, by design) because a counter must outlive the rows it counted
and scopes span many models. `scope_id_2` is a non-null sentinel (`0`) so the
unique constraint enforces on SQLite. Counter rows are internal cleanup rows —
excluded from replay bundles and `compare`, included in the backup
`fingerprint`, deleted with their scope document, and never journaled as
hard-delete SaveLog rows. Product tags use `(Entity content type, entity pk,
template pk)`; operation-scope counters die with the operation in the grace
plan.

`Product.origin_operation` is a normal `PROTECT` FK (null = origin unknown):
grace hard-delete collects origin products before the operation, so it never
blocks a legitimate Undo.

---

## 7. Exceptions

None by default. Legacy or unchanged schema fields that already use
`CASCADE`/`SET_NULL` are left as-is. The `NumberCounter` generic scope (above)
is the one deliberate structural exception. Any genuinely justified deviation
in **new** code must be discussed with the maintainer and accompanied by an
explicit rationale before it is merged.
