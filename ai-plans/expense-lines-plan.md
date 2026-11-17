# Expense Line Items — Plan & Implementation Notes

## Goal

Allow related, low-amount expenses to be recorded in one view and shown as one
row: one **Expense** operation created from **N line items**, mirroring the
Sale/Purchase item UX but without any inventory machinery.

## Decisions (with user)

- No new `ExpenseGroup` operation type — extend `Expense` with line items.
- Per-line category (operation-level `has_category` dropped).
- Lines mandatory at the form/view level (≥1 line; model-level saves without
  lines stay allowed for tests/admin — backward compatible).
- Payments/adjustments/reversals stay operation-level (one obligation).

## Design

- `ExpenseLine` model (`apps/app_operation/models/expense_line.py`): operation
  (PROTECT) / description / category (PROTECT, required) / amount; `operation`
  + `amount` immutable via `ImmutableMixin`; positivity via `AmountCleanMixin`
  (with a `None` guard in `clean()` so invalid form input cannot hit the
  mixin's `amount <= 0` comparison).
- `ExpenseOperation`: `has_category = False`; `create()` override wraps
  `super().create()` + line saving in one atomic block; `_save_lines()` binds
  `ExpenseLineFormSet`, requires ≥1 line, asserts `Σ lines == op.amount`, then
  saves each line against the operation.
- `ExpenseLineForm` / `ExpenseLineFormSet` (`apps/app_operation/forms.py`):
  description / category (project-scoped queryset) / amount; `can_delete`,
  `extra=1`; custom `BaseExpenseLineFormSet` forwards the `project` kwarg to
  each row.
- `ExpenseCreateView(OperationCreateView)` (`views/create_operation/`):
  `_make_formset` → lines formset (prefix `lines`), `_compute_amount` → sum of
  non-deleted lines, `_validate_formset` adds the ≥1-line guard,
  `_build_context` sets `is_expense_lines`. Base view got a `_compute_amount`
  method (delegates to the module-level helper) and a configurable
  `formset_error_message`.
- URL `/<pk>/expense/create` (`expense_create_view`) registered **above** the
  generic `/<op_type>/create` pattern; the "New → Expense" list link points at
  it.
- Templates: new `snippets/create-form/expense_lines.html` (rows + add/remove +
  live grand total, writes the read-only `#id_total_amount`);
  `generic_form.html` branches between expense-lines and invoice-formset
  includes; `total-amount.html` treats expense-lines like `has_invoice`
  (read-only); detail page gets `snippets/detail/expense_lines.html`.
- `OperationDetailView` fetches `expense_lines` (select_related category) when
  `operation_type == EXPENSE`.
- `Operation.hard_delete()` batches now include `expense_lines` (leaf-up,
  before the operation itself).

## Docs / release

- `docs/operations/op_8_expense.md` → contract v3: flags (`has_category=False`),
  new VC13/VC13a–d + SC10/SC13–15 branches, §5.5 line immutability, §8 view
  contract, §9/§10 catalogs.
- `CHANGES.md` entry (2026-11-17), `VERSION` 1.12.0 → 1.13.0.
- Migration `apps/app_operation/migrations/0014_expenseline.py`.

## Verification

- `manage.py check` clean; `apps` test suite (excluding Selenium `ui_tests`):
  1689 tests OK (`--parallel=10`).

## Implemented notes (after execution)

- `RelatedObjectDoesNotExist: Operation has no destination.` surfaces when no
  World entity exists — pre-existing generic-create behaviour, not introduced
  by this feature (view tests seed a World entity).
- Line form amounts intentionally have **no** `min_value` at the form level so
  zero/negative values flow into the model's `AmountCleanMixin` (a form-level
  rejection leaves `cleaned_data` unset, which crashes the mixin's comparison
  against `None`).

## Post-release fix (2026-11-17): create form pre-filled with old lines

- **Root cause:** `ExpenseCreateView._make_formset()` built the model formset
  without a `queryset`. `modelformset_factory` defaults to
  `ExpenseLine.objects.all()`, and `BaseModelFormSet.initial_form_count()`
  returns `len(self.get_queryset())` for *unbound* formsets — so every existing
  `ExpenseLine` (with its pk) was rendered as an "initial" row on the create
  page. On revisit (e.g. browser Back) the server re-rendered those rows, which
  looked like the browser "restoring" the previous submission; a submit then
  failed with `id: This field is required.` or the immutability guard.
- **Fix:** pass `queryset=ExpenseLine.objects.none()` (same pattern as the
  inventory movement formset); keep `normalize_expense_lines_data()` as a guard
  that forces `lines-INITIAL_FORMS = 0`, and keep `line.pk = None` so a crafted
  line id can never re-attach an existing line.
- Also fixed while diagnosing: row cloning used a broken `\d` regex (a JS
  string literal parses `'\d'` as `'d'`) and the grand total `parseFloat`d
  masked amounts — now reads through `AmountInput`.
- Regression test: `test_get_renders_no_existing_lines_as_initial_rows`.
- Browser-verified (Selenium): create 3 lines → Back → blank 1-row form →
  submit again succeeds.
