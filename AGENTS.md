# AGENT INSTRUCTIONS FOR THE FARM PROJECT

## Project overview
- Django 6 project `farm`: a financial management platform for a livestock farm
  business. Domain flow: **Entities** (people/projects/vendors/clients) run
  **Operations** (business events) that generate **Transactions** (ledger
  entries) against **Funds** (each entity's wallet), plus invoices, adjustments,
  inventory, and animals.
- All Django apps live under the `apps/` package and are registered as
  `apps.app_*`: `app_base`, `app_entity`, `app_transaction`, `app_operation`,
  `app_adjustment`, `app_inventory`, `app_animal`, `app_report`.
- Entry points: `manage.py`, `farm/settings.py`, `farm/urls.py`. URL prefixes
  (all i18n-wrapped): `/entities/`, `/transactions/`, `/inventory/`,
  `/reports/`, `/auth/`, `/admin/`; root redirects to `entity_list`.
- Release sources of truth: `VERSION` (semver) and `CHANGES.md`. Repo convention
  is to update both after an edit.
- Non-obvious layout:
  - `app_base` is the cross-cutting app: `BaseModel`/`ReversableModel`, managers,
    mixins, reversal, logging, navigation/context processors.
  - Operation "types" are **proxy models** in
    `apps/app_operation/models/proxies/*.py` (e.g. `op_loan`, `op_sale`,
    `op_purchase`), all subclassing `Operation` in
    `apps/app_operation/models/operation.py`; the type enum lives in
    `operation_type.py`. `app_operation` uses a `models/` **package** (not a
    module); most other apps use `models.py`.
  - Financial periods were removed (commit `c0ab191`); entry dates are gated by
    the per-entity entry floor (`start_date`) and the staff-set `locked_through`
    books lock. Entry-date guards are tested in
    `apps/app_operation/tests/period/test_downstream_entry_date_guards.py`.

## Model conventions (mandatory)
- Every new relationship — `models.ForeignKey`, `models.OneToOneField`, and the
  `models.ForeignKey` fields of any many-to-many `through` model — MUST declare
  `on_delete=models.PROTECT`.
- Do NOT use `on_delete=models.CASCADE`, `SET_NULL`, or `SET_DEFAULT` in new
  code. `null=True` stays allowed for optional relationships: optionality is
  expressed by nullability, never by `SET_NULL`.
- Why: `PROTECT` keeps every dependent row visible as a protected object: a
  parent cannot be deleted while dependents exist, and dependents must be
  deleted (or reversed) first, which preserves the audit trail. Hard deletes
  run through Django's deletion `Collector`, which fires for M2M through-rows;
  no `CASCADE`/`SET_NULL` FKs exist in runtime models (verified), so nothing
  cascades silently.
- Any deviation requires discussion and an explicit justification before it is
  merged (legacy/unchanged schema fields are fine as-is; this rule governs new
  code).
- Details and rationale: [`docs/guides/MODEL_CONVENTIONS.md`](docs/guides/MODEL_CONVENTIONS.md).

## Deletion policy (mandatory)
- **Admin delete is banned for ALL models** (`has_delete_permission=False`
  via `NoDeleteModelAdminMixin`, enforced by a system check over every
  registered admin and inline). There is no admin delete page, no
  `delete_selected`, and no management command for deletion.
- [`BaseModel.delete()`](apps/app_base/models.py) is a **guarded hard delete**
  available only through code paths (shell/ops) and only on master-data
  models that opt in with `_hard_delete_allowed` (`Entity`, `EntityFile`,
  `ContactInfo`, `Stakeholder`, `FinancialCategory` + relations,
  `ProductTemplate`, `Note`, `MedicalRecord`). It plans blockers and owned
  rows first (`deletion_preview()`), writes one `SaveLog` row per deleted
  business row (`kind=hard_delete`, pre-delete JSON shape) inside the same
  transaction, and deletes through a single `Collector`. Master-data
  irreversibility is accepted — preview first, shell only.
- Everything financial is **reversal-only**: `Operation` (and proxies),
  `Adjustment`, `InvoiceItemAdjustment`, `ObligationSettlement`,
  `Transaction`, `InvoiceItem`, `InventoryMovementLine`, `ExpenseLine`,
  `InvoiceItemAdjustmentLine`, `ProductCapitalValuation`, `Product`, and
  `OperationAttachment` raise from `delete()` naming the correct path.
  `User` is never deleted — deactivate with `is_active=False`.
- The project UI must NOT display a view, form, or button that calls
  `.delete()`. User-facing flows use domain actions instead: deactivation,
  status transitions, or reversal.
- **One exception — grace-window hard delete**: `Operation.hard_delete()`
  (and its `operation_hard_delete_view` "Undo" confirm page) physically
  removes a fresh operation together with its creation-batch dependents
  (ledger transactions, invoice items, movement lines, origin products,
  expense lines, attachments). It is restricted to the creating staff
  officer, within `OPERATION_DELETE_GRACE_HOURS` of creation, and it is
  rejected as soon as any later activity exists (adjustments, item
  adjustments, capital valuations, payments beyond the creation batch,
  repayments, reversal links, later activity on origin products). It deletes
  leaf-up through Django's deletion `Collector` inside one atomic block,
  with the DB-level `PROTECT` constraints as the final backstop. Do not
  extend this pattern to other models without discussion.

## Persistence quirks (will bite you)
- Every model inherits `BaseModel`, whose `save()` runs `full_clean()` on
  **every** save. Persist with individual `.save()`; construct objects with
  valid data.
- `SafeQuerySet` ([`apps/app_base/managers.py`](apps/app_base/managers.py))
  blocks queryset `.update()`, `.bulk_create()`, and (outside `DEBUG`)
  `.bulk_update()`; queryset `.delete()` plans the whole set through the
  guarded hard-delete path in one atomic block. Do not write bulk operations
  that bypass validation.
- `objects` is the only project manager (no `all_objects`); every row is
  live. Batch numbers and product tags come from persistent `NumberCounter`
  scopes — never reused after hard delete.

## Testing and verification
- Tests run through Django's runner, **not pytest** (`pytest.ini` exists but is
  not the workflow). Prefer the project venv: `.venv/bin/python manage.py ...`.
- Settings auto-optimize under `manage.py test`: in-memory sqlite for serial
  runs, RAM-backed `/dev/shm` DB for parallel runs, fast MD5 password hashing,
  reduced logging.
- Fastest commands:
  - `.venv/bin/python manage.py test <target> --parallel=10 --keepdb` (reuse test DB)
  - `.venv/bin/python manage.py test <target> --parallel=10` (run once after schema changes, then `--keepdb`)
- Focused checks: `.venv/bin/python manage.py test apps.app_operation.tests.<module>`
  and `.venv/bin/python manage.py check`.
- Coverage is configured in `.coveragerc` (`fail_under = 100`); HTML report goes
  to `htmlcov/`.
- UI tests (`ui_tests/`, Selenium + `LiveServerTestCase`) are a separate,
  **serial-only** suite: `python3 manage.py test ui_tests --keepdb` (no
  `--parallel`). Do not run them unless asked. Env: `FARM_UI_HEADFUL=1`,
  `FARM_UI_BROWSER=firefox`. Failures save screenshot + HTML to
  `test_screenshots/`.
- Capture full test output into a temporary file under `tmp/` (repo root), then
  delete the file (keep the `tmp/` directory).

## Working conventions
- Prefer small, targeted changes that match the surrounding code style.
- Keep planning/design documents in `ai-plans/`; after executing a plan, append
  what was implemented to that plan file.
- When asked to change behavior, search the specs under `docs/` first; if the
  behavior is intended, surface the spec and an impact analysis before editing.
- Avoid editing generated or environment-specific artifacts: `db.sqlite3`,
  `.coverage`, `htmlcov/`, `logs/`, `test_screenshots/`, `docs/api-docs/`,
  `.venv/`, and `*.pyc`.
- Regenerate/serve the docs site with `.venv/bin/python docs.py build`
  (or `serve`, default port 8766); index is `docs/README.md`.

- Write commits for your changes.