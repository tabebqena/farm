# Changelog

All notable changes to the **farm** project are documented in this file.

The project is a Django-based financial management platform for a livestock farm
business. It tracks money flowing between **Entities** (people, projects, vendors,
clients) through **Operations** (business events) that generate **Transactions**
(ledger entries) against **Funds** (each entity's wallet), with supporting models for
invoices, adjustments, inventory, and evaluations.

Dates follow the commit history (`git log`). The format is loosely based on
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/). The current release version
is tracked in the [`VERSION`](VERSION) file (semantic versioning).


---

## 2026-12-22 — Multi-step income statement (matched COGS) + Biological & Valuation Changes report (2.30.0)

### Changed
- **Income Statement (R5)** is now a multi-step statement on historical cost:
  Revenue → **Cost of Goods Sold** (carried cost of sold stock, matched to the
  sale period) → **Gross Profit** → **Operating Expenses** (expense issuances /
  adjustments, bad-debt write-offs and **stock consumed** at consumed date and
  carried cost) → **Operating Profit** → **Other Adjustments** (corrections) →
  **Net Profit / (Loss)**. Stock purchases are no longer expensed at purchase
  time; internal stock transfers are excluded from revenue/cost/net and shown
  as a memo section (received / sent quantity + value). Births, deaths and
  capital valuations are excluded and linked to the new report.
- **Current Profit & Loss (R5b)** now reconciles as
  *Income Statement net + Biological & Valuation Changes*, with stock values
  shown for context and the stock change marked informational.
- **Statement of Changes in Equity** retained earnings follows the new Income
  Statement net.
- **Docs & translations** updated for the new statement layout and report.

### Added
- **Biological & Valuation Changes (R15)** report
  (`/reports/<entity_pk>/biological-changes/`): births, deaths and the capital
  valuation change (new marks plus proportional release on disposal), total,
  operations drill-down links, report-hub card and navigation entry.

### Tests
- Rewritten income statement tests (multi-step buckets, COGS matching,
  consumption as operating expense, corrections, transfer memo, reversals,
  decreases); new biological & valuation changes reporting/view tests; updated
  current-result, settlement, cache, hub and equity-related assertions.

---

## 2026-12-22 — NotebookLM entity upload becomes a Sync / Full export menu (2.29.1)

### Changed
- **Entity detail NotebookLM upload** is now one **Upload to NotebookLM**
  dropdown: **Sync** uploads the delta from the latest uploaded range (or a
  base on first upload), and **Full export** uploads all records as a fresh
  base and resets the saved range. The old separate "Upload full database"
  button is removed, and **Full export** is available even before any prior
  export range exists.
- **Docs and Arabic translations** updated for the new menu labels.

---

## 2026-12-22 — DB-level audit: DB_Event, revisions, request file log; replay app removed (2.29.0)

### Changed
- **Removed `app_replay`** and the HTTP replay engine (`export_action_traces`,
  `replay_action_traces`, `verify_replay_roundtrip`, bundle/adapters/compare)
  together with the replay-only timestamp queue.
- **New `DB_Event` audit table** (`app_audit`): one row per business-model
  create / update / delete with `new_state`, `old_state` (pre-delete),
  `state_hash`, actor, request id, revision FK, derived role/reason and the
  `is_baseline` flag. Every `BaseModel.save()` and guarded hard delete writes
  it; management/shell writes are captured too.
- **`AuditRevision`** records `git_commit`, `version`, `applied_migrations` and
  per-table `sequence_high_water` (audit only). `docker/entrypoint.sh` records
  a revision automatically after `migrate`.
- **ActionTrace table removed from the write path**: successful non-auth
  requests are now written to a size-capped rotating JSONL request trace file
  (`FARM_REQUEST_TRACE_*` settings) sharing the `request_id` with DB events.
  Login/logout/password paths are excluded.
- **Legacy `ActionTrace` / `SaveLog` tables are frozen and kept read-only**
  for manual inspection of pre-cutover history; nothing writes to them.
- **New audit UI**: DB Events list/detail and Audit Revisions views
  (`/audit/events/`, `/audit/event/<pk>/`, `/audit/revisions/`).

### Added (management commands)
- `record_audit_revision` — deployment commit/version/migrations snapshot
  (idempotent).
- `snapshot_audit_baseline` — fills `DB_Event` with create events for every
  current row (baseline snapshot, `--dry-run`/`--force`).
- `replay_db_events` — replays `DB_Event` rows with preserved primary keys,
  validation bypass, delete-target hash verification and sequence reset
  (`--dry-run` default, `--apply` to write).

### Notes
- `DB_Event` is the replay source of truth from the cutover onward and is
  **never purged**.
- Media files, masked secrets and raw-SQL writes remain outside the journal.
- Old `app_replay` migration rows remain in `django_migrations`;
  `app_replay_replayrun` is dropped by `app_audit.0005`.

### Tests
- New coverage for DB_Event capture, request file log rotation/auth exclusion,
  revision recording, baseline snapshot and DB_Event replay (PK preservation,
  hash checks, sequence high-water).
- Legacy audit tests moved to the frozen tables where they still apply.


## 2026-12-22 — Original-date reversals, button-only reversal, repayment operations (2.28.0)

### Changed
- **Reversals always mirror the original date**:
  - `ReversableModel.reverse()` defaults to the original record date and
    rejects any explicitly different date with a clear validation error.
  - Reversal mirror transactions use the exact original transaction date.
  - Reversal views have no form page or date field; operation detail exposes a
    single POST **Reverse** button using the standard reason
    `"Reversed from operation detail"`.
  - Books-lock and entry-floor validation remain strict on the original date.
- **Loan / worker-advance repayments are now operations**:
  - Added `LOAN_REPAYMENT` and `WORKER_ADVANCE_REPAYMENT` operation types and
    `LoanRepaymentOperation` / `WorkerAdvanceRepaymentOperation` proxies linked
    via `Operation.parent_operation`.
  - Added non-cash issuance types `LOAN_REPAYMENT_ISSUANCE` and
    `WORKER_ADVANCE_REPAYMENT_ISSUANCE`; existing repayment cash types remain.
  - Each repayment creates an issuance + repayment transaction pair on its own
    operation/date, so repayments appear in the operation list and daily
    balances. Parent repaid/remaining/reversal derivations include child
    repayment rows.
- **Operation date edits sync creation-batch transactions**:
  `Operation.update_metadata()` re-dates the operation's `origin=AUTO`
  transactions atomically while leaving manual payments/repayments on their own
  cash dates.

### Added (management commands)
- `repair_reversal_dates`: dry-run/apply (optional `--entity-id`) aligning
  reversal documents and mirror transactions to their originals.
- `repair_operation_transaction_dates`: dry-run/apply aligning legacy
  `origin=AUTO` transactions to their operation date.
- `migrate_repayment_operations`: dry-run/apply converting legacy active
  repayment transactions into linked repayment operations; idempotent.

### Tests
- Reversal date matching/rejection, strict locked-period rejection, button-only
  reversal flow.
- Repayment operations (loan + worker advance), reversal restoring parent,
  operation list visibility/end-of-day balances, legacy migration idempotency.
- Operation date edit propagation and AUTO-date repair command.
- Arabic catalog updated and compiled for new UI strings.

### Production rollout
```bash
docker compose up -d --build
docker compose exec web python manage.py repair_reversal_dates --dry-run --entity-id 5
docker compose exec web python manage.py repair_reversal_dates --apply --entity-id 5
docker compose exec web python manage.py repair_operation_transaction_dates --dry-run --entity-id 5
docker compose exec web python manage.py repair_operation_transaction_dates --apply --entity-id 5
docker compose exec web python manage.py migrate_repayment_operations --dry-run --entity-id 5
docker compose exec web python manage.py migrate_repayment_operations --apply --entity-id 5
```

---

## 2026-12-22 — Optional reversal date on the operation reversal form (2.27.3)

### Added
- **Optional reversal date field** (`operation/reverse_form.html`,
  `OperationReverseView`): the operation reversal form now accepts a
  `reversal_date` (date input, optional). Leaving it blank keeps the current
  timestamp; selecting a day reverses the operation and its mirror
  transactions on that business date using the current Cairo wall-clock time,
  so the same-day timestamp cannot precede the original. Invalid dates and
  dates before the original operation are rejected by the form/model guard.
- Base reversal template gained a `reversal_extra_fields` block for
  per-reversal form extensions; other reversal forms are unchanged.

### Tests
- `test_views_operation_reverse.py`: optional field rendering, selected date
  applied to reversal and mirror transactions, blank date default, date before
  original rejected, malformed date rejected.

---

## 2026-12-22 — Reversal timestamp guard and legacy reversal-date repair (2.27.2)

### Fixed
- **Reversal precedence checks** (`apps/app_base/models.py`,
  `apps/app_transaction/models.py`): `ReversableModel.reverse()` and
  `Transaction._reverse_creating_mirror()` now compare full timestamps instead
  of business dates, rejecting same-day reversals dated before the original
  record (for example Cairo midnight before a 03:00 original).
- **Legacy reversal dates**: added the `repair_reversal_dates` management
  command (dry-run by default, `--apply` to write, optional `--entity-id`).
  It aligns reversal documents that predate their originals and moves mirror
  transactions onto `max(reversal_document.date, original_transaction.date)`
  inside one atomic block, restoring the affected end-of-day balances.

### Tests
- Same-day earlier reversal timestamp rejection at document and transaction
  level.
- `test_repair_reversal_dates.py`: dry-run report/no writes and `--apply`
  repairing a legacy corrupted reversal, including restored day balances.

---

## 2026-12-22 — Reversal dates drive end-of-day balances; reversals cannot predate originals (2.27.1)

### Fixed
- **Reversal mirror dates** (`apps/app_base/models.py`, `ReversableModel.reverse`):
  document reversals now forward their reversal `date` and `reason` to mirror
  transactions. Previously the mirror always used `timezone.now()`, so a
  backdated reversal operation landed on today's transactions and miscalculated
  the operation list's end-of-day balances for the reversal date and today.
  List end-of-day balances remain full-ledger (`balance_at` semantics),
  independent of the `show_reversed` checkbox.

### Added
- **No premature reversals**: `ReversableModel.reverse()` rejects a reversal
  dated before its original record, and `Transaction._reverse_creating_mirror()`
  rejects a mirror dated before its original transaction (`ValidationError`).
  Same-day and later-date reversals remain allowed.

### Tests
- `BalancesByDateTest`: backdated reversal mirror lands on the reversal date,
  preserves pre-reversal days, and rejects a reversal before the original.
- `OperationListViewTest`: end-of-day balances with reversed/reversal rows are
  identical with and without `show_reversed=1`.
- `TransactionReversalTests`: custom-date reversal and pre-original-date
  rejection.

---

## 2026-12-22 — Lazy balance-history modal on the entity operation list (2.27.0)

### Added
- **Balance history button and modal** on the entity operation list
  (`operation_list.html`), shown for entities whose fund balance is surfaced
  (`shows_balance`). Clicking "History" opens an XL modal and fetches the chart
  on demand from `entity_balance_history_fragment`
  (`/<entity>/balance-history/`); the list page itself runs no history query.
- **Chart fragment endpoint** (`EntityBalanceHistoryFragmentView`) loads the
  entity's history with `load_balance_history()`, builds SVG geometry with
  `build_balance_chart()` and renders a modal-content fragment: current
  balance, date range, responsive step-line SVG with labelled axes, grid,
  optional zero line and point tooltips when there are at most 150 points.
  Empty histories show a "No balance activity yet" state; the footer links to
  Payment Transactions.
- **Lazy modal script** (`static/js/operation-balance-history-modal.js`),
  modelled on the existing items modal, with spinner reset, loading state and
  error fallback. The SVG geometry now exposes label anchor coordinates
  (`y_label_x`, `x_label_y`) for template rendering.

### Tests
- Added `apps/app_operation/tests/views/test_views_entity_balance_history.py`:
  list button without a history query, hidden button for external entities,
  fragment SVG rendering and reconciliation with `entity.balance`,
  empty-state rendering and unknown-entity 404.

---

## 2026-12-22 — Entity balance-history series and SVG chart geometry (2.26.0)

### Added
- **Balance-history module** (`apps/app_transaction/balance_history.py`):
  `load_balance_history()` loads an entity's cash-movement transactions in one
  query, groups signed movements by Cairo business date, and returns opening,
  closing and per-day cumulative balance points. It follows
  `Entity.balance_at()` semantics (payment types only, reversals on their own
  dates, transactions after the end date excluded), so the closing balance
  reconciles with `balance_at()` at the range end.
- **Pure SVG geometry builder** (`build_balance_chart()`): converts a balance
  history into a true-time-axis, step-after line path with positioned movement
  points, x/y axis ticks and an optional zero line. Callers supply formatting
  and markup; no template or view changes are included.

### Tests
- Added `apps/app_transaction/tests_balance_history.py` covering one-query
  loading, same-day grouping, opening balances for a range, future-date
  exclusion, reversals, Cairo business-date boundaries, empty/invalid ranges
  and reconciliation of the final point with `balance_at()`.
- Added geometry coverage for step paths, point/axis placement, zero lines,
  single-day flat histories and invalid dimensions.

---

## 2026-12-21 — Operation lists hide reversed/reversal rows by default (2.25.6)

### Changed
- **Operation list default filtering** (`apps/app_operation/filtering.py`):
  the entity history and global `/operations/` lists now show only active
  operations by default — an original with `reversed_by` and its
  `reversal_of` counter-document are excluded using the shared
  `active_records_q()` predicate.
- **Filter form toggle**: a "Show reversed and reversal operations" switch
  (`show_reversed=1`) restores the void rows on both lists and on exports;
  type badges and counterparty choices are derived from the visible active
  rows unless the switch is on.
- **Exports follow the same default** (CSV/PDF/Markdown) and record the
  `Show reversed/reversal` flag in their metadata block. Docs updated in
  `docs/features/operation_export.md`.

### Tests
- Added list-view coverage for default hiding and `show_reversed=1` on both
  entity and global lists, parser tests for the new flag, and updated export
  tests to assert the active-only default plus opt-in status rows.

---

## 2026-12-21 — Consolidated shared test fixtures (2.25.5)

### Changed
- **Operation test helpers** (`apps/app_operation/tests/helpers.py`): centralized
  repeated fixtures (`make_officer`, project/client/vendor builders, stakeholder
  links, fund seeding, purchase/sale/expense operation builders, wizard client
  helpers) and migrated the operation test modules to import them instead of
  redeclaring identical helper functions.
- **Adjustment test helpers** (`apps/app_adjustment/tests/adjustment_helpers.py`):
  centralized the shared adjustment fixtures and a canonical
  `AdjustmentTestBase` world; the six adjustment test modules now share these
  fixtures/setup instead of copy-pasting ~150-line preambles.
- **Inventory stock test helpers** (`apps/app_inventory/tests/helpers.py`):
  shared `make_moved_product()` and `transfer_stock()` builders used by stock,
  consumption, death, transfer and inventory-view tests.
- **Common test worlds** in operation tests: sale, expense and purchase test
  suites use shared setup helpers (`setup_sale_world`, `setup_expense_world`,
  `setup_purchase_world`) instead of repeated per-file setup blocks.
- Left smaller local/assertion-level duplication in place intentionally to keep
  tests explicit and readable.

---

## 2026-12-21 — Deduplicated shared form, model and view helpers (2.25.4)

### Changed
- **Shared form factories** (`apps/app_base/form_fields.py`): standard amount
  widget/field, date field and optional description helpers replace repeated
  DecimalField/NumberInput blocks across operation, adjustment, settlement and
  inventory forms. Purchase/sale wizard step 2/3 and item forms now share base
  classes/field factories.
- **Shared model field factories** (`apps/app_base/model_fields.py`): batch
  number, origin and money field factories replace repeated field definitions
  on invoice items, movement lines, expense lines, adjustments, transactions and
  capital valuations. `ProductCapitalValuation` now inherits `BatchNumberMixin`
  instead of redefining batch methods.
- **Shared proxies mixins** (`apps/app_operation/models/proxies/mixins.py`):
  shareholder-related entity lookup and variant-config dispatch used by
  project-funding/refund and capital-valuation/correction proxies; centralized
  `cast_operation()` in the proxy registry.
- **Shared entity edit view** (`apps/app_entity/views/entity_edit_base.py`):
  PersonEditView/ProjectEditView delegate to one tested base flow.
- **Shared wizard helpers**: project guard, picker renderer and step-error
  rendering in `wizard_base.py` replace repeated blocks in purchase/sale wizards.
- **Other extractions**: upload `ImageFileMixin` + `is_image_name`, inventory
  form-control helpers (`_invoice_item_widgets`, `_filter_operation_items`),
  view render helpers for product-template forms, pagination helper for
  operation lists, entity/operation fetch helpers, shared expense-line change
  submission, and notebooklm runner base/poll_source reuse.

---

## 2026-12-21 — Deduplicated templates via shared partials/base layouts (2.25.3)

### Changed
- **Shared template partials/bases** extracted to remove byte-for-byte template
  duplication without changing rendered content:
  - `app_transaction/snippets/obligation_list.html` (shared by
    `entity_payables.html` / `entity_receivables.html`) plus shared
    `transaction_status_actions.html` used by the payment list too.
  - `error_base.html` shared by `400.html` / `403.html` / `404.html` / `500.html`.
  - `app_base/reverse_form_base.html` shared by the adjustment, item-adjustment,
    operation, transaction and settlement reverse confirmations.
  - `app_operation/wizard_base.html` shared by the purchase/sale wizards;
    wizard steps share `wizard_step_1_basic.html`, `wizard_step_2_total.html`
    and `wizard_step_3_payment.html` snippets.
  - `app_operation/snippets/invoice_*.html` and `invoice_item_*.html` shared by
    the purchase/sale invoices; `operation_filter_form.html`,
    `operation_date_headers.html` and `operation_status_badges.html` shared by
    the operation lists.
  - `transaction_form_errors.html` and `transaction_form_fields.html` shared by
    the payment/repayment forms; `form_non_field_errors.html` and
    `locked_through_field.html` shared by person/project forms; product-filter
    controls and profit breakdown cells shared by the report/selection screens.
- Updated the bidi source-shape test to point at the shared invoice-totals
  snippet.

---

## 2026-12-21 — Shared obligation buckets; stock transfers in payables/receivables pages (2.25.2)

### Fixed
- **Payables/receivables list pages now include `STOCK_TRANSFER_ISSUANCE`.**
  The entity obligation views had a copied transaction-type list that omitted
  the stock-transfer issuance, so their totals drifted from
  `Entity.payables_at()` / `receivables_at()` (which already included it), and
  from the report obligation components. The views, the entity model, and the
  report breakdown now all consume one shared definition.

### Changed
- Added `apps/app_transaction/obligations.py` as the single source of truth for
  payable/receivable increase/decrease buckets and their per-counterpart
  component partition. `Entity._payables_at_compute` /
  `_receivables_at_compute`, `_ObligationListView._obligation_context`, and
  `app_report.reporting` components delegate to it (removes the duplicated
  type lists and the drift risk).
- Added regression tests reconciling the stock-transfer payables/receivables
  pages and report components against `payables_at()` / `receivables_at()`.

---

## 2026-12-21 — Refresh exported adjustment header for ledger-authoritative model (2.25.1)

### Changed
- **Markdown export header updated** (`export_markdown.py`) to describe the
  2.24/2.25 adjustment model: one active accounting `Adjustment` header per
  operation (reverse-and-replace, generic `*_HEAD_INC/DEC` types),
  transactions as the authoritative money source, operation-linked
  single-active audit rows (`InvoiceItemAdjustment`, `ExpenseLineAdjustment`,
  `PriceAdjustment`) with baseline-relative snapshots and auto-supersede, and
  `PriceAdjustment` in the table order, relationship map and reversal policy.
  Removed the stale 1:1 adjustment-to-header relationship claims.

---

## 2026-12-21 — Ledger-authoritative adjustments (one active header per operation) (2.25.0)

### Added
- **Single active accounting `Adjustment` header per operation** (immutable,
  reverse-and-replace, generic increase/decrease header types) plus
  operation-linked audit rows: `InvoiceItemAdjustment`, `ExpenseLineAdjustment`
  and the new signed `PriceAdjustment` (sibling for total adjustments without
  editing child lines). Partial unique constraints enforce one active row per
  item/line/price/operation.
- **Transactions are authoritative for money calculations.** `Transaction`
  gained an indexed `operation` FK (backfilled); `effective_amount` and its
  as-of variant sum active obligation transactions via
  `apps/app_transaction/obligation.py` (issuance + adjustment increases −
  adjustments decreases; payments excluded), with annotation-first operation
  lists and filters.
- **Datetime everywhere:** all DateFields converted to Cairo-aware
  `BusinessDateTimeField` values stored as UTC, `TIME_ZONE="Africa/Cairo"` for
  display, and one `end_of_day` helper (`as_of` = end of the Cairo business
  day). Ledger/as-of/stock queries use direct datetime comparisons.
- One-time `collapse_adjustments_to_headers` command and split migrations
  (schema; operator normalization; active constraints).

### Changed
- Line/price edits auto-supersede the previous active row and store complete
  baseline-relative snapshots; reversing returns the parent to baseline. The
  "reverse only the latest adjustment" guard is removed.
- Adjustment views, admin, details and exports updated; accounting adjustment
  form records `PriceAdjustment` rows.

---

## 2026-12-21 — Shared operation-line contract & uniform line-adjustment service (2.24.0)

### Added
- **Shared operation-line contract** (`apps/app_base/line_contract.py`):
  `OperationLineMixin` gives `InvoiceItem` and `ExpenseLine` the same read
  interface — `quantity`, `unit_price`, `total_price`, `effective_quantity`,
  `effective_unit_price`, `effective_amount`, `has_adjustments`,
  `adjustment_rows()`, and `is_product_line` / `is_category_line`. Expense
  lines represent their amount as `quantity=1` and `unit_price=amount`.
- **Shared batch-number lifecycle** (`BatchNumberMixin`) for invoice items,
  expense lines and both line-adjustment documents; existing
  `NumberCounter.Kind` scopes are unchanged, so numbering is preserved.
- **Shared line-adjustment lifecycle** (`LineAdjustmentMixin`) for
  `InvoiceItemAdjustment` and `ExpenseLineAdjustment`: one implementation of
  batch allocation, `finalize()` → linked `Adjustment`, latest-active
  reversal guard, reversal delegation and atomic reversal, with kind-specific
  hooks for purchase cost sync and moved-stock quantity guards.
- **Uniform line-change service** (`apps/app_adjustment/services.py`):
  `apply_line_changes(operation, changes, ...)` accepts one change shape
  (`add` / `edit` / `remove`) for Purchase, Sale and Expense operations and
  dispatches to the matching line-adjustment document. Adjustment views and
  expense-line views now call this service.

### Changed
- `Adjustment` exposes `line_adjustment` (resolving either linked item or
  expense-line adjustment) and delegates reversal through it uniformly.
- Generic readers (`invoice_items` list totals, sold-animal profitability and
  purchase-by-nature reporting) use the common `effective_amount` /
  `effective_unit_price` contract.
- Existing `InvoiceItemAdjustment` / `ExpenseLineAdjustment` classmethods
  (`apply_changes`, `create_from_item_changes`, `add_line`, `edit_amount`,
  `remove_line`) remain as backward-compatible entry points.

### Unchanged
- No schema migration: `InvoiceItem` and `ExpenseLine` remain separate tables;
  product inventory behavior, related names, URLs and existing adjustment
  records are untouched.

---

## 2026-12-21 — Movement-date-aware effective quantity validation (2.23.2)

### Fixed
- **Movement validation and caps now use the effective quantity as of the
  movement date** (`InvoiceItem.adjusted_quantity_as_of`):
  `InventoryMovementLine._validate_over_delivery` uses the line's date,
  `build_movement_json`/movement form uses the submitted date (today on GET),
  and deferred-movement remaining uses the operation date. This matches
  `stock.pending_items(as_of=...)`, which already filtered adjustments by date.
- Added `adjusted_unit_price_as_of` alongside the quantity helper.
- Specs updated: `docs/features/adjustment.md` and `docs/features/stock.md`.

---

## 2026-12-21 — Price adjustments reach product cost; edit validation mirrors wizard (2.23.1)

### Fixed
- **Purchase unit-price adjustments now update stock cost.** Linked
  `Product.unit_price` rows are synced to the item's effective price when a
  purchase price adjustment is finalized or reversed, and newly received
  products are costed at `InvoiceItem.adjusted_unit_price`. Sale price
  adjustments change revenue only and leave product cost untouched.
- **Existing-item edits mirror the invoice wizard validation:**
  `InvoiceItemAdjustment.clean()` now rejects positive `new_quantity` values
  that are not multiples of the template's `minimum_quantity` and rejects
  non-positive `new_unit_price` (zero quantity removal remains allowed when no
  movement exists). Added items already enforced these rules.
- Specs updated: `docs/features/adjustment.md`, `docs/features/stock.md`,
  `op_9_purchase.md` and `op_10_sale.md`.

---

## 2026-12-21 — Add/edit/zero invoice items via item adjustments (2.23.0)

### Added
- **Adjust Items can add new invoice items** for PURCHASE and SALE
  (`InvoiceItemAdjustment.kind = ADDED`/`EDITED`, migration
  `app_adjustment.0013_invoiceitemadjustment_kind`): one or more new items can
  be added in the same atomic submit as quantity/price edits and zeroing.
  Each added item creates an `InvoiceItem` (`origin=MANUAL`), an
  `InvoiceItemAdjustment` with 0/0 baseline, and a linked accounting
  `Adjustment` (`*_ITEM_CORRECTION_INCREASE`); no movement lines are created —
  added items and quantity increases are moved manually later.
- Added items report as pending obligations; reversing an `ADDED` row with no
  movements reverses its accounting, leaves effective quantity/price 0 and
  shows the item as **VOID**; reversal is blocked while movements exist.
- **SALE movement product selection:** the sale movement screen (and deferred
  sale movements) lets the officer select active product(s) matching the
  invoice item template, owned by the selling project; links them to the item,
  creates qty-1 INDIVIDUAL outbound lines / COMMODITY qty ≤ on-hand, and
  creates internal-client buyer receipts.

### Changed
- **SALE INDIVIDUAL quantity is explicitly capped at 1** in `SaleItemForm`,
  `InvoiceItem.clean` (SALE only), `InvoiceItemAdjustment.clean`, and sale
  movement lines. PURCHASE INDIVIDUAL bulk lines remain allowed.
- `InvoiceItem.adjusted_quantity` / `adjusted_unit_price` are addition-aware
  (base 0 for added items) and `stock.pending_items` uses the same baseline.
- Item adjustment row `type` now follows the signed delta (increase/decrease).
- Specs updated: `docs/features/adjustment.md`, `docs/features/stock.md`,
  `op_9_purchase.md` and `op_10_sale.md`.

---

## 2026-12-20 — Guard quantity-adjustment reversal against moved stock (2.22.2)

### Fixed
- **Reversing a quantity-bearing `InvoiceItemAdjustment` no longer leaves stock
  above the effective contract quantity.** Before reversing the linked
  `Adjustment`, `InvoiceItemAdjustment.reverse()` computes the effective
  quantity after reversal (latest prior active non-mirror row, else the
  original item quantity) and rejects reversal when it is below the active
  moved quantity, telling the officer to reverse the movements first. Applies
  to direct linked `Adjustment.reverse()` delegation; price-only rows are
  unaffected.
- Added missing Arabic translations for the 2.22.1 latest-adjustment reversal
  messages and the new reversal quantity guard.
- Specs updated: `docs/features/adjustment.md`, `op_9_purchase.md` and
  `op_10_sale.md`.

---

## 2026-12-20 — Block reversing non-latest item/line adjustments (2.22.1)

### Fixed
- **Reversing an older item or expense-line adjustment no longer desynchronizes
  the parent operation.** `InvoiceItemAdjustment.reverse()` and
  `ExpenseLineAdjustment.reverse()` now reject reversing a row while a later
  active adjustment exists for the same item/line, before any linked
  `Adjustment` or transaction is written. Previously, later active rows kept
  absolute values computed from the reversed row's baseline while the parent
  only lost that row's delta, making `operation.effective_amount` disagree with
  the sum of item/line effective amounts (and potentially go negative after an
  edit-then-remove chain). Reverse the later rows first; rows on different
  items/lines remain independently reversible.
- Specs updated: `docs/features/adjustment.md`, `op_8_expense.md`,
  `op_9_purchase.md` and `op_10_sale.md`.

---

## 2026-12-20 — Inventory follows effective item quantity (2.22.0)

### Changed
- **Item quantity adjustments now flow into inventory.** Movement caps,
  movement-form `max_allowed`, deferred-movement remaining quantity and
  `stock.pending_items` read `InvoiceItem.adjusted_quantity` instead of the
  original `quantity`. Increasing a line (e.g. 10 → 12 calves) creates a
  receivable obligation for the extra 2 heads and allows receiving them;
  decreasing before receipt caps movements at the new quantity.
- **INDIVIDUAL deferred purchase receipt** reuses obligated-only linked
  products first and lazy-creates a new tagged `Product` per extra head, never
  attaching another inbound line to an already-received animal.
- Specs updated: `op_9_purchase.md`, `op_10_sale.md`, `docs/features/stock.md`
  and `docs/features/adjustment.md`.
- Added the missing Arabic translations for the transaction reversal-policy
  messages, and updated a stale grace-delete test to use the internal
  document-reversal path.

---

## 2026-12-20 — Single reversal policy and stock-event type cleanup (2.21.0)

### Changed
- **Individual transaction reversal policy** (`app_transaction/reversal_policy.py`)
  is now the single source of truth for whether a transaction may be reversed
  individually. Transaction issuance, one-shot payments, World purchase
  payments, adjustment rows and bad-debt write-offs are locked to document
  reversal; user payments, collections and repayments remain individually
  reversible. `Transaction.reverse()` enforces the policy, while document
  cascades use an internal path.
- Transaction detail and reversal views now use the policy, including the
  correction that `WORKER_ADVANCE_REPAYMENT` stays reversible despite Worker
  Advance being a one-shot operation.

### Removed
- Removed the unused stock-event transaction types
  `BIRTH_ISSUANCE/PAYMENT`, `DEATH_ISSUANCE/PAYMENT`,
  `CONSUMPTION_ISSUANCE/PAYMENT`, `CAPITAL_GAIN_ISSUANCE/PAYMENT` and
  `CAPITAL_LOSS_ISSUANCE/PAYMENT` (production had no rows for them). Stock
  events continue to use inventory movements and capital valuations.

---

## 2026-12-20 — NotebookLM base + delta export ranges (2.20.0)

### Added
- **`EntityNotebookExport`** (one-to-one with `Entity`, migration
  `0016_entitynotebookexport`) stores the latest change-time export range:
  `exported_from`, `exported_through` (UTC watermark) and `last_source_name`.
  `exported_through = None` means the next upload is a full BASE; later
  uploads are DELTAs of entity-scoped rows whose `created_at`/`updated_at`
  falls in `(since, until]`. Changing `notebook_uid` clears the saved range.
- **`manage.py export_markdown --since/--until`** and
  `build_markdown_export()` support change-time ranges and report
  `MarkdownExport` metadata (`changed_rows`, range, delta flag). BASE and
  DELTA documents carry mode/range header bullets; DELTA documents include
  merge rules (dedupe by `(table, id)`, newest source wins).
- **Export header policies:** explicit **Reversal policy** and **Adjustment
  mechanics** sections (including `InvoiceItemAdjustment` /
  `ExpenseLineAdjustment` 1:1 links and non-cash ledger effect), plus updated
  relationship-map rows.
- **Entity detail:** **Open NotebookLM notebook** link
  (`Entity.notebook_url`) and saved export range display; **Upload full
  database** reset action. Uploads advance the saved range only after the
  NotebookLM source reaches `ACTIVE`.
- **`manage.py entity_notebook_mark_exported`** records range for host sync
  after `ACTIVE`; `entity_notebook_target` now emits the saved range.
- Host sync script reads the entity range, exports BASE or DELTA with
  `--since/--until`, names sources `BASE — through …` / `DELTA — … → …`,
  records the range after `ACTIVE`, reconciles pending ranges on adoption, and
  keeps old BASE/DELTA sources (deletion reminder only when a new BASE
  supersedes an old chain). New `--full` flag. `fingerprint` ignores the
  operational export-range row and export docs exclude its table.
- Tests for ranges, delta/empty/base exports, header policies, entity link/
  range/reset, upload view base/delta/full/processing/no-change flows,
  mark-exported command, and host sync; Arabic catalog updated.

---

## 2026-12-20 — Single-row item adjustments (Purchase & Sale) (2.19.0)

### Changed
- **`InvoiceItemAdjustment` is now one row per changed invoice item** — same
  design as `ExpenseLineAdjustment`: `invoice_item`, `new_quantity`,
  `new_unit_price`, `type`, `batch_number`/`origin`, `ReversableModel`
  reversal, and a 1:1 linked accounting `Adjustment`
  (`related_name="item_adjustment"`). The header model and
  `InvoiceItemAdjustmentLine` are removed.
- **`InvoiceItemAdjustment.apply_changes()`** records multiple item changes in
  one atomic submit: one row + one `Adjustment` + one transaction per changed
  item, sharing one `batch_number`. Only existing invoice items are adjustable
  (quantity/price; qty `0` remains financial removal). `create_from_item_changes`
  is kept as a thin compatibility alias returning the rows.
- `quantity_delta` / `value_delta` are computed on the single row from prior
  **active, non-mirror** rows (`reversed_by__isnull`, `reversal_of__isnull`);
  `InvoiceItem.adjusted_*` and `has_adjustments` read `item_adjustments` with
  the same mirror-safe filter.
- UI/list views updated: item adjustment form still edits several items in one
  submit; `adjustments_list.html`, `invoice_items_list.html` and
  `reverse_item_adjustment.html` render each row individually (no header/child
  grouping). `InvoiceItemAdjustment` admin/export/scope/cache references
  cleaned of the removed line model.
- **Migration** `app_adjustment.0012_single_row_invoiceitemadjustment` drops the
  old header/lines schema and creates the single-row model (no legacy item
  adjustments existed to preserve). The local `db.sqlite3` still needs
  `manage.py migrate`.
- Specs updated: `docs/operations/op_9_purchase.md` / `op_10_sale.md` §5.5 and
  branch catalogs; `docs/features/adjustment.md`; `docs/guides/MONEY_PRECISION.md`.
- Tests rewritten for the single-row model, plus a multi-item view/reversal test
  in `apps/app_operation/tests/views/test_views_item_adjustment.py`.

---

## 2026-12-20 — Expense line adjustments (`ExpenseLineAdjustment`) (2.18.0)

### Added
- **`ExpenseLineAdjustment`** (one row = one line change = one linked accounting
  `Adjustment`) with `ADDED` / `EDITED` / `REMOVED` kinds:
  - Add a line to an existing expense: creates a manual `ExpenseLine` and an
    `EXPENSE_ITEM_CORRECTION_INCREASE` adjustment for its amount.
  - Edit a line's effective amount: records the signed delta as an increase or
    decrease adjustment; the line's base `amount` stays immutable.
  - Remove a line: records a decrease adjustment to zero; the line row is kept
    for history and restored on reversal.
- **`ExpenseLine.effective_amount`** property (newest active line adjustment on
  top of the immutable base amount; a reversed ADD leaves an added line at 0)
  and `ExpenseLineAdjustment.apply_changes()` — an atomic multi-change service
  sharing one `batch_number` (one adjustment per changed line) ready for a
  future multi-line edit form.
- **`AdjustmentType.EXPENSE_ITEM_CORRECTION_INCREASE/DECREASE`** (`EXP_ITEM_INC`
  / `EXP_ITEM_DEC`), hidden from the manual adjustment form and treated as
  reduction types for direction; reversal of the linked `Adjustment` delegates
  to `ExpenseLineAdjustment.reverse()` and vice versa.
- **Views + templates**: `expense_line_add`, `expense_line_edit`,
  `expense_line_remove` (`ExpenseLineAddView` / `ExpenseLineEditView` /
  `ExpenseLineRemoveView`), with forms in `app_operation/forms.py`; the expense
  detail page shows effective line amounts and add/edit/remove actions.
- **Reports**: expenses-by-category sums `effective_amount` and skips removed
  lines. New model is registered in the admin, entity export scope, ledger
  cache invalidation, and marked as an operation hard-delete veto.
- **Spec**: `docs/operations/op_8_expense.md` v4 (§5.6 `adjust-lines` branches
  VLA1–VLA14 / ELA1–ELA10, UI contract, branch catalog, coverage matrix, party
  effect matrix) and `docs/features/adjustment.md`.
- **Tests**: `apps/app_adjustment/tests/test_expense_line_adjustment.py` and
  `apps/app_operation/tests/views/test_views_expense_line_adjustment.py`.

---

## 2026-12-20 — Operation specs: §11 party effect matrix for every operation (2.17.0)

### Added
- **Party effect matrix (§11)** appended to all 16 operation contracts under
  `docs/operations/` and to `_OPERATION_SPEC_TEMPLATE.md`. Each matrix pins the
  effect of every action on both real parties for **cash balance**, **payables**,
  **receivables**, and **stock value**; virtual counterparts (World / System)
  are excluded.
- Actions covered per operation: `create`, `pay`, `repay`, operation-level
  `reverse`, individual transaction reversals (`payment-reverse`,
  `repayment-reverse`), `move items` / `reverse movement`, `adjust` /
  `adjustment-reverse`, `adjust items` / `adjust-items-reverse`, `write-off` /
  `write-off-reverse`, and stock events (Birth / Death / Consumption / Capital
  Valuation / Stock Transfer).
- Effect basis recorded in every matrix: cash via `Entity.balance_at`
  (payment types only), payables/receivables via `payables_at` /
  `receivables_at` (reversal-aware `_tx_sum_excluding_reversed`), and stock
  value via `inventory_value` (active movement lines at carried cost plus
  active `capital_delta` shares from `ProductCapitalValuation`).
- Operation-specific nuances pinned: World purchase mandatory full payment
  reversed with the operation (individual payment reversal blocked); Sale
  internal-client buyer-copy valuation at `InvoiceItem.unit_price`; Stock
  Transfer value-neutral inter-project obligation; Capital Valuation
  `capital_delta` prorated to quantity on hand; bad-debt write-off settlement
  directions for Loan / Worker Advance / Sale.

---

## 2026-12-20 — Spec consistency pass: periods removed, delete policy, adjustment direction, Expense v3 categories (2.16.1)

### Fixed
- **Financial periods**: all operation contracts updated for the `c0ab191`
  removal of `FinancialPeriod` assignment. Birth / Death / Consumption /
  Capital Valuation headers and branch catalogs now state **no period
  assigned** (date gating = entry floor + `locked_through` books lock), pinned
  by the existing `test_no_period_*` tests; the stale "period assigned" catalog
  branches in the one-shot op specs were removed.
- **Entity lifecycle**: removed the stale period-sync rows (`Entity.save()`
  open-period logic, AC1/AC2 catalog branches) and the "admin-only delete" /
  "tombstones + `deletion=deleted` filter" wording; admin delete is banned for
  every model and hard-deleted rows simply do not exist.
- **Delete policy wording**: entity_2/3/5/6, the entity spec template and
  `notes.md` no longer claim "admin-only soft delete"; the correct statement is
  code-path guarded hard delete, admin delete banned.
- **Adjustment spec** (`docs/features/adjustment.md`): the DECREASE adjustment
  direction is now documented as counter-direction (operation's target pays its
  source — e.g. `PURCHASE_ADJUSTMENT_DECREASE`: vendor → project), matching the
  operation specs and the reporting contract (R2/R3 target-decrease bucket, R5/
  R14 opposite-side sums); the officer is a staff `User`, not a Person.
- **Expense v3 categories**: `entity_6_financial_categories.md` and the
  operation spec template now document line-level categories
  (`ExpenseLine.category`) with `Operation.category` / `has_category` as legacy.
- **One-shot balance re-check parentheticals** removed from op_3/4/5 pay-guard
  rows (one-shot ops can never receive a second payment; no re-check exists).
- **Worker Advance** (op_7 SR8): reversal restores the worker fund to its
  **pre-create baseline**, not "0.00".
- **Death** (op_13): VR4's reversal-dependency guard is reachable for partial
  deaths of COMMODITY animal products (e.g. a chicken flock); the
  "unreachable" claim is now scoped to INDIVIDUAL animals. Duplicate SC8/SC9
  rows removed, SC6 inverted to "no period assigned".
- **Financial reports**: a worker who received an advance now sits on the
  **payables** side (not receivables); `STOCK_TRANSFER_ISSUANCE` added to the
  payables source-increase bucket (matching op_16 and R14's stock-transfer
  components).
- **Stock** (`docs/features/stock.md`): reversals follow the same no-closed-
  period-exemption rule as operations; stale "covering-period" language removed.
- **Operation export**: CSV amounts are four fixed decimals (per the money
  precision guide); the "soft-deleted operations are never exported" claim
  corrected — reversed/reversal rows are exported with status badges.
- **AGENTS.md**: `FinancialPeriod` reference replaced with the removal note and
  the entry-floor / books-lock gating description.
- Minor cleanups: undefined `SE4` branch id (op_4), "Project ReFunding" label
  (op_4), garbled settlement sentence (op_4), `max_payment_count` flag name
  (op_6), loan VR3/VR4 pin attribution (op_6), `not_virtual` duplication (op_6),
  "rounded to cents" → money quantum (op_14), dangling `(URL )` fragments
  (op_9/op_10), `max_limit` field shape `Decimal(14, MONEY_PLACES)` (entity_6),
  and `Templates |.` typo (op_11).

---

## 2026-12-19 — Export instructions for NotebookLM: roles, System/World, transaction types, computed figures (2.16.0)

### Changed
- **`export_markdown` header/data model corrected and expanded**:
  - Entity types are `project`, `person`, `system`, `world`; vendor/client/
    worker/shareholder are roles (flags + `Stakeholder` rows), not types.
  - Added detailed **System** and **World** sections (virtual singletons,
    no real balance/periods/books lock, exact operation counter-parties and
    directions).
  - Expanded **issuance vs payment** explanation with concrete examples
    (purchase/sale/expense/worker advance/loan) and cash vs obligation effects.
  - Added **Transaction types and their usage** catalogue covering every
    transaction group, including adjustments, bad-debt write-offs, stock
    transfer, internal transfer, corrections and stock-event notes.
  - **Removed the precomputed Financial snapshot section** (and TOC entry);
    replaced it with **How to calculate the key figures**, with explicit
    formulas and reversal-aware rules for fund balance, payables, receivables,
    project profit/loss, stock on hand/status and books lock. NotebookLM is
    instructed to compute figures from the included rows rather than expect a
    stored summary.
- `validate_export()` sentinel updated to the new data-model/calculation
  sections; tests and `docs/guides/NOTEBOOKLM_SYNC.md` updated.

---

## 2026-12-19 — Shared active-records predicate + two reversal-semantics fixes (2.15.0)

### Added
- **`active_records_q(prefix="")`** (`apps/app_base/reversal.py`): the single
  source of truth for the *active* reversal predicate
  (`reversal_of IS NULL AND reversed_by IS NULL`), with an optional relation
  prefix for aggregate/reverse-relation filters. Documented alongside the two
  other reversal semantics that must not use it (originals-only display/signed
  sums; as-of `reversed_by.date > as_of` payables/receivables logic).

### Changed
- **Reversal filters unified:** the 14 sites that express the active semantics
  now call the shared helper instead of spelling the two conditions (operation
  proxies `op_loan`/`op_worker_advance`/`op_project_refund`,
  `AdjustableMixin.effective_amount`, `_requires_transaction_reversal`,
  `WrittenOffMixin._active_settlements`, operation filtering, stock
  `_active_lines_filter`, `Product.status`, `get_items_data.already_moved`,
  `Product.last_item` and the two report queries in `app_report.reporting`).
  `already_moved` drops its extra reversed-originals subquery (one prefixed
  active filter is behavior-equivalent) and `Product.status` reuses
  `active_lines_queryset`.

### Fixed
- **Reversed downstream movements no longer block reversal**
  (`_validate_reversal_inventory_guards`): a later SALE/DEATH/CONSUMPTION/
  STOCK_TRANSFER movement that has itself been reversed is no longer treated
  as "moved again later", matching the specs' "later **non-reversed** outbound
  op" wording (op_10 sale VR4b, op_12 birth VR4, op_13 death VR4,
  op_14 consumption VR4). New `test_reversal_allowed_when_downstream_movement_
  was_reversed` in the sale / consumption / birth reversal suites.
- **`Product.is_physically_moved` no longer counts reversed originals**
  (`apps/app_inventory/models.py`): it now means *active* movement lines only,
  so a product whose movements were all reversed reports not-physically-moved
  instead of "Physically Moved" alongside a `REMOVED` status. The "has any
  lines" notion it previously doubled as is now a separate
  `has_movement_lines`, which `physical_quantity` / `current_value` branch on
  (a fully-reversed product keeps the movement-based zero instead of the
  nominal registered fallback). `is_obligated_only` follows
  `has_movement_lines` ("registered but never moved"); `movement_state_label`
  gains a third state "No Active Stock" for moved-but-fully-reversed products
  (new Arabic entry in `locale/ar/LC_MESSAGES/django.po`; regenerate the `.mo`
  with `compilemessages` on a machine with gettext). Pinned by new tests in
  `apps/app_inventory/tests/test_product.py`.

---

## 2026-12-19 — Unify NotebookLM credentials on env/.env (2.14.1)

### Changed
- **Single credential config for web and host sync:** removed
  `FARM_NOTEBOOKLM_TOKEN_FILE` and the `--token-file` option from
  `scripts/notebooklm_sync.py`; removed `load_token_file` from
  `apps/app_base/notebooklm_client.py`. Both the Django entity upload button
  and the host sync script now read the same `FARM_NOTEBOOKLM_CLIENT_ID`,
  `FARM_NOTEBOOKLM_CLIENT_SECRET`, `FARM_NOTEBOOKLM_REFRESH_TOKEN` and
  optional `FARM_NOTEBOOKLM_PROJECT_ID` keys through `token_data_from_env()`.
  The host script auto-loads `<app-dir>/.env` (real env vars win), so a
  crontab line only needs `ENTITY_ID`; updated `.env.example`, the auth helper
  message and `docs/guides/NOTEBOOKLM_SYNC.md`. Tests updated for the `.env`
  loader and env-based token data.

---

## 2026-12-19 — Per-entity NotebookLM notebook UID, scoped export & upload button (2.14.0)

### Added
- **`Entity.notebook_uid`** (`apps/app_entity/models/__init__.py`,
  migration `0015_entity_notebook_uid.py`): optional NotebookLM notebook id on
  every entity type (not only projects). Inputs in `ProjectForm` /
  `project_form.html` and `PersonForm` / `person_form.html`; the admin form
  picks it up automatically. Accepts a bare id, `notebooks/<id>` or a
  notebook URL and normalizes to the bare id; invalid values are rejected.
- **Entity-scoped Markdown export**: `manage.py export_markdown --entity-id
  <id>` and `build_markdown_document(entity_id=...)` now export one anchor
  entity, every Operation where it is the source or destination, and the
  related transactions, adjustments, settlements, invoice items, inventory
  movements/valuations/products/templates, medical records, stakeholders,
  contacts, files, categories, notes and referenced users. Other entities
  are context rows only; their operations, products, notes and unrelated
  data are excluded. Scope header, models-only-with-rows sections, anchor-only
  financial snapshot, and relation cells that hide out-of-scope FK/M2M names.
  Unscoped CLI/export behavior remains unchanged when `--entity-id` is omitted.
- **Entity detail upload button**: visible for any entity with
  `notebook_uid` when `can_write` (staff). POSTs to
  `entity_notebook_upload` (`apps/app_entity/views/notebook_upload.py`), builds
  the scoped export, validates it, and uploads a new dated source to
  `notebooks/<notebook_uid>` through the official Gemini Notebook API; success
  / failure flashes and audit logs. Read-only POSTs are rejected by the
  existing middleware. Shared stdlib client extracted to
  `apps/app_base/notebooklm_client.py`; Django helper in
  `apps/app_base/notebooklm.py`.
- **Web upload credentials** documented and wired: `.env.example` and the
  `web` service in `docker-compose.yml` accept
  `FARM_NOTEBOOKLM_CLIENT_ID`, `FARM_NOTEBOOKLM_CLIENT_SECRET`,
  `FARM_NOTEBOOKLM_REFRESH_TOKEN` (and optional
  `FARM_NOTEBOOKLM_PROJECT_ID`); missing credentials show a clear
  configuration error on click.
- **Host cron sync updated**: `scripts/notebooklm_sync.py` now requires
  `ENTITY_ID` (or `--entity-id`), resolves the target `notebook_uid` from the
  entity row via the new `manage.py entity_notebook_target` command, exports
  with `--entity-id`, and keeps per-entity state/lock files. It adds a
  scoped-export SHA-256 comparison so unrelated global changes (other
  entities, audit/login rows) do not re-upload. Wrapper `notebooklm_sync.sh`
  and guide `docs/guides/NOTEBOOKLM_SYNC.md` updated with one cron line per
  entity and the entity field/button setup.
- **Tests**: `apps/app_base/tests/test_export_scope.py` (scope graph, other
  project leakage, non-project anchor, CLI error), entity field/form/target
  command/upload view tests in `apps/app_entity/tests/test_notebook_upload.py`,
  updated host-sync tests including `ENTITY_ID` resolution and digest skip,
  and the Arabic catalog translations.

### Removed
- **Admin database export card/button**: `templates/admin/farm_index.html`,
  `admin.site.index_template` override, `apps/app_base/admin_export.py`,
  `admin/export-markdown/` URL and `apps/app_base/tests/test_admin_export.py`
  removed. `manage.py export_markdown` stays for scripts and the entity
  upload flow.

---

## 2026-12-19 — Remove soft delete: guarded hard delete (2.13.0)

### Changed
- **Soft delete removed** (`deleted_at` dropped from all 22 tables; production
  verification found zero tombstones ever). `BaseModel.delete()` is now a
  guarded hard delete available only to master-data models
  (`_hard_delete_allowed`: Entity, EntityFile, ContactInfo, Stakeholder,
  FinancialCategory + relations, ProductTemplate, Note, MedicalRecord):
  blockers (incl. auto-collected children) → owned rows auto-collected →
  one Collector in one atomic block, previewable via `deletion_preview()`.
  Everything financial is reversal-only (`delete()` raises naming the path);
  `User` is deactivated, never deleted. Admin delete is banned for all models
  (`NoDeleteModelAdminMixin` + system check); the `clean` command,
  `export_markdown --include-deleted`, and the entity "Deleted Only" filter
  are removed.
- **Grace hard delete** (`Operation.hard_delete`) is now the single financial
  hard-delete path, refactored around one shared plan: origin products
  (new `Product.origin_operation` FK, set in `create_products_for_item` and
  backfilled from each product's earliest invoice-item link) are collected
  only when they have no later activity (other-operation movement lines,
  medical records, capital valuations, offspring, outside invoice links —
  otherwise the whole Undo is vetoed); attachments are collected with their
  files deleted on commit; the Undo button now opens a confirm page listing
  every row to be deleted (including M2M links) with the same eligibility
  checks as POST. Entity files and `Entity.feasibility_study` files are also
  removed on commit.
- **Persistent counters**: new `app_base.NumberCounter` scopes back all seven
  batch-number generators and product tags — numbers are never reused after
  hard delete (gaps only from explicit-number jumps). Allocation happens only
  at save inside the atomic block; `next_batch_number()`/`next_tag()` are
  read-only peeks (GET/form validation never writes counters). Counters are
  excluded from replay bundles/`compare` but included in the backup
  fingerprint.
- **Hard-delete audit rows**: every physically deleted business row writes a
  `SaveLog` row (`kind=hard_delete`, pre-delete JSON shape) inside the delete
  transaction — unconditionally, fail-loud (a write failure aborts the delete
  as a `ValidationError`). `purge_savelogs` skips these rows unless
  `--include-hard-delete` is passed.
- **Fingerprint algo 2**: `app_audit` and counters are now hashed (only
  `sessions`/`admin` excluded), so deletion evidence is backed up; a
  login-only day now produces a backup (accepted). One forced backup
  post-deploy.
- **Replay compatibility**: old bundles strip-and-skip rows recorded with a
  non-null `deleted_at` (seed/prelude/journal, counted in the report);
  `restore.sh` warns loudly (per-table tombstone counts) when given a
  pre-removal backup. Known edge: a scope whose highest row was a pre-deploy
  tombstone could reuse that number on lazy counter init (production had
  zero tombstones). Tag-prefix renames continue the numeric sequence.

### Removed
- `deleted_at` fields, `ActiveManager`/`all_objects`, conditional
  ("live-only") unique constraints (now plain), `SoftDeleteAdminGuardMixin`,
  the `clean` management command, and all redundant `deleted_at` filters.

---

## 2026-12-18 — Automatic nightly NotebookLM sync (2.12.0)

### Added
- **Nightly NotebookLM upload** (`scripts/notebooklm_sync.py` +
  `scripts/notebooklm_sync.sh` wrapper, guide `docs/guides/NOTEBOOKLM_SYNC.md`):
  a host-side cron job (after `backup.sh`) that exports the database with
  `export_markdown`, uploads it as a dated source to a Gemini Notebook
  notebook through the official Gemini Notebook API (multipart
  `UploadSource`, stdlib-only), and polls until the source is `ACTIVE`.
  Change detection reuses `manage.py fingerprint` — unchanged business
  data uploads nothing (the `.md` file itself never hashes equal because
  its header embeds a `Generated:` timestamp) — with a 7-day forced
  re-upload and `--force`/`--dry-run`/`--list-sources` modes. Auth
  preflights before exporting; a pending-upload marker reconciles
  interrupted runs by display name instead of blindly re-uploading; state
  is written atomically only after `ACTIVE`. Reuses the farm-backup
  project's published (unverified) OAuth consent app with a separate
  desktop client + token file on the host (`scripts/notebooklm_auth.py`
  mints it via the loopback/PKCE flow); no new Python dependencies.
- **Manual-delete limitation, by design for now:** the official API
  (Public Preview) has no source-delete endpoint yet, so each successful
  run logs an `ACTION REQUIRED` line naming the previous auto-export
  source to delete in the NotebookLM UI and warns while stale
  auto-export sources accumulate. `delete_source()` in
  `scripts/notebooklm_sync.py` is the single wiring point when Google
  ships deletion.
- Covered by `apps/app_base/tests/test_notebooklm_sync.py` (33 tests:
  token refresh incl. the `invalid_grant`/publishing trap, multipart
  upload, pagination, 401 retry, skip/upload/FAILED/timeout state
  machine, pending adoption, stale-source warnings, auth helper).
- **Fixed** (found by the sync's `--local` smoke run): `manage.py
  export_markdown --stdout` crashed on the CLI path because the flag's
  default dest collided with `BaseCommand`'s reserved `stdout` stealth
  option (`self.stdout` became a bool); renamed the dest to `to_stdout`
  with a regression test exercising the flag without a `stdout=` kwarg.

---

## 2026-12-18 — Calculation audit fix: P&L adjustment decreases & reversal matching (2.11.1)

### Fixed
- **Adjustment decreases in profit/loss** (`Entity.profit_loss` in
  `apps/app_entity/models/__init__.py` and `income_statement` in
  `apps/app_report/reporting.py`): decrease adjustments are recorded
  against the operation direction (sale return: project → client;
  purchase discount: vendor → project; expense rebate: world → project),
  but P&L summed them on the increase side — sale/purchase decreases hit
  the wrong bucket (inverting their effect on net profit) and expense
  decreases were missed entirely. Decrease buckets are now summed on the
  opposite side, matching Basic Numbers and payables/receivables, which
  were already correct. Affects Income Statement, Current Profit & Loss,
  lifetime result, and Equity retained earnings. Figures change only
  where decrease adjustments exist in the data.
- **Reversal matching for dual-role types** (`_fund_transaction_sum`,
  `_signed_by_type`): reversal rows were matched on *either* side and
  negated in both the income and cost buckets, so reversing a sale (or
  purchase / adjustment) did not cancel it in P&L. Reversals are now
  matched on the opposite side from their original, cancelling in the
  same bucket.
- **Sold-Animal expense pool** (`_expense_total`): expense decreases are
  now summed on the target side (their recorded direction), so rebates
  reduce the pool instead of being missed.
- Covered by new tests seeding decreases with their real recorded
  directions (`IncomeStatementReportingTest`,
  `SoldAnimalProfitabilityReportingTest`); spec §3.3/§3.8/§6/§9 corrected
  (the §3.3 formula previously encoded the same-side sum).

---

## 2026-12-18 — Six-report clarity audit fixes: labels, as-of drill-downs, print (2.11.0)

### Changed
- **Shared print header**: the report-header identification block (title,
  entity, period/as-of, books-lock date) now prints with every statement;
  only the controls stay `no-print` (previously printed pages were
  unidentified).
- **Income Statement**: human-readable transaction-type labels (was raw
  `sale_issuance` keys); each line links to the operations list filtered by
  the mapped operation types (`_TX_OPERATION_MAP`) and the same range;
  total relabelled "Net Profit / (Loss) (realized, accrual)" with a
  printed footnote (accrual basis; unsold-stock purchases inside costs).
- **Current Profit & Loss**: opening/closing stock values are now shown
  (builder already computed them) with `?as_of=` snapshot links; lifetime
  card shows opening stock at the entry floor and states it always runs
  to today.
- **Balance Sheet**: states its concrete as-of date and that the start
  date does not affect it (`balance_sheet` now returns `as_of`); all four
  drill-downs carry the as-of date (`?as_of=` / payment `?end=`); printed
  valuation footnote (cost + revaluations; loans/advances included).
- **Cash Flow**: beginning-cash link passes `?end=<start−1>` and ending
  cash `?end=<end>`; activity headings link with the range; printed
  cash-basis footnote including the currently-$0 Investing section.
- **Equity**: "Other changes" relabelled "(balancing difference)" with
  printed per-type explanations (project: net financing cash is not
  share capital, retained is realized-only, balancing difference is
  mainly inventory change; person: only injections/funding/withdrawals/
  refunds are shown as such); retained/contributed rows link out and
  closing links to the Balance Sheet (projects only).
- **Sold-Animal Profitability**: rate relabelled "per animal present in
  scope"; purchase cost noted as excluding capital revaluations;
  consumption/expenses cards link to Stock History / operations in scope.
- Arabic catalog completed for the new strings (`i18n_audit --strict`
  green); spec `docs/features/financial_reports.md` §3.3–§3.8/§7/§9
  updated; covered by new cases in the six view/reporting test classes.

---

## 2026-12-17 — Basic Numbers clarity: consumption line + as-of drill-downs (2.10.0)

### Added
- **Stock Consumed card** on the Basic Numbers page (`basic_numbers` in
  `apps/app_report/reporting.py`, same carried-cost computation as the
  sold-animal pool): the value of stock consumed in the selected period,
  shown separately and explicitly **not** included in expenses, with a
  drill-down to Stock History filtered to outbound consumption lines.
- **`?as_of=YYYY-MM-DD` snapshots** on the drill-down destinations:
  payables/receivables lists (`_build_obligation_transactions` now bounds
  rows to `date ≤ as_of` with post-as-of reversals still counted, matching
  `payables_at`/`receivables_at`), the stock page (read-only historical
  snapshot — banner, write actions hidden — invalid/future dates fall back
  to live stock), and the payment-transactions page balance card (shows
  the balance as of `end` when `end` is given).

### Changed
- Basic Numbers guidance rewritten and now prints with the page: states
  sales − purchases − expenses is **not profit** (with a Current Profit &
  Loss link at the same range), explains the drill-down-may-differ note up
  front, and labels cash companions as **net**. Balance cards show the
  concrete as-of date; flow cards show the selected period. Purchases-by-
  nature / expenses-by-category breakdowns moved below the cash lines,
  relabelled with their basis, and given subtotals plus may-differ notes.
  The Cash Balance link now carries the period range, and balance
  drill-downs pass `?as_of=` for a past range end so destinations show the
  same date as the figure (previously they silently switched to today).
- Arabic catalog: translations for the new strings, plus the four
  still-unpaid-tab strings missed in 2.9.0 (`i18n_audit --strict` green
  again); spec `docs/features/financial_reports.md` §3.9/§7/§8 updated.
- Covered by new cases in `BasicNumbersReportingTest` /
  `BasicNumbersViewTest`, `EntityTransactionsViewTests`,
  `EntityPayablesViewTests`, `EntityReceivablesViewTests`, and the
  stock-detail view tests.

---

## 2026-12-17 — Still-unpaid tabs on entity payables/receivables (2.9.0)

### Added
- **All | Still unpaid tabs** (`?view=outstanding`) on the entity payables
  and receivables pages (`EntityPayablesView` / `EntityReceivablesView` in
  `apps/app_transaction/views.py`, templates `entity_payables.html` /
  `entity_receivables.html`). Rows are netted by their ultimate parent
  operation — adjustment and bad-debt write-off rows resolve through their
  document to the operation — and the tab lists only the lines of
  obligations whose net remaining balance is still positive, with a
  per-line "Still owed" column. Fully paid/settled operations disappear;
  the summary cards and running balances are computed over all rows first,
  so they stay identical on both tabs (and reconcile with
  `Entity.payables` / `receivables`). Pagination preserves the tab.
  Covered by new cases in `EntityPayablesViewTests` /
  `EntityReceivablesViewTests` (unpaid, partially paid, fully paid,
  adjustment-grouped, write-off-grouped, invalid `?view=`, pagination).

---

## 2026-12-17 — Debounced backups follow editing sessions (2.8.0)

### Added
- **`scripts/backup.sh --debounced`** — for a `*/30 * * * *` cron line around
  the clock: each check fingerprints the data; a changed fingerprint is
  recorded in `~/farm-backups/.pending` and the check exits, and only a
  fingerprint identical to the previous check's (a full quiet interval —
  the editing session is over) continues into the normal snapshot →
  upload → verify path. Changes pending for at least
  `FARM_BACKUP_MAX_PENDING_HOURS` hours (default **1**) force a backup
  anyway, so continuous editing still backs up hourly; the existing 02:30
  nightly run is kept as the safety net (and still owns the 3-day forced
  backup). The pending marker is cleared only after a verified backup, so
  a failed upload retries at the next check. Waiting checks touch neither
  `last-run.txt` nor retention/healthcheck. Manual runs and `--force` are
  unaffected.
- Documented in `docs/guides/BACKUP_RESTORE.md` ("Backups follow editing
  sessions") with the two cron lines and the stuck-pending failure mode.

---

## 2026-12-17 — Public privacy policy page for Google OAuth branding (2.7.2)

### Added
- **`/privacy/`** (`farm/views.py:privacy_policy`, deliberately outside
  `i18n_patterns`): a standalone, login-free privacy policy page served by
  the app itself. The Google Cloud Console now requires a homepage URL and a
  privacy-policy URL on an authorized domain before an OAuth app can be
  published to Production (see 2.7.1), so the deployment provides both on
  `hisab.mazr3a.garden`: homepage `/`, privacy policy `/privacy/`. It
  describes the application's data and the rclone Google Drive backup
  connection (operator's own account, `FarmBackups` folder only, deletion
  on request, no advertising/analytics/tracking beyond the session cookie).
- `LoginRequiredMiddleware` exempts `/privacy/` alongside `/healthz/`, and
  tests in `apps/app_base/tests/test_health.py` pin the page as public at
  the fixed, prefix-free URL.

---

## 2026-12-17 — Backup fails fast on a dead Google Drive token (2.7.1)

### Fixed
- **`scripts/backup.sh` preflights the rclone remote** (`rclone lsf`) before
  snapshotting on any run that will upload, and in `--prune-only` mode. A dead
  OAuth token now fails the run in seconds — before the local copy — with the
  remedy in the message, instead of a generic `rclone copy failed` after it.
  Upload/check failures also name the intact local folder and how to upload
  it later.
- **Root cause of the 2026-12-15/16 failures**: the Drive OAuth app was left
  in `Testing` publishing status, whose refresh tokens expire after 7 days —
  token authorized 2026-12-07, last good upload 2026-12-14, `oauth2
  "invalid_grant" "Token has been expired or revoked"` from 2026-12-15 on.
  The fix is to publish the app to Production (unverified is fine for
  personal use) and *then* `rclone config reconnect gdrive:`; reconnecting
  while still in Testing only buys another 7 days.
- **`docs/guides/BACKUP_RESTORE.md`**: publishing the OAuth app is now a
  required setup step (with the greyed-out-button/branding workaround), a
  backfill command for local folders whose upload failed, an `rclone lsd`
  health check under "Prove it works", and a warning that with neither
  `MAILTO` nor `FARM_HEALTHCHECK_URL` set, failures are silent.

---

## 2026-12-15 — Query-result caching for reports and entity balances (2.7.0)

### Added
- **Database-query result caching** (`apps/app_base/cache.py`): report
  statements (`apps/app_report/reporting.py`) and the entity money
  aggregates (`balance_at` / `payables_at` / `receivables_at` /
  `profit_loss`) are computed once and then served from the cache until
  a committed ledger write invalidates them. Identical report/aggregate
  requests no longer re-run their dozen-plus aggregate queries.
- **Invalidation on write**: keys embed a `ledger` generation that
  `BaseModel.save()` bumps via `transaction.on_commit` for
  ledger-affecting models (transactions, operations, adjustments,
  invoice items, movement lines, products, expense lines, entities);
  hard deletes bump it through a `post_delete` receiver. A short TTL
  (`FARM_CACHE_TIMEOUT`, default 300s) is only a backstop.
  `sold_animal_profitability` stays uncached because its rows embed
  live model instances.
- **Backend**: shared file-based cache (`DJANGO_CACHE_DIR`, on the
  `/data` volume in Docker — all gunicorn workers share it, no new
  service or dependency). Tests default to the dummy backend for
  isolation; cache-specific tests opt into locmem. See
  `docs/guides/CACHING.md` for the design and the Redis upgrade path.

---

## 2026-12-15 — Entity operation list: end-of-day balance below each day's cards (2.6.0)

### Changed
- The gear menu's balance extra (2.5.0) now shows **one end-of-day balance
  per day instead of a balance after every operation**: the small muted
  line moved out of the operation card to below the day's cards (still
  fixed presentation, still page-local and unstored), labelled
  "End-of-day balance:". The value is the entity's cash balance at the end
  of that calendar day (`balance_at(day)` semantics over the full payment
  ledger), so same-day operations collapse into a single line and manual
  payments count on their own date. A day split across pagination pages
  shows its identical end-of-day balance under its last visible card on
  each page.

---

## 2026-12-15 — Entity operation list: gear menu with balance-after extra (2.5.0)

### Added
- **Gear ("Display extras") menu** at the top of the entity operation
  history — the first extra is **Show balance after operation**. When on,
  each row shows the entity's cash balance immediately after that
  operation: replayed over the full payment ledger in (date, pk) order and
  anchored at the operation's own creation payment, so values stay correct
  under filtering and pagination; operations that moved no cash at creation
  show the balance as of their date. The global `/operations/` list has no
  single entity balance, so the extra lives on the entity list only.
- The balance line's presentation is **fixed in the app** so it can never
  be mistaken for the operation Amount (big, bold, green/red, signed): it
  sits in the identity column under the counterparty/description, rendered
  small, muted grey, wallet icon and an explicit "Balance after:" label.
- The show/hide choice is **page-local only** — the script unhides the
  lines already rendered (hidden) in the page; nothing is stored (no
  localStorage, no query parameter), so a reload always starts hidden.

---

## 2026-12-15 — Operation lists: amount + description-similarity filters (2.4.0)

### Added
- **Amount filter** on both operation lists: an operator (`>`, `=` or `<`)
  plus a value in the filter card. The comparison runs against the
  *displayed* amount — stored amount plus/minus active adjustments, the
  value the Amount column shows — so `= 950` finds a 1,000 purchase that
  carries −100/+50 adjustments. Incomplete or invalid pairs (unknown
  operator, unparseable/non-finite number) are ignored, like the existing
  invalid-date handling.
- **Description similarity filter**: a free-text field that keeps
  operations whose description is *similar* to the typed words — each query
  word is fuzzy-matched against the description's words (case/punctuation
  folded, Arabic variants like ة/ه and diacritics unified), passing at an
  average score of 0.6, so typos such as "feed purchse" still find "Feed
  purchase for cattle". Rows keep the usual newest-first order.
- Both filters apply identically to the CSV/PDF/Markdown exports, and the
  export metadata block now records the amount comparison (e.g.
  `> 100.0000`) and the description query next to the counterparty.

---

## 2026-12-15 — Operation lists: counterparty filter + single Export menu (2.3.0)

### Added
- **Counterparty filter** on both operation lists (the entity history and
  the global `/operations/` list): a dropdown in the filter card, next to
  the date range, listing every entity on the other side of the scoped
  operations ("All counterparties" is the unfiltered default). On an entity
  list the selection matches the operation's other party; on the global
  list it matches either side. Unknown or malformed ids are ignored, like
  the existing invalid-date handling, and the selection survives pagination
  and is carried into exports. Every export's metadata block now records
  the selected counterparty next to the operation types.

### Changed
- The separate **Export CSV / Export PDF / Export Markdown** buttons on both
  lists are now items of a single **Export** dropdown button. The items
  remain submit buttons carrying the current filter form state (dates,
  counterparty, type badges), so exports still answer exactly the query on
  screen; Markdown stays entity-scoped only.

---

## 2026-12-15 — Arabic money amounts in form summaries no longer reversed (2.2.1)

### Fixed
- Arabic (RTL) money amounts in the accounting-adjustment summary
  (`/entities/operations/<pk>/adjustment-create`) rendered reversed — the sign
  was stranded after the currency symbol (`1,234.50 ج.م+`) — and two summary
  values were wrong. Root causes: (1) the `.money` / `.amount-total` rules used
  `unicode-bidi: plaintext`, which derives the paragraph direction from the
  first strong character, so the Arabic currency symbol (ج.م) flipped the
  amount back to RTL despite `direction: ltr`; both rules now use
  `unicode-bidi: isolate`. (2) The summary JS parsed the effective amount out
  of its rendered text, and the dots in `ج.م 500.00` corrupted the parse
  (`500.00` read back as `0.5`, so the new total was wrong too); the amount now
  travels in a locale-independent `data-effective-amount` attribute
  (`|unlocalize`), mirroring the payment form's existing pattern.
- The live-summary amounts in the similar forms now carry the `money` class so
  the fix applies to them: item adjustments (new total / delta / total delta),
  sale add-item (cost / P-L), evaluation (current price/value, delta preview),
  invoice formsets (row totals; grand totals already used `.amount-total`),
  the fund-balance snippet, the operation edit and write-off forms' hero
  amounts, and the purchase/sale invoice summary rows. The adjustment
  summary's JS class rewrite now keeps the `money` class as well.

### Added
- `apps/app_base/tests/test_money_bidi.py` guards the CSS isolation, the
  data-attribute handoff, and the `money` class on every live-summary span.

---

## 2026-12-15 — Operations lists: lazy "Show Items" modal + expandable descriptions (2.2.0)

### Added
- "Show Items" button on both operation lists (entity-scoped and global)
  for every operation carrying line rows — invoice items on invoice-driven
  operations (purchase, sale, stock events) and expense lines on expenses,
  reversed/reversal rows included. Clicking it opens a shared Bootstrap
  modal whose content is fetched on demand from the new
  `operation_items_fragment` endpoint (`<pk>/items/`), mirroring the
  operation detail page (adjustment-aware invoice lines / expense lines
  with the same totals). The lists themselves never load or count item
  rows: button visibility is type-based only
  (`Operation.has_line_items`), so no extra item queries run before a
  click.
- Clicking a truncated (>60 char) operation description on either list
  expands it in place to the full text (and collapses back); short
  descriptions stay plain text. No request involved — the full text is
  already rendered with the row.

### Notes
- Read-only throughout: the modal and the expand affordance only display
  existing rows, for writers and read-only users alike.

---

## 2026-12-14 — Basic Numbers page: plain project totals with drill-downs (2.1.0)

### Added
- `Basic Numbers` report page (`reports/<entity_pk>/basic-numbers/`, first
  card on the project report hub): one page of plain-language totals for a
  single project over the free date range — Total Sales, Total Purchases and
  Total Expenses on the accrual basis (gross + adjustment increases −
  adjustment decreases = net, reversal-aware), each with a companion cash
  line for what was actually received/paid in the range; purchases broken
  down by product nature and expenses by financial category. Range-end
  balances: Inventory Value (by nature, with quantities), Total Liabilities
  and Total Receivables (partitioned into counterpart components that
  reconcile exactly to `payables_at`/`receivables_at`), and Cash Balance.
  A guidance block at the top explains the accrual-vs-cash reading.
- Drill-down links preset the destination filters to the same range:
  sales/purchases/expenses open the entity operations list filtered by
  `types=` + `date_from`/`date_to`; cash lines open the payment-transactions
  page filtered by `type=` + `start`/`end`.

### Changed
- The payment-transactions page accepts optional inclusive `start`/`end`
  date filters (unparseable bounds ignored), so its totals match the Basic
  Numbers cash lines.

### Notes
- Contract recorded as R14 in
  [`docs/features/financial_reports.md`](docs/features/financial_reports.md)
  §3.9. Decrease adjustments are summed on their recorded (reversed)
  direction side. The by-nature/by-category breakdowns are supplementary
  (invoice items / expense lines) and can differ slightly from the ledger
  headline totals when financial adjustments land in the range — the page
  footnotes this.

---

## 2026-12-13 — Financial periods removed; date-range reports + books lock (2.0.0)

### Removed (breaking)
- `FinancialPeriod` model, period list/detail/close/ledger pages and URLs,
  and the `Operation.period` FK (with its auto-assignment, date-edit
  confinement, and reversal-period machinery). Reports no longer select a
  period row.
- Closed-period interval guards (`is_date_in_closed_period`) at every call
  site.

### Changed
- Reports are scoped by a free date range (`?start=&end=`, both inclusive,
  default all-time) with All time / This year / Last 12 months presets.
  `reporting.*` helpers and `Entity.profit_loss(start, end)` take plain
  dates; balance-sheet/cash-flow/equity formulas are otherwise unchanged.
- Entry-date protection is now two per-entity rules enforced at the model
  layer (`Entity.validate_writable_date`): entries cannot be dated before
  the entity's entry floor (`start_date`, else creation date) or on/before
  its staff-set books-lock date (`Entity.locked_through`, forward-only in
  the UI). Applies to Operations, Transactions, Adjustments,
  InvoiceItemAdjustments, InventoryMovementLines and write-offs, for both
  parties; virtual entities are exempt. An entry inside the locked zone
  cannot be re-dated out of it; metadata-only edits still work.
- `Entity.save()` no longer syncs an open period on activation/deactivation
  (activation is a plain data state now).

### Notes
- No data migration: period rows were derivable ranges (no entity in the
  local database had ever closed a period). Old `?period=` report links
  fall back to all-time; period page URLs 404.

---

## 2026-12-13 — Loan forgiveness (bad-debt write-off for loans)

### Added
- `SettlementKind.LOAN_BAD_DEBT_WRITE_OFF` and the non-cash transaction type
  `LOAN_BAD_DEBT_WRITE_OFF`: a creditor (Person or Project) forgives a loan
  through the same `app_settlement` document as sale/worker-advance write-offs
  — capped at the amount actually disbursed minus repaid minus already
  written off (an undisbursed loan has nothing to forgive), reason-required,
  closed-period guarded, reversible. See
  [`docs/features/settlement.md`](docs/features/settlement.md).
- The "Write off uncollectible" flow now appears on the Loan detail page;
  repayment after a partial forgiveness is capped at the unforgiven remainder,
  and the loan cannot be reversed while a forgiveness is active.
- `FinancialPeriod.outstanding_loan_credited` / `outstanding_loan_received`
  subtract forgiven amounts, so a forgiven loan leaves the period
  asset/liability.

### Changed
- `WorkerAdvanceWrittenOffMixin` generalized to `RepayableWrittenOffMixin`
  (shared by Worker Advance and Loan; the old name remains as an alias).

### Fixed
- Period write-off sums are reversal-aware (`_net_write_off_sum`): reversing a
  write-off now restores `outstanding_worker_advance_paid/received` and the
  loan equivalents (previously the single-sided period sums kept the
  write-off subtracted forever). Also translated a pre-existing missing
  Arabic string ("Remove row") so the i18n audit is strict-clean again.

---

## 2026-12-13 — Full-page review screenshots

- Review captures are now full-page (CDP `captureBeyondViewport`) instead
  of viewport-only crops, and the login screen is shot before
  authenticating (an authenticated visit redirects to the entity list,
  which had silently replaced the mobile shots).

---

## 2026-12-13 — Review screenshot capture for every screen

### Added
- Env-gated captures in the mobile suite (`FARM_UI_CAPTURE_ALL=1`): every
  probed screen (75, including wizard and project-setup steps) is shot at
  desktop and mobile into `test_screenshots/review/` with an `INDEX.md`,
  plus Arabic-mobile shots for the RTL subset. Files are gitignored and
  meant for manual visual review; regenerate anytime with the env flag.

---

## 2026-12-13 — Mobile-friendly pass complete (3d fixes, touch, RTL, 320px)

### Fixed
- Project-setup step indicator fits phones (labels hidden below `sm`,
  segments shrink); its Skip button no longer 403s (the JS-created form
  now carries the CSRF token).
- Quick-consume form fields wrap flexibly instead of fixed pixel widths;
  `inputmode="decimal"` added to quick-consume, item-adjustment, deferred
  movement, and category-limit inputs.
- Seven 320px overflows: entity-detail header/actions, stock-history
  summary badges, project/template form footers, category-edit footer,
  templates-list header, and reverse mirror-effect rows now wrap.
- Duplicated inline `<style>` blocks (option cards) consolidated into
  [`main.css`](static/css/main.css).

### Added
- Phase 4 coverage: formset row cloning, amount stepper, searchable-select
  tap-to-select, and note collapse driven on a phone viewport.
- Phase 5 coverage: Arabic (RTL) pages verified at 390px.
- Phase 6 coverage: all probed pages at 320px, custom 404, report print
  emulation, and the Django admin index at 390px.

### Fixed (test harness)
- `click_submit()` now skips the generic form's "Record & add another"
  button (added Nov 9), which redirected back to the create form and broke
  every generic-form UI flow; together with the earlier balance-assertion
  repair, the purchase/sale/birth/death/expense/one-shot/payable UI flows
  pass again. The expense test also now fills its expense-lines row (the
  form gained a lines formset after the test was written). The consumption
  UI test still fails at HEAD for an unrelated server-side reason (empty
  product choices).

---

## 2026-12-13 — Generic-form footer fixed; Phase 3d probed

### Fixed
- The generic create/edit form footers
  ([`generic_form.html`](apps/app_operation/templates/app_operation/generic_form.html),
  [`generic_edit_form.html`](apps/app_operation/templates/app_operation/generic_edit_form.html))
  wrap and grow their buttons full-width on phones instead of overflowing
  (measured 25–97px). This clears the last three tracked mobile overflows
  (create operation, expense, birth).

### Added
- Mobile probe coverage for Phase 3d: 20 simple-form routes, sale/purchase
  wizard drive-throughs checked at every step (steps, invoice, picker,
  add-item), the movement and deferred-movement forms, and a project-setup
  drive-through (steps 1–7).

### Findings (tracked, not yet fixed)
- Project-setup step indicator overflows to 472px at 390px on every step —
  recorded in `KNOWN_OVERFLOW` / `KNOWN_OVERFLOW_STEPS`.
- The setup wizard's Skip button 403s (its JS form has no CSRF token) —
  pre-existing, unrelated to layout.
- Quick-consume fixed pixel widths and 6 number inputs missing `inputmode`
  remain open items.

---

## 2026-12-13 — All HTML tables converted to lists/cards

Every app page table (39 of 41 `<table>` elements; the PDF export keeps its
print tables) is now responsive markup: aligned grid rows on desktop, labelled
cards on phones. No page scrolls sideways for tabular data any more.

### Added
- Record-list and key/value components in
  [`static/css/main.css`](static/css/main.css) (`.record-list`, `.record-row`,
  `.record-head`, `.record-label`, `.kv-row`) and report-list styles in
  [`_report_styles.html`](apps/app_report/templates/app_report/_report_styles.html).
  Rows are CSS grids at `md+` (desktop appearance preserved) and stack into
  labelled cards below it.

### Changed
- All ledgers and lists (payables, receivables, payment transactions, period
  ledger desktop view, stock history ×3, audit activity/trace/history,
  product detail ×4), all six financial reports, invoice/settlement/repayment
  summaries, nested adjustment tables, sale/purchase invoice item tables and
  the product picker now render as record lists.
- The inventory movement form's editable table became stacked item cards
  (same pattern as the invoice formset); its clone/remove JavaScript is
  class-based and unchanged in behaviour.
- Report print styles were rewritten for the grid rows; `@media print`
  behaviour (hidden nav, white background) is preserved.
- Mobile suite now asserts **zero** `<table>` elements on app pages instead of
  wrapper scrolling.

### Fixed (test harness)
- `assert_fund_balance` now checks the entity detail page with grouped
  formatting: the operation list hides balances of external funds
  (`shows_balance`), and amounts render grouped (`5,200.00`). This repairs
  the purchase/sale UI tests, which were failing on that assertion alone
  (verified against the pre-conversion tree). The consumption UI test still
  fails there for an unrelated server-side reason (empty product choices).

---

## 2026-12-13 — Bad-debt write-off (uncollectible receivables)

A new `app_settlement` document extinguishes a **financial** receivable that
will never be collected — an unpaid credit sale or an unrecoverable worker
advance — without cash movement and **without changing the operation's
declared/effective amount**. See [`docs/features/settlement.md`](docs/features/settlement.md).

### Added
- [`ObligationSettlement`](apps/app_settlement/models.py) with the closed
  `SettlementKind` catalog (`SALE_BAD_DEBT_WRITE_OFF`,
  `WORKER_ADVANCE_BAD_DEBT_WRITE_OFF`): immutable, reason-required, capped at
  the remaining collectible amount, closed-period guarded, and reversible
  through a counter-transaction.
- Two non-cash transaction types (`SALE_BAD_DEBT_WRITE_OFF`,
  `WORKER_ADVANCE_BAD_DEBT_WRITE_OFF`) flowing creditor → debtor. They enter
  the payables/receivables decrease buckets and the **cost** bucket, so gross
  income stays gross and the loss is a separate income-statement line.
- `SaleWrittenOffMixin` / `WorkerAdvanceWrittenOffMixin`: the collectible
  remainder is `total − settled/repaid − written off`, so after a partial
  write-off only the non-written-off amount can still be collected; a full
  write-off blocks collection until the write-off is reversed. The parent
  operation cannot be reversed (or hard-deleted) while a write-off is active.
- "Write off uncollectible" flow on the operation detail page
  (`record_settlement` / `reverse_settlement`), a write-off card with its
  reversal link, a "Written off (uncollectible)" row in the settlement summary,
  and Arabic translations.
- `FinancialPeriod.outstanding_worker_advance_paid/received` now subtract
  write-offs, so an unrecoverable advance stops appearing as an asset/liability.
- The `SALE_WRITE_OFF` adjustment type is hidden from the adjustment form;
  historical rows remain grandfathered (no migration rewrites posted history).

### Fixed
- P&L reversal handling: `_fund_transaction_sum` and `reporting._signed_by_type`
  matched reversal rows on the original direction only, but a reversal swaps
  source/target — the original's amount was never cancelled. Reversal rows are
  now matched on either side of the fund and subtracted, matching the
  documented policy (`docs/features/financial_reports.md` §6). This also makes
  reversing a write-off restore the reports to the pre-write-off figures.

---

## 2026-12-13 — Mobile-friendly list and detail pages

Phases 3a–3c of the mobile-friendly pass: auth/simple pages, lists, and
detail pages now render and behave on a phone.

### Added
- Mobile coverage for 35 routes, with assertions that each page actually
  rendered (no redirect, no 500) — a redirect secretly "fits" any viewport.
  Opt-in screenshots via `FARM_UI_CAPTURE_MOBILE=1`.
- Regression test for the audit trace payload rendering.

### Fixed
- `.min-w-0` was used in seven templates but never defined (Bootstrap has no
  such utility), so flex children could not shrink. Defining it removes the
  entity-list overflow and fixes truncation in entity detail, operation
  detail, note cards and the entity/fund prompt cards.
- [Audit trace](apps/app_audit/views.py): scalar payload values were iterated
  character by character, collapsing the value column to one letter per line.
  The view now normalises scalars to single-item lists.
- [Transaction detail](apps/app_transaction/templates/app_transaction/transaction_detail.html):
  the flow-direction row wraps instead of the type badge overlapping its label.
- [Operation action bar](apps/app_operation/templates/app_operation/snippets/address_bar.html):
  the header wraps and the grace-window delete form fills the row, so its
  reason input is usable on a phone.

---

## 2026-12-12 — Mobile-friendly shared components

Phase 2 of the mobile-friendly pass: the reusable pieces now behave on a
phone, so the pages that include them do too.

### Added
- [`templates/includes/pagination.html`](templates/includes/pagination.html):
  one pagination control for all ten paginated lists. Links use Django's
  `{% querystring %}` tag, so the current filters survive paging and `page` is
  replaced rather than duplicated; stock history's filters are now kept. The
  first/last controls hide on phones, where five windowed numbers plus
  previous/next already fill the screen at 44px targets. Notes and audit use
  the compact previous / "Page x / y" / next variant.
- `data-autofocus-desktop` plus a `base.html` check that only focuses on
  non-touch devices, so the product/template pickers no longer open the
  phone keyboard on load.

### Changed
- Related-view chips in
  [`templates/includes/navigation_row.html`](templates/includes/navigation_row.html)
  scroll sideways below `lg` instead of stacking; the Back button drops its
  oversized padding and long parent titles wrap.
- Create-form snippets: item quantity/price/total/remove columns rebalanced
  for 360px, expense category/amount fields go full width below `sm`, and
  long entity names break instead of stretching the prompt cards.
- Detail snippets: invoice totals, settlement summary and repayment summary
  tables gained `.table-responsive` wrappers; card header/footer action rows
  wrap on phones.
- [`static/js/searchable-select.js`](static/js/searchable-select.js): tapping
  outside closes the menu; blur-close is deferred so an option tap on iOS
  lands first; mobile autocorrect/capitalisation is off; touch options are
  44px rows and the menu shrinks to `40vh`.
- UI clause manifest registers the pagination test.

### Verified
- Mobile suite (7 tests) covers the expense and birth forms, purchase detail
  and populated pagination; pagination view suites (46 tests), existing
  desktop UI tests and `manage.py check` are green.

---

## 2026-12-12 — Mobile-friendly foundation: overflow probe + global shell

First two phases of the mobile-friendly pass: a browser probe that measures
overflow instead of eyeballing it, and a responsive shell that fixes the
shared layout all pages inherit.

### Added
- [`ui_tests/global/test_mobile.py`](ui_tests/global/test_mobile.py): every
  page pattern is loaded at a 390×844 phone viewport with a *populated* world
  (operations, loan, stock, stakeholders) and must not scroll sideways. A guard
  test injects a 600px element and proves the probe actually detects overflow.
- [`ui_tests/base.py`](ui_tests/base.py): `set_viewport()` (Chrome device
  emulation pinned to a width, with touch emulation so `(pointer: coarse)`
  applies), `reset_viewport()`, `layout_metrics()` and
  `assert_no_horizontal_overflow()`. The probe ignores `body`/`html` clipping
  and elements inside a horizontally scrolling wrapper. New env knobs:
  `FARM_UI_VIEWPORT`, `FARM_UI_CHROME_BINARY`, `FARM_UI_CHROME_PROFILE`.
- [`ai-plans/mobile-friendly-audit.md`](ai-plans/mobile-friendly-audit.md):
  template inventory, measured baseline, acceptance criteria, and the
  remaining phases.

### Changed
- [`static/css/main.css`](static/css/main.css): mobile content padding
  (`0.75/1.25/2rem` by breakpoint) with nested `.container` gutters removed on
  the narrowest screens; `.table-responsive` scrolls horizontally below 768px
  while desktop keeps `overflow: visible`; pagination wraps; inputs render at
  16px on phones (no iOS focus zoom); coarse pointers get 44px controls,
  buttons, page links and line-row heights; images are capped at 100%.
- [Flash messages](templates/base.html) move from inline styles to
  `.message-container` / `.alert-message` classes and become a full-width
  sheet on phones; desktop presentation is unchanged.
- UI clause manifest registers the mobile layout, navbar and probe tests.

---

## 2026-12-12 — Textareas follow the language you type

### Added
- [`static/js/textarea-direction.js`](static/js/textarea-direction.js): every
  `<textarea>` adopts its content's direction from the first letter typed —
  Arabic flips it to RTL, Latin to LTR, and an empty box falls back to the page
  direction. Leading spaces, digits and punctuation are skipped, so
  `123 مرحبا` stays RTL. Delegated on `document`, so formset-cloned rows are
  covered without re-initialisation.
- Matching `textarea[dir="rtl"|"ltr"]` rules in
  [`static/css/main.css`](static/css/main.css) align the text with its
  direction, and the script loads site-wide from `templates/base.html`.

### Changed
- Arabic pages no longer force English notes right-to-left (and English pages
  no longer force Arabic notes left-to-right): direction follows the content,
  per textarea.

---

## 2026-12-12 — Complete Arabic (ar) support

Completed the Arabic localization: every user-visible string is translatable,
RTL layout and typography are consistent, and locale formats follow the
project's Western-digit money convention.

### Added
- [`farm/formats/ar/formats.py`](farm/formats/ar/formats.py) plus
  `FORMAT_MODULE_PATH`: Arabic keeps Western digits with `1,234.56` grouping
  (matching the money filter and IMask inputs), uses Arabic month names, and
  accepts day-first dates in addition to ISO.
- Per-language currency symbol (`E£` / `ج.م`) through
  `apps.app_base.money.display_currency_symbol` and `settings.CURRENCY_SYMBOLS`.
- Self-hosted Cairo Arabic webfont ([`static/fonts/`](static/fonts/)) and an
  RTL font stack; numeric cells keep their monospace LTR treatment.
- [`docs/guides/I18N.md`](docs/guides/I18N.md): gettext workflow, code rules,
  formats and an Arabic accounting glossary.
- [`apps/app_base/tests/test_i18n.py`](apps/app_base/tests/test_i18n.py):
  catalog completeness, placeholder parity, Arabic formats, currency symbol and
  navigation-translation tests.

### Changed
- Navigation titles, breadcrumbs and related links are translatable. Per-view
  overrides are keyed by stable navigation keys instead of English labels, so
  they keep working in Arabic.
- `OperationType` labels are translated and readable (`Expense`, `Capital Gain`,
  ... instead of code-like strings).
- `TransactionType` labels replace the raw codes with readable
  `… — obligation / payment / collection / repayment / adjustment` labels,
  translated into Arabic.
- Wrapped the remaining user-facing Python strings (messages, validation
  errors, form labels/help texts, verbose names, report headings, audit
  reasons) and the remaining template text across all apps.
- The audit UI translates `reason_code`, `kind` and `status` at display time;
  the stored `reason_text` and the Markdown export stay English (evidence and
  machine contract).
- Error pages and the PDF export derive direction from
  `{% get_current_language_bidi %}` instead of hardcoding `ar`.
- JavaScript user text is passed from translated template attributes
  (`data-no-results`, quantity messages, note toggles).

### Fixed
- Export metadata crashed when joining lazy operation-type labels; labels are
  coerced with `str()` before joining.
- `{% trans %}` strings containing escaped quotes are now extractable, and the
  multi-line profitability note uses `blocktrans trimmed` so its msgid is
  stable.

### Verification
- Arabic catalog: **1,786 entries, 0 untranslated, 0 fuzzy**; `.po` and
  `.mo` committed together.
- `manage.py check` clean; app test suite passes (the Selenium UI suite is
  separate and was not run).

---

## 2026-12-12 — Workers can inject and withdraw cash

### Changed
- A person flagged **worker** now sees the **Cash Injection** and **Cash Withdrawal**
  actions in their entity's "New Operation" menu, alongside shareholders. Project
  Funding/ReFunding remain shareholder-only, so workers do not gain access to them.
- The operations already accepted any person at the model layer; this brings the
  UI gate in line with that contract.
- Operation specs `op_1_cash_injection.md` and `op_2_cash_withdrawal.md` §8 now
  record the `is_shareholder` **or** `is_worker` visibility rule.

---

## 2026-12-12 — Stock Transfer between projects (non-cash)

### Added
- New **Stock Transfer** operation (`OperationType.STOCK_TRANSFER`, slug
  `stock-transfer`) that moves an existing product — or a quantity of a
  commodity — from one project to another.
- A **non-cash** `STOCK_TRANSFER_ISSUANCE` transaction: the receiving project
  records the cost and an inter-project payable, the giving project records an
  income/credit and an inter-project receivable. No cash, payment, collection or
  external funding is created; fund balances do not move.
- Destination product copy for commodity batches and individually tagged
  animals. Individual animals keep their tag when it is free in the destination;
  a conflicting destination tag is rejected with a `next_tag` suggestion and the
  source tag is recorded for audit.
- New `Product.Status.TRANSFERRED` for a fully transferred-out product; the
  destination copy is `ACTIVE`, and a reversed transfer marks it `REMOVED`.
- Ownership-aware stock direction for transfers in `movement_delta`,
  `movement_state`, `portfolio`, `inventory_value`, stock-history filters and
  the animal-population report. Transfers are excluded from pending obligations.
- Reversal reverses both movement lines and the non-cash issuance implicitly,
  clearing the P&L and the intercompany balance. A later move of the transferred
  product blocks the reversal.
- Generic create page with source project, destination picker, on-hand product
  picker, quantity cap, carried-price rule and per-animal destination tag.
  “Stock Transfer” link in the operation menu and the stock card “Transfer”
  button.
- Stock events no longer expose invoice-item adjustments
  (`supports_item_adjustments = False`); the “Adjust Items” action is hidden and
  the view guard rejects them.
- Spec `docs/operations/op_16_stock_transfer.md`, plus `stock.md` and
  `financial_period.md` updates.

### Deferred (reporting completeness)
- Full-accrual income statement/COGS at consumption, equity `other_changes`
  presentation, the period-operations panel (`operations_in_period`), an
  optional `STOCK_TRANSFER_SETTLEMENT`, and mother-lineage remapping when the
  mother is transferred in the same operation.

---

## 2026-12-10 — Backups skip days with no business change

### Added
- New **`manage.py fingerprint`** command
  ([`apps/app_base/management/commands/fingerprint.py`](apps/app_base/management/commands/fingerprint.py))
  that prints a SHA-256 over every row of every business table, the applied
  migrations, and the media tree metadata. It deliberately ignores
  `app_audit_*`, sessions, the admin log and
  `app_base_user.last_login`/`updated_at`, so an ordinary login never looks
  like a business change; soft-deleted rows and M2M through tables are included.
- `scripts/backup.sh` now fingerprints before snapshotting and **skips the run**
  when the fingerprint matches the newest verified backup: it logs
  `no business change since farm-…`, writes
  `skip <timestamp> unchanged since farm-…` to `last-run.txt`, runs retention
  and exits. No snapshot, no `docker cp`, no upload.
- `~/farm-backups/.fingerprint` stores the algorithm, database/media hashes,
  folder name and whether the upload was verified. It is written only after
  `rclone check` passes, so a failed upload can never be skipped over.
- Safety rails: a full backup is forced when the newest one is older than
  `FARM_BACKUP_FORCE_AFTER_DAYS` (default 3), `--force` overrides once,
  `FARM_BACKUP_SKIP_UNCHANGED=0` disables the feature, and a fingerprint
  failure falls back to a normal backup instead of skipping.
- 14 tests in
  [`apps/app_base/tests/test_fingerprint_command.py`](apps/app_base/tests/test_fingerprint_command.py)
  covering business writes, soft deletes, group membership, migration rows,
  media changes, and the login/audit churn that must **not** change the hash.
- Documented the behaviour, environment variables and failure modes in
  [`docs/guides/BACKUP_RESTORE.md`](docs/guides/BACKUP_RESTORE.md).

---

## 2026-12-10 — Entity operation Markdown export for LLM notebooks

### Added
- New entity-scoped **Export Markdown** download
  (`/entities/operations/<pk>/export/md/`, URL name
  `operation_export_markdown_view`) that writes the filtered operation history
  as one `.md` file for NotebookLM-style tools.
- The document is self-describing and anti-hallucination oriented: it opens
  with a reading contract (only listed rows are ground truth, the table is an
  operation-header log rather than the ledger, filters make it a subset of
  history, `IN`/`OUT` are not profit/loss, reversals cancel in pairs, `—` is
  not zero, figures must be quoted exactly and answers must cite the operation
  ID and date).
- It also carries the export metadata, totals with their exact meaning, a
  table with operation IDs/type codes/paid/remaining, a status glossary, a
  glossary of the operation types present, and an explicit list of questions
  the file cannot answer.
- The Markdown builder lives in
  [`apps/app_operation/markdown_export.py`](apps/app_operation/markdown_export.py);
  the shared export rows now carry `operation_id` and `type_code` for citation.
- Added 21 tests across the document builder and the download view, and
  documented the format in
  [`docs/features/operation_export.md`](docs/features/operation_export.md).

---

## 2026-12-09 — Four-decimal money and invoice rounding tolerance

### Changed
- Every monetary amount and decimal quantity is now stored with **four** decimal
  places (`decimal_places=4`, `max_digits` + 2 to keep the integer range):
  `Operation` / `Transaction` / `Adjustment` / `ExpenseLine` amounts, invoice line
  and product unit prices, item-adjustment prices and quantities, movement
  quantities, capital-valuation values, and category limits. The precision lives
  in one place — `apps/app_base/money.py` — so a column can never drift from its
  twin in another table.
- `line_total()` rounds half-up to the new money quantum (`0.0001`) instead of
  cents, so `2000 × 16.385` records exactly `32,770.0000` with no difference to
  resolve (previously the price had to be rounded to `16.39`, leaving a 10.00 gap
  the wizard refused to submit).
- The invoice gate and `_validate_item_totals` share one configurable tolerance,
  `settings.INVOICE_ROUNDING_TOLERANCE` (default `0.05`, was a hard-coded `0.01`).
  The invoice page still shows the residual when there is one.
- Money display (`|money`, `FarmMoney`) renders a minimum of two and a maximum of
  four decimals with trailing zeros trimmed; CSV exports use four fixed decimals.
- Amount inputs accept four decimals (`step="0.0001"`); `IMask` derives its scale
  from the field's `step`, and quantity inputs with `step="1"` stay integers.

### Fixed
- SQL-side aggregates (`Sum`, `Case`) are rounded to the money/quantity quantum at
  every boundary (`effective_amount`, settled/repayment totals, payables,
  receivables, period totals, report sums, moved quantities). SQLite returns
  aggregates as floats, so a balance could previously carry residue such as
  `16.384999999999999` and fail an exact comparison.

### Docs
- Added [`docs/guides/MONEY_PRECISION.md`](docs/guides/MONEY_PRECISION.md)
  (precision constants, rounding boundaries, SQLite/PostgreSQL notes, migration
  steps) and updated the purchase/sale/financial-report specs.

---

## 2026-12-09 — Backup cron path fix

### Fixed
- Corrected the cron example: it used `/home/farm/farm-hisab/scripts/backup.sh`
  while the deploy user is `dr`, so the scheduled job pointed at a file that did
  not exist and failed silently. The docs now say `/home/<deploy-user>/...` and
  spell out how to confirm the path.
- Backup folders created by `docker cp` inherited the container's `755` mode,
  leaving the database world-readable on the host; `scripts/backup.sh` now runs
  `chmod -R go-rwx` on each new folder.
- Added the one-line scheduler check to the verification drill
  (`find ~/farm-backups/last-run.txt -mtime +1 -print`).
- Recorded the executable bit for `scripts/backup.sh`, `scripts/restore.sh` and
  `scripts/deploy.sh` in the repository (they were stored `100644`, so a fresh
  clone produced non-executable scripts and `./scripts/...` failed with
  "Permission denied").

---

## 2026-12-08 — Read-only accounts

### Added
- Read-only access for every authenticated non-staff account. Staff remain the
  only ledger writers; the capability is exposed as `User.can_write` /
  `User.is_read_only` and as the `can_write` template variable from
  `apps.app_base.context_processors.permissions`.
- `farm.middlewares.ReadOnlyMiddleware` rejects unsafe HTTP methods
  (`POST`/`PUT`/`PATCH`/`DELETE`) from non-staff accounts with a 403, except for
  the self-service allowlist in `READONLY_ALLOWED_VIEW_NAMES` (login, logout,
  language switch, own profile, password change, and notes).
- Password-change pages (`/auth/password/change/`, `/auth/password/change/done/`)
  with templates and links from the profile page and the user menu, available to
  readers and writers alike.
- `docs/guides/ACCESS_CONTROL.md` documenting how to create a read-only account,
  what it may still do, and how to add write flows safely.

### Changed
- Navigation drops create/edit/reverse/close links for read-only accounts
  (`apps.app_base.navigation.WRITE_VIEW_NAMES`), and templates hide ledger write
  controls behind `{% if can_write %}` across entities, operations, periods,
  inventory, adjustments, transactions and attachments.
- Existing tests that expected a non-staff POST to redirect now expect the 403
  from the middleware; the replayed-user fixture in the replay suite marks the
  operator as staff, matching an exported bundle.

### Testing
- New `apps/app_base/tests/test_readonly_access.py` covers the capability
  predicate, reader GET access, refused ledger writes (403), allowed
  self-service writes, staff access, and the hidden/shown UI controls.

---

## 2026-12-07 — Database Markdown export (NotebookLLM)

### Added
- `manage.py export_markdown` renders the whole database as a single Markdown
  document for NotebookLLM, which accepts Markdown but not SQLite or JSON
  files: one section per app, one table per model, foreign keys rendered as
  `Name (#id)`, money in the project currency, a derived financial snapshot
  (fund balance, payables, receivables, project P&L, periods) and an appendix
  mapping every choice code to its label.
- Admin index card **Database export → Download Markdown**
  (`/admin/export-markdown/`, staff only) serves the same document as a `.md`
  attachment, so no shell access is needed.
- Defaults mirror the command: audit rows (`app_audit`) and framework tables
  (`auth`, `admin`, `contenttypes`, `sessions`) are excluded, soft-deleted
  rows are skipped, password hashes and session payloads are never written.
- Switches: `--include-audit`, `--include-system`, `--include-deleted`,
  `--max-rows`, `--max-text`, `--stdout` and `-o/--output`
  (default `exports/farm-database.md`, git-ignored as a generated artifact).
- The document opens with **How the data fits together**, so an LLM reader
  does not have to infer the schema: layer map, source→target money flow,
  issuance-vs-payment semantics, the row-creation pipeline, a full
  relationship map (FK → parent, cardinality, when created), what each
  operation type writes, the definition of every derived figure, and explicit
  interpretation rules (ids are per-table, empty ≠ zero, stock events have no
  ledger rows, reversals must not be double-counted).

### Tests
- `apps/app_base/tests/test_export_markdown_command.py` (13 tests) and
  `apps/app_base/tests/test_admin_export.py` (5 tests): document shape,
  data-model section, credential hiding, audit/system/soft-delete filters,
  row/text limits, missing-table handling, stdout/output targets, admin link
  and staff-only download.

---

## 2026-12-07 — Notes (project / app-wide)

### Added
- New `app_note` app (`/notes/`) for free-text notes with two independent
  axes: **scope** (`project` — attached to one Project entity — or `app` —
  general) and **visibility** (`private` — author only — or `visible` — any
  logged-in user; staff see and edit every note).
- Notes list (`/notes/`) with text, scope and project filters, plus create and
  edit forms and a top-nav **Notes** link.
- Project detail page gains a **Notes** card with an inline create form and the
  notes the current user may read.
- Long bodies are excerpted at 240 characters on a word boundary and expand
  with a Bootstrap **Show more / Show less** toggle
  (`static/js/note-collapse.js`); the full body remains searchable.
- Admin registration through `SoftDeleteAdminGuardMixin`; no user-facing
  delete control (soft delete stays admin-only).
- `Entity._delete_auto_relations` now includes `notes`, so deleting a project
  soft-deletes its notes instead of blocking the deletion guard.
- Spec: `docs/features/notes.md`.

### Tests
- New `apps/app_note/tests/test_models.py` and
  `apps/app_note/tests/test_views.py` (27 tests): scope/project validation,
  visibility rules, truncation helpers, project-delete cascade, list/create/
  edit privacy, staff access, filters, inline project creation, no delete
  endpoint, and "Show more" rendering.

---

## 2026-12-07 — Sold-Animal Profitability report

### Added
- **Sold-Animal Profitability** report in the Financial Reports hub
  (`/reports/<entity_pk>/sold-animal-profitability/`) for project entities.
  It pools the scope's consumed products (all `CONSUMPTION` movement value at
  carried cost) and period expenses, splits that pool equally across every
  animal present in the scope, and reports each sold animal's primary profit
  (sale revenue − purchase cost) and adjusted profit (primary − its equal
  share). Summary cards, a per-sale table, and a per-animal table; the sold and
  retained shares reconcile to the pool.
- Scope selector: **All time** or any financial period (`?scope=all` /
  `?scope=<period_pk>`), defaulting to the open period.
- Reversal-aware throughout: reversed sale lines, consumption lines, and
  expenses are excluded.
- Spec: `docs/features/financial_reports.md` R13 (formula, scope, population,
  and the explicit "allocation, not a P&L restatement" contract).

### Notes
- Read-only: no model or migration changes. Purchases/expenses remain
  recognized in `profit_loss`; the new report allocates those existing costs.

---

## 2026-12-07 — Operation list CSV/PDF export

### Added
- **Export CSV** and **Export PDF** buttons in the filter card of both
  operation lists — the entity operation history
  (`/entities/operations/<pk>/list/`) and the global list (`/operations/`).
  They submit the current filter form, so the exported file answers exactly the
  query on screen (date range + operation-type badges, consumption still hidden
  by default) and always contains every matching row, ignoring pagination.
- Each file records the applied query: scope/entity, date bounds, effective
  operation types, the raw querystring, row count, generation timestamp and
  user, followed by the rows and IN/OUT/paid/remaining totals.
- CSV (`text/csv`, UTF-8 BOM, CRLF) with ungrouped decimals for spreadsheet
  math, and a server-rendered PDF (WeasyPrint, A4 landscape, repeated header,
  RTL-aware for Arabic).
- One audit-log line per download (`operations_exported | …`).

### Changed
- Operation-list filter parsing, queryset filtering, proxy casting and
  querystring handling moved to `apps/app_operation/filtering.py` so the list
  views and both exports share one implementation.
- Added `weasyprint` (and its pinned dependencies) to `requirements.txt`; the
  Dockerfile now installs Pango/HarfBuzz and DejaVu fonts.

### Tests
- New `apps/app_operation/tests/test_exporting.py` (row/status/totals/metadata
  builders) and
  `apps/app_operation/tests/views/test_views_operation_export.py` (download
  headers, applied filters, query recording, empty results, 404s, list
  buttons).

---

## 2026-12-07 — Full invoice-item description moved into the card body

### Changed
- The invoice-items page (`/entities/operations/<id>/invoice-items/`) keeps the
  truncated 15-word description in the darker card header and now renders the
  complete description in its own **Description** section at the top of the card
  body for items whose text was cut. The show/hide label was removed from the
  header.

---

## 2026-12-07 — Cost price and live P/L on the sale add-item page

### Changed
- The selected-product card body shows **Cost Price** (the product's carried
  unit cost) and **Total Cost** (cost price × current quantity) alongside
  Nature / Tracking / Unit / On Hand, instead of echoing the form's sale price.
  Total Cost updates live with quantity.
- The item form now shows a read-only **P/L** element — (sale price − cost
  price) × quantity — with the per-unit difference beside it, coloured green
  for a profit and red for a loss. It is display-only and submits nothing.

### Tests
- Updated `SaleAddItemViewTest` for the cost figures and added profit and
  loss cases plus the client-side refresh hooks.

## 2026-12-07 — Scheduled database + media backups to Google Drive

### Added
- **`scripts/backup.sh`** — the cron entry point on the docker host. It runs
  `scripts/snapshot.py` inside the `web` container (SQLite online backup API,
  so a live database is copied consistently instead of being torn by `cp`),
  verifies the copy with `integrity_check` and `foreign_key_check`, archives
  `media/`, writes `manifest.json` + `SHA256SUMS`, uploads the dated folder with
  `rclone copy` and confirms it with `rclone check`. Retention keeps
  14 daily + 8 weekly + 12 monthly runs locally and in Drive, always sparing the
  newest three; `--dry-run`, `--prune-only` and `--local-only` cover manual use.
- **`scripts/restore.sh`** — restores a backup folder (or a bare
  `db.sqlite3[.gz]`) into the stack: stops `web`, keeps the previous database as
  `/data/db.sqlite3.pre-restore-<stamp>`, drops stale `-wal`/`-shm`, restores
  media, fixes `app:app` ownership, restarts and waits for the healthcheck.
  `--check` verifies checksums, integrity and row counts without changing
  anything, so it doubles as the restore drill.
- **`docs/guides/BACKUP_RESTORE.md`** — host setup (rclone + personal-Gmail
  OAuth, cron line), retention table, day-to-day commands, restore runbook,
  failure modes.

### Notes
- The backup is the **whole SQLite file**, not `manage.py dumpdata`: a file
  snapshot restores users, permissions, migrations, soft-deleted rows and the
  audit trail in one step, while `loaddata` re-runs `full_clean()` per row and
  depends on an exactly matching code version. `dumpdata` stays an export tool.
- Backups are stored on the host (`~/farm-backups`) and off-site in Google Drive,
  unencrypted by design; the Drive account is expected to have 2FA.

---

## 2026-12-07 — Stock filtered by product template

### Added
- **Template filter on the stock page.** The Live Stock card now has a
  **Filter by template** button listing every product template that currently
  holds stock for the entity. Selecting one narrows the cards (and the text
  search) to that template's products; the choice survives pagination and can be
  cleared with **All templates** or **Reset**.

---

## 2026-12-07 — Three-row filter panel in the operation lists

### Changed
- The filter card on both operation lists (entity history and `/operations/`)
  is now laid out in three rows: the date range, the operation-type badges, and
  end-aligned **Reset filters** / **Apply filters** buttons. Filtering behavior
  is unchanged.

---

## 2026-12-07 — Current profit/loss including unsold stock

### Added
- **Current Profit & Loss report (incl. unsold stock).** The income statement is
  realized-only, so a stock-heavy project looks loss-making while its animals are
  still on hand. A dedicated report at
  `/reports/<entity>/current-result/` (report-hub card, navigation entry, period
  detail button) shows the **Change in stock value**, the
  **Current profit / (loss) incl. unsold stock** for the selected period, and a
  since-project-start result. The Income Statement links to it.
- Formula: `realized P&L + (inventory value at as_of − inventory value at
  start_date − 1 day)`, in `app_report.reporting.current_result()` /
  `lifetime_result()`.

### Changed
- The stock-inclusive result no longer clutters the Income Statement or Equity
  statement pages; those remain pure realized/accounting statements.
- The period list keeps its realized-only P/L column, and the period detail links
  to the new report instead of showing an inline current-result card.

### Fixed
- **Capital revaluation was not released when stock left.** A `ProductCapitalValuation`
  is now stored with the `valued_quantity` it was computed on, and
  `capital_delta` counts only the share still on hand. Selling/death/consuming a
  revalued animal no longer leaves a phantom inventory value (and overstated
  equity); a partially sold commodity batch keeps only its remaining share of
  the mark. Reversing the disposal restores the mark. Existing valuation rows
  are backfilled from their product's quantity.
- `Product.compute_valuation_delta()` (and the evaluation form preview) now uses
  the **physical** quantity on hand, so revaluing a partially sold batch does not
  compute the delta on the original registered quantity.

---

## 2026-12-07 — Operation-type badges in the operation lists

### Changed
- The operation-type filter on the entity operation history
  (`/entities/operations/<pk>/list/`) and the global `/operations/` list is now
  a row of toggleable pill badges instead of a checkbox grid. Every badge is
  selected by default **except Consumption**, so consumption rows stay hidden
  until the user explicitly selects that badge and applies the filter.
- The form submits a `types_filter` marker, so turning every badge off shows no
  operations instead of falling back to the default selection. Dates, **Apply
  filters**, and **Reset filters** keep working as before.
- Explicit `?types=...` links (bookmarks and pagination) keep selecting exactly
  the listed types; any `types` parameter still counts as an explicit choice.

### Added
- Tests cover the default badge state (all on except Consumption), explicitly
  selecting Consumption, all badges off, and the checked-state rendering.

---

## 2026-12-07 — Consumption hidden by default in the operation lists

### Changed
- The operation lists — the entity operation history
  (`/entities/operations/<pk>/list/`) and the global list (`/operations/`) —
  now hide **Consumption** rows whenever no operation type is selected in the
  filter card. Consumption is a high-volume feed/medicine write-off and no
  longer drowns the financial operations. Checking **Consumption** in the type
  filter brings the rows back, alone or together with other types, and a hint
  under the type filter states that the default hides them.

---

## 2026-12-07 — Full-description label on the invoice-items cards

### Added
- Each invoice item card on `/entities/operations/<id>/invoice-items/` now has a
  **Full description** label beside the truncated description in the card header
  when the text is longer than the 15-word preview. Clicking the label expands
  the complete description in place (Bootstrap collapse), mirroring the existing
  full-description toggle on payment and repayment rows. The label is translated
  (`الوصف الكامل` in Arabic).

---

## 2026-12-07 — Consumption create form: consumable picker, max allowed, one line per product

### Added
- The consumption create form (`/<project>/consumption/create`, the multi-line
  aggregator with **Add Item**) now lists **only** the project's consumable
  products — FEED/MEDICINE with `can_be_consumed=True` — that are physically on
  hand as of the form date. Options use a useful label
  (`"Feed Mix — 120.00 Kg available"`) instead of `Product object (N)`.
- Each option exposes the **max allowed** quantity: the qty input is capped
  (`min`/`step`/`max`), the available quantity is shown under the field, the
  carried unit price is prefilled (editable), and products already chosen on
  another line are disabled in the remaining dropdowns.
- Server-side selection guards: a row above the available quantity, a quantity
  off the template's minimum increment, or the same product on two rows is
  rejected before the operation is created (no partial write-off).

### Fixed
- Operation amounts computed from the generic create form now round each line
  to cents (`line_total`) before summing, so decimal quantities (e.g. `2.50 Kg`)
  no longer fail validation with "no more than 2 decimal places".

---

## 2026-12-07 — Stock view hardening: correct obligations, one quantity, fixed query cost

### Fixed
- **Phantom pending outbound after an internal-client sale.** `pending_items`
  summed every movement line of an invoice item, so the seller dispatch (−) and
  the buyer receipt (+) cancelled to zero and a fully delivered internal sale
  still reported `-qty` pending on both the seller's and the buyer's stock page
  (warning banner + a "Create Movement" button that could never succeed).
  Obligations are now computed per **inventory side** (PURCHASE buyer, BIRTH
  receiver, SALE seller, DEATH/CONSUMPTION writer) with only that side's
  movements counted — the same owner-aware rule already used by
  `build_movement_json` and the over-delivery guard. Counterparties (e.g. a
  vendor on a purchase, the buyer of an internal sale) no longer report the
  other side's contract as their own pending stock.
- **Contradictory quantity on the stock page.** The live-stock table printed the
  nominal `Product.quantity` (never updated by movements) while the card showed
  the movement-based quantity — e.g. "Qty 100 / Value 140" next to "70 Kg /
  140". The page now has a single, movement-derived quantity for both.
- **Future-dated movements hid present stock.** The old `net_qty > 0` filter
  ignored the as-of date, so a stock-out dated in the future removed a product
  that is physically present today. Presence now comes solely from the
  as-of-today portfolio.
- **Capital valuations leaked across periods.** `capital_delta` (and therefore
  `movement_state` / `inventory_value`) ignored `as_of`, so a valuation recorded
  mid-period retroactively changed a closed period's opening/closing inventory
  value. Capital valuations now honour their own date against `as_of`.
- **Quick consume accepted NaN / Infinity and non-positive prices.** Values are
  now required to be finite, and the unit price must be greater than zero,
  before the consumption pipeline starts.

### Changed
- Stock detail is now a **single paginated per-product card grid** (the
  duplicate cards-plus-table and the duplicated mobile list are gone). Cards
  show the movement quantity, unit price, current value, and per-product actions
  (view / evaluate / death / inline consume). A search with no matches shows
  "No products match your search." instead of "no stock".
- Stock reads use one batched queryset (`stock.portfolio_queryset`) with
  correlated subqueries instead of one `movement_state` call per product, and
  `pending_items` is a single annotated query instead of one traversal per
  invoice item/line. The stock page cost is now fixed (count + page + pending)
  rather than growing with the entity's products and history.
- Stock history paginates the movement queryset in the database; only the
  current page is classified for its IN/OUT label (previously the whole history
  was materialised in memory).
- Removed the now-unused `stock.portfolio_direction_q` and `_item_moved_qty`
  (replaced by `_movement_sign_case` / `_moved_qty_subquery`).

### Tests
- New coverage for the internal-sale/vendor-side obligation rules, capital
  valuations after `as_of`, movement-based quantity on the stock page,
  future-dated movements, the search empty state, card and history pagination,
  non-finite/non-positive quick-consume input, and query-count ceilings for both
  stock pages.

## 2026-12-07 — Round invoice line totals before matching the declared total

### Fixed
- Purchase and sale invoices now round each line amount (`quantity × unit_price`)
  half-up to 2 decimals before summing. Sub-cent fractions on many lines no
  longer accumulate into a false mismatch that pushed users to enter fudged
  prices to enable submit. The 1-cent tolerance is unchanged, and the difference
  row is coloured by whether it is accepted, with a note when a non-zero
  difference is just rounding.

### Tests
- Added per-line rounding tests to `PurchaseCreateFromSessionTest` and a new
  `PurchaseInvoiceViewTest` covering the totals, the tolerated 1-cent
  difference and a genuine beyond-tolerance mismatch.

## 2026-12-07 — Unit-price / total entry toggle on the purchase add-item page

### Changed
- The purchase add/edit item page now shows a read-only **Total** field that
  updates automatically from quantity × unit price. An **Enter total** action
  switches the form to total entry: the total becomes editable and the unit
  price is derived (total ÷ quantity) and disabled; the same action toggles
  back to unit-price entry. Purely client-side — the submitted payload and
  server-side validation are unchanged.

## 2026-12-06 — Mark already-added products on the sale stock picker

### Changed
- Rows for products already on the current sale invoice are highlighted and
  show an **Added** badge with an **Edit** action instead of **Add to Sale**, so
  the same product cannot be selected onto the invoice twice. The match is by
  product, based on the wizard's session items.

### Tests
- `SaleSelectProductViewTest.test_product_already_in_invoice_is_marked_and_not_addable`
  covers the highlight, badge, edit link and the absent add link.

## 2026-12-06 — Live unit price and total in the sale add-item header

### Changed
- The selected-product card header on the sale wizard's add/edit item page now
  shows the current **Unit Price** and **Total** (quantity × unit price). A
  small script refreshes both as the quantity or unit-price fields change,
  including through the formatted amount inputs and their +/- steppers.

### Tests
- Added `SaleAddItemViewTest`, covering the default add-mode header, the edit
  total from session values, and the live-refresh hooks.

## 2026-12-06 — Invoice-item link on the sale stock picker rows

### Changed
- Each row on the sale wizard's **Select Product from Stock** page now has an
  **Invoice Item** link to the purchase/birth invoice line that received the
  stock (the operation's invoice-items page, anchored at that item). Reversed
  inbound operations are ignored; rows without one show only **Add to Sale**.

### Tests
- `SaleSelectProductViewTest.test_row_links_to_originating_invoice_item` covers
  the row's invoice-item link and its anchor.

## 2026-12-06 — Client-side filter on the sale stock picker

### Changed
- The sale wizard's **Select Product from Stock** page now has a filter bar
  above the product cards: a search box (matches tag/ID, product name, Arabic
  name and sub-category), a **Nature** picker and a **Tracking** picker. Cards
  with no matching rows are hidden, and a live count plus an empty state and a
  **Clear** action are shown while a filter is active. Filtering is client-side
  only — it never reloads the page or changes the URL.

### Tests
- `SaleSelectProductViewTest.test_page_exposes_client_side_filter` covers the
  filter form, row/card hooks and the nature/tracking choices.

## 2026-12-06 — Unit and total price on the sale stock picker

### Changed
- The sale wizard's **Select Product from Stock** page
  (`/<project_pk>/sale/invoice/select-product/`) now shows each row's
  **Unit Price** and **Total** (unit price × available quantity). Individually
  tracked animals hold one head per row, so their total equals their unit price.

### Tests
- Added `SaleSelectProductViewTest`, covering a commodity row (10 × E£ 100 =
  E£ 1,000) and an animal row (1 × E£ 250 = E£ 250).

## 2026-12-06 — Searchable, alphabetically sorted category picker on expense lines

### Changed
- The financial-category dropdown on each **Expense** line is now ordered
  alphabetically by name and filters its options as you type (case-insensitive
  substring match). The picker supports mouse selection and keyboard navigation
  (↑/↓, Enter, Esc) and keeps the native `<select>` as the submitted control,
  so POST payloads and server-side validation are unchanged.
- Added the dependency-free `static/js/searchable-select.js`; the enhancement is
  re-applied to rows added through **Add Line** and works in the RTL layout.
- The description, category, amount and row buttons on an expense line now share
  one control height, so the line renders as a single aligned strip.

### Tests
- `ExpenseCreateViewTests.test_get_sorts_line_categories_alphabetically` covers
  the alphabetical ordering.
- `ExpenseCreateViewTests.test_get_marks_line_category_as_searchable` covers the
  searchable widget markup and script include.

---

## 2026-12-06 — Filterable product-template picker in the purchase wizard

### Added
- Added filters to the purchase invoice's **Select Product Template** page
  (`/entities/…/purchase/invoice/select-template/`): free-text search across
  name, Arabic name, sub-category and animal type, plus nature, tracking-mode
  and "requires Tag ID" filters. Filtering runs entirely in the browser — cards
  are shown/hidden in place, so the page never reloads and the URL stays clean.
- Added a live result count and a dedicated "no matches" empty state that is
  distinct from the "no templates assigned to this project" state, plus a
  clear-filters action.
- Shows each template's sub-category on its card to make the list easier to
  scan.

### Tests
- Added `test_views_get_purchase_select_template` covering the full-list
  rendering, the client-filter data attributes, both empty states and the
  expired-session redirect.

---

## 2026-12-05 — Every model is available in the Django admin

### Added
- Registered the previously missing project models in the Django admin:
  `User`, `ContactInfo`, `FinancialCategoriesEntitiesRelations`,
  `InvoiceItemAdjustment`, `InvoiceItemAdjustmentLine`, `InvoiceItem`,
  `InventoryMovementLine`, and `ReplayRun`.
- Registered every operation proxy (`PurchaseOperation`, `LoanOperation`,
  `CorrectionOperation`, …) with its own **type-filtered** admin view, so each
  operation type has a dedicated list instead of only the mixed `Operation`
  list.
- Added list columns, filters, search and date drill-down to the base
  `Operation` admin.

### Changed
- The custom `User` is registered with Django's `UserAdmin` plus the project's
  soft-delete guard.
- `ReplayRun` is a read-only admin surface; replay rows are written by the
  replay engine, not by users.

### Tests
- `apps/app_base/tests/test_admin_registration.py` asserts every project model
  (proxies included) is registered, every registered admin changelist loads,
  the proxy admins cover the right operation types, and the replay admin is
  read-only.

## 2026-12-05 — Fully-paid operations can be undone with their creation payment

### Fixed
- **The grace-window "Undo" no longer reports "payment activity" for an
  operation that was fully paid when it was created** (for example a Purchase
  from the World). The creation payment belongs to the operation's creation
  batch (`origin=AUTO`) and is removed together with the operation, its
  issuance and its other batch dependents.
- This closes the dead end where that payment could neither be deleted through
  the UI (soft delete is admin-only) nor reversed on its own (a
  World-counterparty payment must be reversed with the whole operation).

### Changed
- `Operation.hard_delete()` now blocks only payments recorded **after**
  creation (`origin=MANUAL`), instead of counting payment rows against a
  one-shot allowance.

### Tests
- Added hard-delete regression tests for a fully-paid World purchase, with and
  without received stock.

### Docs
- `docs/operations/op_9_purchase.md` §3.1 documents that the World purchase's
  creation payment is removed by the Undo.

## 2026-12-05 — Reversed and reversal operations reject new payments

### Fixed
- **The operation detail page no longer offers "Record Payment" (or "Record
  Repayment") on a reversed operation or on its reversal counter-document.**
  Both records are terminal: the original is void and the reversal owns no
  transactions, so a new cash movement against either is invalid.
- The "Accounting Adj." / "New Item Adj." actions are likewise hidden for
  reversed/reversal operations; their views already rejected the action, so the
  UI now matches the backend guard.

### Changed
- Added `Operation.accepts_payments` / `Operation.accepts_repayments` and used
  them in the detail templates and the payment/repayment views.
- `LinkedPaymentTransactionMixin.create_payment_transaction()` and
  `LinkedRePaymentTransactionMixin.create_repayment_transaction()` now raise
  `ValidationError` when the record is reversed or is a reversal.
- The payment/repayment endpoints redirect back to the operation detail with a
  warning instead of rendering a form for a terminal operation.

### Tests
- Added detail-view, payment/repayment-view and loan-reversal tests covering
  reversed originals and reversal counter-documents.

## 2026-12-05 — Backdated operations check the balance on their own date

### Fixed
- **A backdated operation/payment is now balance-checked against the funds
  available on that date, not against today's balance.** Previously
  `Entity.can_pay()` always used `Entity.balance` (balance as of today), so
  money received *after* the operation date could fund a past entry, while
  later outflows could wrongly block one.

### Changed
- `Entity.can_pay(amount, as_of=None)` gained an optional date: real internal
  funds are checked with `balance_at(as_of)`, defaulting to today when omitted.
  The inactive/virtual/external rules are unchanged.
- `LinkedPaymentTransactionMixin.create_payment_transaction()` passes the
  payment date, so creation-time payments are checked at the operation date and
  later manual payments at their own (possibly backdated) date. The
  "Insufficient funds" message reports the balance as of that date.
- Create-time guards in **Internal Transfer**, **Worker Advance**, **Project
  Funding** and **Project Refund** call `can_pay(..., as_of=self.date)` and
  report the balance date in the error message.
- Metadata/date edits still do not re-run the balance check (the
  `clean_on_create()` policy is unchanged).
- Specs updated: `docs/entities/entity_1_lifecycle.md` and
  `docs/operations/op_2`–`op_10`.

### Tests
- `apps/app_operation/tests/test_balance_check_dates.py`: `can_pay` as-of
  semantics; a backdated Internal Transfer / Cash Withdrawal is rejected when
  only later inflows would cover it; a backdated manual Loan payment is checked
  at its payment date and accepted when that date had sufficient funds.

---

## 2026-12-05 — Metadata edits no longer re-run create-time fund checks

### Fixed
- **Editing an operation's description/date no longer fails with an
  "Insufficient funds" error.** The payer fund has already been debited by the
  operation, so re-running the create-time balance guard on a metadata save
  rejected valid edits (notably Worker Advance and Internal Transfer, whose
  proxies checked unconditionally in `clean()`).

### Changed
- Added `Operation.clean_on_create()`, invoked from `clean()` only for a new,
  non-reversal row (`_state.adding` and no `reversal_of`). Create-only
  preconditions belong there; always-valid invariants stay in `clean()`.
- Moved the payer-balance checks of **Worker Advance**, **Internal Transfer**,
  **Project Funding** and **Project Refund** into `clean_on_create()` (the
  latter two replace their local `if self.pk` guards). Reversal clones skip the
  hook, and existing insufficient-funds tests still fail creation as before.
- Added `Operation.update_metadata(description=..., date=...)`: the single
  supported post-creation edit path. `OperationUpdateView` now delegates to it,
  so financial fields are structurally unreachable from the edit view.
- Invoice-item validation now runs only when the operation row is created, not
  on later metadata saves.
- Specs updated: `docs/operations/op_3_project_funding.md`,
  `op_4_project_refund.md`, `op_5_internal_transfer.md`,
  `op_7_worker_advance.md`.

### Tests
- Regression tests create each of the four operation types for the payer's full
  balance (leaving the fund at zero), then update description/date through
  `update_metadata()`; balances and ledger must stay unchanged.
- View-level regression posts a description edit on a Worker Advance whose
  project fund is already drained and expects a redirect plus the saved text.

---

## 2026-12-05 — All-entities operation list at `/operations/`

### Added
- **Global operation list**: `/operations/` now renders every non-deleted
  operation regardless of the entities involved. It keeps the entity history's
  date-range and operation-type filters, date grouping, settlement summary and
  pagination, and links each row to the existing operation detail/edit views.
- The page has **no navigation entry**; it is reachable by URL only.
- `operation_list_view`'s filter parsing and date-header annotation moved to a
  shared mixin used by both the entity-scoped and global lists.
- Tests for multi-entity visibility, soft-delete exclusion, date/type filters,
  filter-preserving pagination and invalid page fallbacks.

---

## 2026-12-05 — Corrections accept Person entities

### Changed
- **Correction Credit / Debit now target a Person or Project fund** (previously
  Project-only), while the System side stays fixed:
  - Correction Credit: `system → person/project`;
  - Correction Debit: `person/project → system`.
- `CorrectionOperation.clean_source()` / `clean_destination()` accept
  `is_person or is_project` on the real-entity side and raise
  `"… must be a Person or Project entity."` otherwise (World and other types
  remain rejected).
- `TransactionType` entity-type contract for all four correction types now
  allows `person or project` against the fixed System counterpart.
- Person corrections reuse the same one-shot, category-less, balance-exempt
  semantics: a Correction Debit may drive a person's fund into deficit.
- Specs updated: `docs/operations/op_11_correction.md` (identity, money flow,
  validation/effect branches, period/entity contract, UI, branch catalog, test
  matrix) and `docs/features/financial_reports.md` (P&L scope note; person
  equity `other_changes`).
- Tests: person destination (credit) and person source (debit) happy paths,
  plus World rejection on both sides.

---

## 2026-12-05 — Custom user model (BaseModel-backed)

### Added
- **`apps.app_base.User`** — the project now uses a custom user model,
  `AbstractUser` + `BaseModel` (`AUTH_USER_MODEL = "app_base.User"`), so users
  get the same soft delete, audit timestamps, validated saves and journaling
  as every other record.
  - `objects` is an active-only manager: a soft-deleted user can no longer
    authenticate (login, admin and `get_by_natural_key` all route through it);
    `all_objects` keeps every row for audit and replay.
  - `username` stays database-unique, so a soft-deleted username remains
    reserved — rename the deleted user before reusing the name.
- **Replay support for the user model**:
  - export reads users through the configured model, excludes soft-deleted
    users and carries `created_at` / `updated_at`; user save rows are skipped
    in traces and prelude (the legacy `auth.user` alias included);
  - replay restores the source timestamps on user create, reconcile and the
    final `is_active` save;
  - the comparator resolves the user table dynamically and, with
    `accept_user_table_swap`, notes the legacy `auth_user` → `app_base_user`
    migration instead of reporting missing tables;
  - `verify_replay_roundtrip --bundle PATH` replays an existing bundle for
    step 1, for bundles exported under the old schema.
- **`apps/app_base/tests/test_user_model.py`** — manager pairing,
  authentication of soft-deleted users, unique usernames and timestamps.

### Changed
- `apps/app_base/forms.py` resolves the user model with `get_user_model()`.
- Migration `app_base/0001_initial` creates `app_base_user`; migrating an
  existing `auth_user` database is done with the replay engine, not a schema
  migration.

## 2026-12-05 — Entities & operations HTML dump

### Added
- **`scripts/export_operations_entities.py`** — a standalone, read-only
  exporter that reads the farm SQLite database with the standard library (so it
  works against the pre-user-migration `db.sqlite3`, whose officer FK points at
  `auth_user`) and writes a self-contained HTML report of every entity and
  operation.
- The report includes summary cards, entity role flags and inbound/outbound
  operation counts/sums, per-operation source/destination/officer/period/
  category resolution, a per-type totals table, and client-side search and
  filters. Soft-deleted and reversal rows are marked when present.
- Usage: `python scripts/export_operations_entities.py [db.sqlite3] [out.html]`
  (defaults to `db.sqlite3` → `operations_entities.html`). The generated data
  file is intentionally left untracked.

## 2026-11-25 — Replayable timestamps (export/replay copies the original stamps)

### Changed
- **`BaseModel.created_at` / `updated_at` no longer use `auto_now_add` /
  `auto_now`.** They are plain columns with `default=timezone.now` (and
  `editable=False` so they stay out of forms and skip validation):
  `created_at` is filled only at creation, and `BaseModel.save()` re-stamps
  `updated_at` on every update (partial saves via `update_fields` included).
  Because the fields are ordinary writable columns, the replay engine can
  write the source database's original values back.
- The export/replay pipeline now **copies `created_at` / `updated_at` /
  `deleted_at` from the old database to the new one**:
  - save entries carry the journaled timestamps; the replay installs them as
    a per-request queue (`apps.app_base.timestamps`) that `BaseModel.save()`
    consumes save-by-save (proxy models match on their concrete label, and
    kind drift — a pre-journal row logged as ``update`` — falls back to
    model-only matching);
  - the replayed provenance `ActionTrace` is pointed back at the source
    trace time so re-exports reconstruct wizard sessions with the same
    "rows that existed when the trace ran" filter;
  - seed rows carry their timestamps in the bundle and are patched onto the
    freshly seeded target rows (raw SQL, formatted the way Django's SQLite
    backend stores datetimes);
  - prelude rows keep their timestamps — a soft-deleted prelude row is now
    recreated already-soft-deleted instead of live.
- Reversal counter-documents no longer clone the original's timestamps (the
  clone in `_get_reverse_kwargs` was previously masked by `auto_now`); they
  get their own fresh stamps.
- The roundtrip comparator **now compares the three timestamp columns** in
  both steps (step 2 remains byte-identical), and the operation-id map
  verifies timestamps per pair. Old bundles without the new keys still
  replay exactly as before (format stays v1).

### Verified
- Live roundtrip re-verified with timestamps compared: **29/29 tables in all
  three comparisons** — the replayed database carries the source's exact
  `created_at` / `updated_at` / `deleted_at` values, seed rows included.

---

## 2026-11-25 — Batch numbers and origins on auto-written rows

### Added
- **`batch_number`** on Transaction, InvoiceItem, ExpenseLine,
  ProductCapitalValuation, InvoiceItemAdjustment(+Line): the write-event
  number scoped to the parent (operation or adjustment) — rows created by
  one action share the number (1, 2, 3, ...), a lone row is a batch of one.
- **`origin`** (AUTO/MANUAL) on the same tables plus InventoryMovementLine
  (which keeps `group_key` as its batch column): AUTO = written by the
  action that created the parent, MANUAL = any later action (payments,
  repayments, deferred movements, reversals, item adjustments).
- Both columns are assigned implicitly by the creating code (defaulted in
  `full_clean()`, shared per event via `next_batch_number()`/the creation
  formset) so the values are replay-deterministic. Existing rows are
  backfilled from the provenance journal — origin via the create-SaveLog
  trace vs the parent's creation trace (orphaned creations that the parent
  action then updated count as AUTO), batch one per trace — because
  `created_at` does not cluster per event (each save stamps its own
  microsecond, verified on the live data).
- `Transaction.create`/payment/repayment flows and the purchase/sale/
  expense/capital-valuation creation sites pass the shared batch and
  `AUTO`; issuance + one-shot payment share one batch through a stashed
  event batch on the parent.

### Changed
- Re-verified the live roundtrip with the new columns: 29/29 tables in all
  three comparisons (step 2 byte-identical, ids included) — the backfill
  equals what the replay assigns.

---

## 2026-11-25 — Seamless user export/replay

### Changed
- **The bundle `users` section is now the single source of truth for user
  state.** Replay reconciles *existing* users (e.g. the seed-created
  admin/officer) to the bundle instead of only noting differences: identity
  fields, `is_staff`/`is_superuser`, groups and permissions are applied —
  including removals, so a group or permission revoked in the source is
  revoked on replay too.
- **Admin user-management traces are skipped on export** ("user state is
  covered by the bundle's users section") — replaying the admin add/change
  forms would collide with users already created from the section, and
  their captured password fields are redacted. The export warns when such
  traces are skipped and points to `--users all`.
- **Deactivated actors still replay**: `is_active` is forced active while
  traces replay (an actor may have been deactivated *after* their last
  action) and the bundle's final flag is applied once the traces are done.
- Replay reports now note recreated users without a password hash
  ("reset their passwords after the replay"); `--users all` is documented
  as the migration mode that preserves every user (command line, admin or
  seed), with passwords never exported by default.

---

## 2026-11-22 — `--dumpdata` output for external comparison

### Added
- **`verify_replay_roundtrip --dumpdata`** — the roundtrip pipeline now also
  runs `manage.py dumpdata` (JSON) on each of the three databases and keeps
  the results in the work directory:
  - `roundtrip-db1.json` — the source database,
  - `roundtrip-db2.json` — the step-1 replay,
  - `roundtrip-db3.json` — the step-2 replay.
  The dump files are kept even without `--keep` (they are the deliverable;
  the intermediate databases and bundles still clean up). For an external
  diff tool the clean pair is db2 vs db3 — byte-identical business data, the
  only differences being the fresh session keys and provenance rows
  (`new_shape` snapshots with embedded replay timestamps, `duration_ms`,
  `ReplayRun` metadata). db1 additionally carries the documented hard-delete
  id ripple and the file-upload rows.

---

## 2026-11-20 — Two-step replay verification (roundtrip test)

### Added
- **`manage.py verify_replay_roundtrip`** — the two-step replay test:
  - Step 1 exports the current database, replays the bundle into a fresh
    migrated+seeded database and compares the two row by row.
  - Step 2 exports the replayed database, replays it into a third database
    and compares all three pair by pair.
- **`app_replay.compare`** — a raw-sqlite3 row-by-row comparator. Step 1
  accepts only the documented differences: timestamps (replay time),
  auto-increment shifts from grace-window hard deletes (an operation-id map
  built by pairing operations in creation order realigns the `operation_id`
  columns, `transaction.object_id` and the id-embedding
  `transaction.description` texts), `app_entity_entityfile` (file-upload
  traces are skipped on export), the fresh `auth_user` credential/date
  columns, and the provenance tables. Step 2 compares ids as well and must be
  byte-identical — the replayed database has no gaps, no skipped traces and
  no file-upload rows, so replay-of-the-replay is a fixed point.
- Guards: a database whose journal contains `replay_prelude` rows aborts the
  pipeline instead of silently dropping them, and step 2 requires the
  replayed database to export with zero skips.
- Intermediate files live in `tmp/` and are removed on success (`--keep` to
  retain them, `--db1` to verify a different source database).

### Changed
- Applied the previously pending `app_replay` migration to the development
  database (content type + permission rows only), closing the last
  environment-only `auth_permission` difference between a database and its
  replay.

---

## 2026-11-20 — Deterministic movement batch numbers

### Changed
- **`InventoryMovementLine.group_key` is now a per-operation batch number**
  instead of a random 8-hex string: `PositiveIntegerField`, not null, lines
  created in one submission share the number (1, 2, 3, ... within their
  operation) and a line created on its own is a batch of one. A missing
  number is auto-assigned in `full_clean()` (`next_batch_number()`), so every
  line always belongs to a batch. Migrations 0020/0021 backfill existing rows
  and make the column non-null (production data had no unnumbered lines).
- The batch-reverse URL now scopes by operation:
  `/movement-lines/batch-reverse/<operation_pk>/<group_key>/`, so two
  operations can both have a batch "1" without ambiguity.
- Batch numbers are replay-deterministic (assigned in action order, per
  operation, unaffected by the grace-window hard delete), which removes
  `group_key` from the differences between a database and its replay.

---

## 2026-11-20 — Audit replay engine (schema migration without dumpdata/loaddata)

### Added
- **`app_replay`**: a new engine that exports the provenance journal into a
  portable, checksum-sealed JSON bundle (`farm.audit-replay` v1) and replays it
  through the real HTTP stack into a fresh database, so a schema change can be
  migrated by rebuilding the DB (migrate + seed + replay) instead of
  `dumpdata`/`loaddata`. The audit app records facts; the replay app owns
  policy, keeping a one-way dependency (`app_replay` → `app_audit`).
- **`manage.py export_action_traces`** builds the bundle: seed fingerprint
  (from orphan `SaveLog` rows, scoped to seed-owned models), user accounts
  (password hashes opt-in via `--include-password-hashes`), "prelude" rows for
  objects that untraced actions created, and the chronological list of
  replayable traces with reconstructed wizard sessions (project setup,
  purchase/sale). Failed, file-upload, admin (opt-out via `--exclude-admin`)
  and hard-deleted traces are exported as `skipped` with a reason.
- **`manage.py replay_action_traces`** re-submits every captured action
  (remapping source primary keys through natural keys, creating users/prelude
  rows, replaying wizard sessions) and verifies each trace by pairing its new
  `SaveLog` rows with the source ones; a mismatch reports the form errors.
  `ReplayRun` rows record each run. `--dry-run`, `--limit`, `--from/--to`,
  `--stop-on-error`, `--skip-unsupported`, `--allow-existing`, `--run-seed`.
- Verified end-to-end against the live database: 111 traces replayed, 6
  skipped (3 file uploads, 3 hard-deleted), 0 failed; the replayed database
  matches the source on every business field across all models.

### Changed
- **Audit redaction**: `serialize_instance` now masks credential-named fields
  (`password`, `token`, `secret`, ...) with `<redacted>` at capture time, so no
  `SaveLog` — and no exported bundle — ever contains a secret.
- Replay timestamps are replay time, not source time (accepted drift), and the
  replay generates fresh provenance: historical `SaveLog` rows are never
  imported as live rows; the bundle file is the archive.

---

## 2026-11-18 — Test media isolation

### Fixed
- **Tests no longer pollute `media/`**: test-mode settings now point
  `MEDIA_ROOT` at a throwaway `tempfile.mkdtemp()` directory, so uploads made
  by the test suite are discarded with the test database instead of
  accumulating in the real media tree on every run. A new
  `apps.app_base.tests.test_settings` guard asserts that `MEDIA_ROOT` stays
  outside `BASE_DIR` during tests.
- Pruned 184 orphaned uploads (`note_*.txt`, `pic_*.png`, `receipt_*.txt`) left
  behind by earlier test runs; the three files still referenced by
  `EntityFile` rows were kept.

---

## 2026-11-17 — Operation list filters and date grouping

### Added
- **Operation list filters**: the entity operation history now has a top filter
  bar to restrict by a **date range** (`date_from` / `date_to`) and by one or
  more **operation types** using an individually checkable checkbox list.
  Active filters are preserved across pagination, and a **Reset filters**
  button restores the full history.
- **Date separators**: the list is grouped by year, month and day with thin
  separator rules plus a muted label for each level (year, then month, then
  day). Operations render as individual cards with thin spacing between them,
  so long histories are easier to scan.

---

## 2026-11-17 — Expense line items (batch expense entry)

### Added
- **Expense lines**: an expense operation is now created from one or more line
  items — each with a description, a financial **category** and an amount. The
  operation amount is the sum of its lines, so related low-amount expenses are
  recorded, paid and listed as a single obligation ("one row").
- New `ExpenseLine` model (operation / description / category / amount; the
  operation and amount are immutable after save) with a dedicated
  `ExpenseCreateView` + `ExpenseLineFormSet` at `/<project>/expense/create`
  (add/remove rows, live grand total). The expense detail page shows the lines
  table with per-line categories.
- Line integrity: at least one line is required, each line amount is positive,
  the line total must equal the operation amount, and lines are saved
  atomically with the operation (an invalid line rolls back everything).
- The grace-window hard delete ("Undo") now removes the expense lines together
  with the fresh operation.

### Fixed
- The expense create page no longer pre-fills every previously recorded expense
  line. The unbound model formset defaulted to `ExpenseLine.objects.all()` (an
  unbound model formset counts its queryset as initial forms), so existing
  lines — with their pks — were rendered as starting rows and subsequently
  rejected on save (`This field is required.` / immutable line). The view now
  builds the formset with an empty queryset, and the submitted management
  counters are normalized (`INITIAL_FORMS = 0`) as a guard.
- Grouped-line rows are numbered from the last row's own index, so cloning a
  row after adding/removing rows never reuses formset names, and the live grand
  total reads amounts through `AmountInput` (masked values).

### Changed
- `ExpenseOperation.has_category` is now `False`: the operation-level category
  was replaced by per-line categories (the `Operation.category` FK remains, and
  legacy/model-level expenses keep it). The expense create form no longer shows
  the operation-level category dropdown.

### Spec
- `docs/operations/op_8_expense.md` updated to contract v3 (line-itemized).


## 2026-11-17 — Audit trace written on first save (rollback-safe)

### Changed
- `ActionTrace` is no longer created eagerly at request start. The middleware now
  stashes a pending draft (actor, path, resolved view name and URL kwargs,
  sanitized payload) and the row is flushed the **first** time the request writes
  a tracked row, inside the same transaction as that business write. Requests
  that never write anything (failed validation, guard rejections, session-only
  wizard steps) leave no trace, and a rolled-back write takes its trace with it.
- `BaseModel.save()` now runs validate → save → provenance record → post-save
  tasks inside one `transaction.atomic()`, so the business row, its `SaveLog`
  and the flushed `ActionTrace` commit or roll back together. A failed audit
  write fails the whole save instead of silently diverging from the data.
- Added `ActionTrace.view_kwargs` (the resolved URL kwargs) and the resolved
  view name is now stored on every trace — the groundwork for exporting and
  re-feeding user actions into a fresh app.


## 2026-11-16 — UI cards/filters, payable advances/loans/transfers, file uploads

### Added
- **Entity list**: entities are now shown as a responsive grid of cards on all
  screen sizes, with quick All / Persons / Projects filter pills in the head
  bar (the advanced filter dropdown and search remain).
- **Operation list**: each row shows a cropped description (60 chars).
- **Loan disbursement at creation**: the loan create form now offers a full or
  partial disbursement at creation, like the expense form (`can_pay=True`,
  `is_partially_payable=True`); the loan remains payable in tranches through
  the existing payment flow. Each payment is balance-checked against the lender
  fund.
- **Operation attachments**: files and images (invoice scans, receipts, …) can
  be uploaded to any operation from its detail page (`OperationAttachment`,
  `operation_attachment_upload` / `operation_attachment_download`).
- **Entity files**: persons and projects accept uploaded files with a title
  and date (`EntityFile`, `entity_file_upload` / `entity_file_download`);
  images render inline and every file can be downloaded.
- Uploads are validated by `apps.app_base.uploads` (extension whitelist,
  10 MB cap) and served through authenticated download views.

---

## 2026-11-16 — Grace-window hard delete for operations

### Added
- `Operation.hard_delete()` lets the **creating officer** permanently remove
  their own operation — together with its creation-batch dependents (ledger
  transactions, invoice items, inventory movement lines) — within
  `OPERATION_DELETE_GRACE_HOURS` (default 24, env-overridable) of creation.
  The delete is rejected once any later activity exists: adjustments, item
  adjustments, capital valuations, payments beyond the creation batch,
  repayments, or reversal links. Rows are removed leaf-up through Django's
  deletion `Collector` inside one atomic block, with the DB-level `PROTECT`
  constraints as the final backstop; a dedicated audit line is written before
  the rows disappear.
- New `operation_hard_delete_view` endpoint plus an **Undo** button on the
  operation detail page, shown only while the window is open for the
  operation's own officer.

---

## 2026-11-16 — Operation date edits constrained to the assigned period

### Added
- The operation edit form's date field is now bounded by the operation's
  assigned financial period: the input carries `min`/`max` constraints from the
  period's start/end dates (`OperationUpdateView._date_bounds`,
  `generic_edit_form.html`).
- `Operation.clean()` now guards date edits on existing operations: the new
  date must stay inside the assigned (immutable) period, and any date edit is
  rejected once that period is closed. Description edits remain allowed
  regardless. The edit view parses the posted date and surfaces friendly
  validation errors.

### Fixed
- Removed the misleading "sync date to linked transactions" claim from the
  edit view; ledger entries keep their own recorded dates.

---


## 2026-11-09 — Record & add another on operation create forms

### Added
- The generic operation create form (shared by all simple operation types,
  including birth and death) now offers a secondary **Record <label> & add
  another** button alongside the primary **Record <label>** action. It records
  the operation and returns to a fresh create form for the same operation
  type/entity, so several operations can be entered without navigating back
  each time (`OperationCreateView._create_operation`).

---


## 2026-10-18 — Navigation hides virtual/external entities; stakeholder tabs

### Changed
- The operation-detail navigation bar no longer links to **World**, **System**
  or **external** (non-internal) counterpart entities: neither the
  "Source/Destination Entity" link nor the per-entity operations-list link is
  rendered for them. Only real internal entities are navigable
  (`_is_navigable_entity` in `apps/app_operation/views/detail.py`).
- The entity detail **Stakeholders** list now shows **active** stakeholder
  links by default and moves **inactive** links to a separate tab, each with a
  count badge. The split uses the stakeholder link's own `active` flag (the one
  toggled by the edit form), not the target entity's active state.

---

## 2026-10-18 — Complete-payment option and live partial-payment subform

### Added
- The operation create form's payment-terms subform now offers a **Complete
  Payment** switch alongside **Partial Payment**. Selecting it marks the whole
  total as paid now (locks the paid field, shows a full-payment notice and a
  zero remaining balance); the two switches are mutually exclusive.

### Fixed
- The partial-payment subform now reacts to direct typing in the **Paid Now**
  field. `amount-input.js` is backed by IMask, which emits only its own
  `accept` event (no native `input`), so the subform previously updated the
  remaining balance only when the `+` / `-` buttons or arrow stepping fired a
  programmatic `change`. It now listens for `input` / `keyup` / `change` and
  hooks the IMask `accept` event, so the remaining balance and over-payment
  guard track every keystroke.

---

## 2026-10-18 — Client-side unit validation for invoice-item quantities

### Added
- `static/js/item-quantity-validation.js`: a per-item guard that blocks form
  submission unless each invoice item's quantity is a positive multiple of its
  product template's `minimum_quantity` increment. The increment is resolved per
  item from the quantity input's `data-minimum-quantity`, the selected
  `.product-select` option's `data-minimum-quantity` (create-mode formsets), or
  the input's `step`, so the rule adapts to whichever template each item
  references. Loaded globally from `base.html` (opt-in per input).
- `PurchaseItemForm` / `SaleItemForm` now stamp `data-minimum-quantity` and a
  localised `data-error-message` on their quantity widget; `HasTagSelect` stamps
  `data-minimum-quantity` on each `ProductTemplate` option, and the add-item /
  invoice-formset templates expose a `.js-quantity-error` slot.

### Fixed
- The add-item forms (rendered with `novalidate`) no longer accept a quantity
  that is not a multiple of the template's minimum increment — e.g. `1.5` head
  for an animal template — which previously only failed at wizard submit.




## 2026-10-17 — Show next tag as a hint instead of auto-filling it

### Changed
- The purchase wizard no longer auto-fills the Tag / ID field. It is the user's
  to set: blank is stored blank and the backend numbers every head uniquely at
  product-creation time. The add-item form now shows the next available tag
  (based on stock and the explicit tags already added) as a read-only hint, so
  the user can copy it or type their own.
- `PurchaseItemForm.clean()` no longer generates a tag for blank input; only
  explicitly typed tags are stored, and the duplicate guard still applies to
  them (`purchase_add_item.html`, `purchase_wizard.py`).


## 2026-10-17 — Fix tag collision when a purchase line has multiple heads

### Fixed
- Submitting a purchase whose invoice has a bulk individually-tracked line
  (quantity > 1) alongside another line of the same template no longer aborts
  with `Constraint "unique_product_tag_per_entity" is violated.` Each line
  stores a single tag, but the extra heads were auto-numbered by
  `ProductTemplate.next_tag` with no knowledge of the tags the *other* lines
  would use, so a later line could claim a tag an earlier line had already
  generated. `create_from_session` now collects every line's explicit tag and
  passes it as a reserved set through
  `InventoryMovementLine.create_received_movement_lines` →
  `Product.objects` lazy creation → `create_products_for_item` → `next_tag`, so
  auto-generated heads skip tags reserved for sibling lines.

### Tests
- `PurchaseCreateFromSessionTest.test_create_from_session_bulk_line_does_not_steal_sibling_tag`.


## 2026-10-17 — Fix false duplicate-tag error in the purchase wizard

### Fixed
- Adding a second invoice line for the same individually-tracked (tagged)
  template with a blank **Tag / ID** no longer fails with *"This Tag/ID is
  already used by another item."* The wizard auto-suggests tags via
  `ProductTemplate.next_tag`, which only looked at already-persisted `Product`
  rows; since the wizard keeps pending lines in the session, both lines were
  suggested the same tag (`CALF1`) and the duplicate guard rejected the second.
  `next_tag` now accepts a `reserved` set of pending tags and skips them, and
  the add-item view passes the other session lines' tags through. Explicitly
  user-typed duplicates are still rejected.

### Changed
- The purchase wizard's add-item form now **prefills** the Tag / ID with the
  next available tag (derived from existing stock plus the lines already added
  to the invoice) instead of leaving it blank and assigning it invisibly on
  submit.


## 2026-10-17 — Hide fund balance for World, System and external entities

### Changed
- Added `Entity.shows_balance` (`not is_virtual and is_internal`): real internal
  funds only. Virtual (World/System) and external (non-internal) funds have no
  enforceable balance, so it is now hidden in the entity list (table + mobile
  card) and in operations (operation-list header and the create-form
  `fund-balance.html` snippet). The balance is still shown on the entity detail
  page and payment-transactions ledger.


## 2026-10-17 — Fix 500 on pages whose fund-balance include omits the currency

### Fixed
- `snippets/create-form/fund-balance.html` passed `fund_currency` as a filter
  argument; when the including template (purchase/sale wizard and invoice pages)
  did not supply it, template resolution raised `VariableDoesNotExist` → HTTP
  500. Now resolved with `{% firstof fund_currency currency as fund_symbol %}`,
  falling back to the global currency.


## 2026-10-17 — Space between currency symbol and amount

### Changed
- The `money`/`money_signed` filters and `FarmMoney.format` now render a space
  between the currency symbol and the figure (`E£ 1,234.56`) for readability;
  `money_plain` is unchanged. Zero-value placeholders in adjustment forms follow.


## 2026-10-17 — Fix production Bad Gateway (static manifest)

### Fixed
- In production (`DEBUG=0`) the container entrypoint aborted: WhiteNoise's
  `CompressedManifestStaticFilesStorage` failed `collectstatic` because the
  vendored `imask.min.js` referenced a missing `imask.min.js.map`. The dangling
  `//# sourceMappingURL=imask.min.js.map` comment was removed, so `collectstatic`
  completes and gunicorn starts (no more 502 Bad Gateway behind the proxy).


## 2026-10-17 — Unified money display (grouping, symbol, alignment)

Every read-only monetary amount now renders through one formatter so figures
show a currency symbol, thousands grouping and 2 decimals consistently, instead
of the previous mix of `floatformat:2`, raw `Decimal.__str__` and hand-built
`"$ " + x.toFixed(2)` strings. Quantities/counts are untouched.

### Added
- `apps/app_base/templatetags/money.py` with `money`, `money_plain` and
  `money_signed` filters (`{{ v|money }}` → `E£1,234.56`; `money_plain` without
  the symbol; `money_signed` forces `+`/`-`). Half-up rounding, 0 for
  `None`/blank/invalid, optional symbol override.
- `static/js/money.js` exposing `window.FarmMoney` (`format`, `signed`, `plain`)
  mirroring the server filter for client-side totals.
- `apps.app_base.context_processors.currency` (registered in
  `TEMPLATES`) so `{{ currency }}` is global and `<body data-currency>` feeds JS.
- `.money` CSS utility (tabular figures, forced LTR) in `static/css/main.css`.
- `apps/app_base/tests/test_money_filter.py`.

### Changed
- Default `CURRENCY_SYMBOL` is now the Egyptian pound (`E£`); hardcoded `$`
  input-group prefixes and `$0.00` seed values now render `{{ currency }}`.
- Migrated all money displays to `|money` / `FarmMoney`: reports
  (`balance_sheet`, `cash_flow`, `equity_statement`, `income_statement`), entity
  pages, operation list/detail/period/invoice/wizard snippets, adjustments, and
  transaction ledgers. JS totals in `operation-formset.js`,
  `partial-payment-subform.js`, `record_adjustment.html`,
  `record_item_adjustment.html` and `evaluation_form.html` use `FarmMoney`.

### Fixed
- `entity_detail.html` used a non-existent `entity.currency` (always `$`);
  `entity_list.html` showed balances with no symbol; reports showed no currency
  symbol; several templates printed raw `Decimal` values without 2 decimals or
  grouping.


## 2026-10-17 — Money inputs rebuilt on IMask

All operation amount/quantity inputs now use the **IMask** number mask instead of
the bespoke `AmountInputFormatter`. Formatting and caret handling are delegated to
IMask's model/view engine, which tracks the caret by digit, so typing across the
decimal point no longer forces the cursor back to the integer part. The visible +
hidden input twin architecture, `+`/`−` steppers, and Arrow Up/Down stepping are
preserved. Amount fields are now larger (tabular figures) and force a left-to-right
numeric direction even under the Arabic RTL layout; thousands are grouped by three.

### Added
- `static/js/vendor/imask.min.js` (IMask 7.6.1, MIT) plus licence/README.
- `static/js/amount-input.js` exposing `window.AmountInput` with
  `getValue()`, `getNumber()`, `setValue()`, and `getInstance()` helpers used by
  the other scripts.

### Changed
- `templates/base.html` loads `vendor/imask.min.js` then `js/amount-input.js`;
  removed `static/js/amount-input-formatter.js`.
- `static/js/operation-formset.js` and `static/js/partial-payment-subform.js` read
  and write amounts through `window.AmountInput` (fixes values ≥ 1000 being parsed
  as their integer prefix).
- `add_payment_form.html` and `evaluation_form.html` inline scripts use the new
  helpers.
- `static/css/main.css`: larger amount font (`--amount-font-size`, default 1.4rem),
  tabular figures, `direction: ltr` for the numeric field, and logical-property
  radii for the stepper buttons.
- `ui_tests/base.py::fill_amount` drives `AmountInput.setValue`.

### Fixed
- Caret no longer jumps while editing; the decimal part can be typed continuously.
- Amount inputs render correctly in Arabic (RTL) mode.
- Thousands separators are shown while typing and for pre-filled values.


## 2026-10-17 — Purchase from the World (ad-hoc, fully settled)

The **World** entity can now act as a vendor on a **Purchase** without a
Stakeholder record, so a one-off purchase from an unregistered party can be
recorded without minting a throw-away entity. A World purchase is an ad-hoc,
fully-settled one-off: it is paid in full at creation, its payment cannot be
reversed on its own, and it cannot be adjusted.

### Added
- `Operation.counterparty_is_world` — the single predicate driving the World
  rules (Purchase → destination is World).
- World is always offered in the purchase wizard's vendor picker for every
  project (`PurchaseWizardStep1Form`, `PurchaseOperation.get_related_entities`),
  even when the project has no vendor Stakeholders.
- `is_vendor_or_world` transaction-type predicate for the `PURCHASE_*` types
  (`_TX_ENTITY_TYPE_MAP`).

### Changed
- `PurchaseOperation.clean_destination()` accepts the World without an active
  VENDOR Stakeholder (all other destinations keep the strict validation).
- `PurchaseOperation.create_from_session()` requires `amount_paid == total` when
  the vendor is the World; `Operation.process_payment()` and
  `LinkedPaymentTransactionMixin.create_payment_transaction()` enforce full
  settlement for a World counterparty.
- The purchase wizard no longer hard-blocks a project with no vendors; step 3
  rejects a partial/zero payment when the counterparty is the World.
- World purchases reverse issuance + payment together
  (`PurchaseOperation._implicit_reversable_transaction_types`); a standalone
  `PURCHASE_PAYMENT` reversal is blocked in `transaction_reverse_view` and hidden
  by `TransactionDetailView.can_reverse`.
- Accounting and invoice-item adjustments are rejected on a World purchase
  (`Adjustment.clean()`, `InvoiceItemAdjustment.clean()`, both adjustment views,
  and the adjustment action buttons in the detail templates).

### Tests
- New purchase-from-World suite: acceptance, full-settlement enforcement,
  reversal (issuance + payment), standalone-payment-reversal block, no-vendor
  wizard access, and adjustment block
  (`app_operation.tests.operations.purchase.test_purchase_world`).
- Existing purchase, adjustment and transaction suites stay green.

---


## 2026-10-17 — Make soft deletes work from Django admin; operations own their transactions

Two soft-delete defects made admin cleanup impossible. First, Django admin
decided deletes with its raw `PROTECT` collector, which sees every row —
soft-deleted tombstones included — so **no entity could be deleted from admin**
at all (its auto-created `FinancialPeriod` blocked the confirmation page, and
tombstoned operations / periods / stakeholders were listed as protected).
Second, deleting an `Operation` left its ledger `Transaction`s live (they attach
via a `GenericForeignKey`, invisible to the delete guard), so the transactions
kept blocking the entity after the operation was gone.

### Added
- [`SoftDeleteAdminGuardMixin`](apps/app_base/admin_guard.py) — re-points the
  admin delete decision at `BaseModel.get_delete_blockers()` instead of the DB
  collector: tombstones and `_delete_auto_relations` rows stop blocking, live
  financial dependents are still refused (with the guard's message), and a guard
  `ValidationError` is shown as an admin error instead of a 500. Applied to the
  `Entity`, `Stakeholder`, `Operation`, `FinancialPeriod`, `Transaction`,
  `Adjustment`, `ProductTemplate`, `Product`, `ProductCapitalValuation` and
  `MedicalRecord` admins.
- [`BaseModel._before_soft_delete()`](apps/app_base/models.py) — a hook that
  runs after the guard passes and after owned auto-relations are soft-deleted,
  for children the reverse-relation scan cannot see.

### Changed
- [`HasRelatedTransactions._before_soft_delete()`](apps/app_base/mixins.py)
  soft-deletes a record's ledger transactions with it (reversal mirrors first).
  This covers `Operation` (and every proxy) and `Adjustment`: their transactions
  no longer survive as live orphans blocking their entities, so leaf-up deletion
  (delete operations/adjustments → delete entity) works.

### Tests
- Operation delete soft-deletes linked transactions, unblocks its entity, and
  orders reversal mirrors first
  (`app_operation.tests.test_operation_soft_delete`).
- Adjustment delete soft-deletes its transaction
  (`app_adjustment.tests.test_adjustment_adjustment_transaction`).
- Admin deletes: bare entity deletable, tombstoned owned rows no longer block,
  live operations still block, guard errors surfaced as messages, and entity
  deletable after deleting the operation via admin
  (`app_entity.tests.test_admin_delete`).

---


## 2026-10-17 — Entity start date drives the first financial period

Person and project creation now accept a **Start Date** (defaulting to today).
The date is stored on `Entity.start_date`, and the open `FinancialPeriod`
auto-created on activation starts from it (falling back to the creation date
when unset). Future start dates are rejected.

### Added
- Start Date field on the person create form (`PersonForm`) and the project
  setup wizard step 1; the chosen date is persisted as `Entity.start_date` and
  seeds the entity's first financial period.

### Changed
- `Entity.save()` now seeds the first `FinancialPeriod.start_date` from
  `Entity.start_date` when present (creation date fallback otherwise).
- `Entity.clean()`, `PersonForm.clean_start_date()` and the wizard step 1
  reject start dates later than today.

### Tests
- Person create: submitted/default start date and future-date rejection
  (`app_entity.tests.test_entity_forms_person_create_view`).
- Wizard step 1: default/submitted start date and future-date rejection
  (`app_entity.tests.test_project_setup_wizard_project_setup_wizard_step1`).
- Wizard integration: start date drives entity + first period
  (`app_entity.tests.test_project_setup_wizard_project_setup_wizard_integration`).
- Model guard: future `start_date` rejected
  (`app_operation.tests.period.test_financial_period_entity_period_auto_create`).


## 2026-10-17 — Production readiness: env-driven settings, container image, secure defaults

The project is no longer development-only. All deployment-specific values now
come from the environment (with a `.env` file for local use), production
defaults are secure, static files are served by WhiteNoise, and a Docker
image/compose stack plus a health probe make it runnable behind a reverse
proxy.

### Added
- [`.env.example`](.env.example) — documented template for every environment
  variable (secret, hosts, database URL, security, email, logging). Copy to
  `.env` (git-ignored).
- [`Dockerfile`](Dockerfile), [`docker-compose.yml`](docker-compose.yml),
  [`docker/entrypoint.sh`](docker/entrypoint.sh),
  [`docker/gunicorn.conf.py`](docker/gunicorn.conf.py) and
  [`.dockerignore`](.dockerignore) — non-root Gunicorn image; the entrypoint
  runs `migrate` + `collectstatic` before boot. Compose persists the SQLite DB,
  media, static and logs in named volumes.
- [`requirements-dev.txt`](requirements-dev.txt) — dev/test/tooling
  dependencies; [`requirements.txt`](requirements.txt) now carries only the
  production runtime (`Django`, `gunicorn`, `whitenoise`, `psycopg[binary]`,
  `asgiref`, `sqlparse`, `typing_extensions`).
- `/healthz/` liveness endpoint ([`farm/views.py`](farm/views.py),
  [`farm/urls.py`](farm/urls.py)) — unauthenticated, never SSL-redirected
  (`SECURE_REDIRECT_EXEMPT`), used by the image `HEALTHCHECK` and orchestrators.
- [`test_health.py`](apps/app_base/tests/test_health.py).

### Changed
- [`farm/settings.py`](farm/settings.py) — env-driven configuration:
  - `DJANGO_SECRET_KEY` (required unless `DEBUG`), `DJANGO_DEBUG` (default
    **False**, `True` only under tests), `DJANGO_ALLOWED_HOSTS`,
    `DJANGO_CSRF_TRUSTED_ORIGINS`.
  - `DJANGO_DATABASE_URL` parsed for `sqlite://` / `postgres://` (SQLite file
    remains the fallback); `DJANGO_STATIC_ROOT`, `DJANGO_MEDIA_ROOT`.
  - Secure-by-default production settings: SSL redirect, secure/HSTS cookies,
    HSTS (1 year), `X_FRAME_OPTIONS=DENY`, content-type nosniff, referrer
    policy, and `SECURE_PROXY_SSL_HEADER`.
  - `STATIC_ROOT` + WhiteNoise `CompressedManifestStaticFilesStorage` when not
    `DEBUG`; WhiteNoise middleware is only installed outside `DEBUG`.
  - Configurable log levels, plus `mail_admins` error email when `ADMINS` is set.
- [`requirements.txt`](requirements.txt) — trimmed to production runtime.
- [`.gitignore`](.gitignore) — ignores `.env`, `staticfiles/` and `media/`.
- [`docs.py`](docs.py) — the docs build defaults `DJANGO_DEBUG=1` so tooling
  works without a configured environment.

### Verification
- `manage.py check` and `manage.py check --deploy` are clean with production
  environment variables.
- `collectstatic` produces the WhiteNoise manifest (141 files, 413
  post-processed).
- Gunicorn smoke test: `/healthz/` returns `200` while other routes redirect.
- Full suite **1,542 tests OK** (`manage.py test apps --parallel=10 --keepdb`).

### Deploying
```
cp .env.example .env          # set DJANGO_SECRET_KEY (+ hosts, admins)
docker compose up --build -d  # http://localhost:8000
python -c "import secrets; print(secrets.token_urlsafe(64))"  # secret generator
```
Terminate TLS at a reverse proxy and keep `DJANGO_SECURE_SSL_REDIRECT=1`; set it
to `0` only for a plain-HTTP local smoke test.


---

## 2026-10-17 — Deployment helper script

### Added
- [`scripts/deploy.sh`](scripts/deploy.sh) — prompts for the SSH username and
  password, then logs into the host, pulls the latest `main` (cloning the repo
  if missing) and rebuilds/recreates the docker compose stack. Host, app dir,
  branch, repo URL and compose command are overridable via `FARM_*` environment
  variables; it refuses to deploy if `.env` is missing.

---

## 2026-10-17 — Action provenance: "What happened & why" tracing

A new `app_audit` app records, for every mutating request, the user's submitted
input and every model save it caused — including the full *new shape* of each
row — and tags the rows the app creates automatically with the rule that
explains *why*. This lets an officer see what the app did under the hood
(transactions, movements, periods, valuations, reversals, lazy products) and
decide whether an unexpected entry came from their input or from the app,
instead of blindly soft-deleting and re-entering.

### Added
- New app [`apps/app_audit`](apps/app_audit) with two append-only models:
  [`ActionTrace`](apps/app_audit/models.py) (one per mutating request: actor,
  method/path, sanitized `payload`, status, error, root record, duration) and
  [`SaveLog`](apps/app_audit/models.py) (one per `BaseModel.save()`: record ref,
  kind, `new_shape`, and — for auto-created rows — `is_derived`, `role`,
  `reason_code`, `reason_text`). Both subclass plain `models.Model` on purpose
  (infrastructure rows: never soft-deleted, never tracked by themselves).
- [`apps/app_audit/context.py`](apps/app_audit/context.py) — request-scoped
  provenance runtime (contextvars): `start_trace` / `finish_trace`,
  `record_save`, `derived(role, reason)` and `record_validation_error`.
  No-op when `FARM_TRACKING_ENABLED` is off or when no trace is active.
- [`apps/app_audit/serialization.py`](apps/app_audit/serialization.py) —
  `serialize_instance()` builds the JSON-safe *new shape* of a row (FKs as
  `{model, pk}`, datetimes ISO, decimals/UUIDs as strings; never raises).
- [`apps/app_audit/reasons.py`](apps/app_audit/reasons.py) — the role/reason
  catalog mapping each auto-creation rule to a plain-language explanation,
  cross-referenced by the operation specs under `docs/`.
- [`apps/app_audit/middleware.py`](apps/app_audit/middleware.py) —
  `ActionTraceMiddleware` opens one trace per mutating request (committed
  independently so failures are still recorded) and closes it with the outcome.
- [`apps/app_audit/views.py`](apps/app_audit/views.py) + templates —
  `/audit/` Activity list (filter by user/status/action/date), the
  `/audit/trace/<id>/` detail page (level 1 *your input*, level 2 *auto-created
  rows + why*, level 3 *every save* with its new shape), and
  `/audit/record/<app>/<model>/<id>/` ("why does this row exist?").
- `manage.py purge_savelogs` — physically trims the append-only trail
  (`--older-than`, `--before`, `--trace`, `--level {all,derived-only}`,
  `--model`, `--keep-traces`, `--batch-size`, `--dry-run`); by default also
  removes traces left with no saves.
- [`audit_tags.py`](apps/app_audit/templatetags/audit_tags.py) —
  `{% record_history_url obj %}`; the "History / Why?" link is added to the
  operation, entity and product detail pages.
- `FARM_TRACKING_ENABLED` setting (default `True`; forced off under
  `manage.py test`, overridable per test).

### Changed
- [`apps/app_base/models.py`](apps/app_base/models.py) — `BaseModel.save()` now
  records each write through `_record_provenance()`; `_perform_soft_delete()`
  passes `provenance_kind="soft_delete"` so the tombstone is logged as such.
- Auto-creation paths now tag their rows via `provenance.derived(...)`:
  `create_issuance_transaction` / `create_payment_transaction` /
  `create_repayment_transaction` ([`mixins.py`](apps/app_base/mixins.py)),
  birth/death/consumption inventory movements
  ([`operation.py`](apps/app_operation/models/operation.py)) and lazy products
  ([`app_inventory/models.py`](apps/app_inventory/models.py)), entity period
  create/close ([`app_entity/models/__init__.py`](apps/app_entity/models/__init__.py)),
  capital valuations ([`op_capital_valuation.py`](apps/app_operation/models/proxies/op_capital_valuation.py))
  and reversals ([`app_base/models.py`](apps/app_base/models.py),
  [`app_transaction/models.py`](apps/app_transaction/models.py)).
- [`navigation.py`](apps/app_base/navigation.py) — Activity / Action Trace /
  Record History entries; [`farm/urls.py`](farm/urls.py) mounts `/audit/`.


## 2026-09-04 — Category filtering is expense-only; drop `category_required` and `category_type`

The financial-category feature is now scoped to the **Expense** operation only, and
its configuration is reduced to a single source of truth: `has_category`. A proxy
that declares `has_category = True` (only `ExpenseOperation`) shows a **required**
category dropdown listing the active `FinancialCategory` rows **linked to the URL
project entity** — no other operation exposes or stores a category.

### Changed
- [`apps/app_operation/models/operation.py`](apps/app_operation/models/operation.py) —
  removed the `category_required` class flag (it duplicated `has_category`) and the
  `category_type` class attribute. [`Operation.clean()`](apps/app_operation/models/operation.py)
  now rejects an operation without a category whenever `has_category` is set; the
  category-type mismatch guard was removed. The `resolve_request()` config dict and
  the `StockEventMixin` defaults only carry `has_category`.
- [`apps/app_operation/models/proxies/op_expense.py`](apps/app_operation/models/proxies/op_expense.py) —
  keeps `has_category = True`; dropped its `category_required` / `category_type`
  overrides. [`op_loan.py`](apps/app_operation/models/proxies/op_loan.py),
  [`op_sale.py`](apps/app_operation/models/proxies/op_sale.py) and
  [`op_purchase.py`](apps/app_operation/models/proxies/op_purchase.py) dropped their
  redundant `category_required = False` / `category_type` namespaces.
- [`apps/app_entity/models/category.py`](apps/app_entity/models/category.py) — removed
  the unused `FinancialCategory.category_type` field (the catalog is expense-only).
  New migration
  [`0008_remove_financialcategory_category_type.py`](apps/app_entity/migrations/0008_remove_financialcategory_category_type.py).
- [`apps/app_operation/views/create_operation/base.py`](apps/app_operation/views/create_operation/base.py) —
  the expense category dropdown lists every active category linked to the URL entity
  (no `category_type` filter).
- [`apps/app_operation/validators.py`](apps/app_operation/validators.py) — the
  required-category branch keys off `has_category`.
- [`apps/app_base/management/commands/seed.py`](apps/app_base/management/commands/seed.py) —
  removed the dead `"type": "EXPENSE"` keys from `default_categories`.
- Templates — the create-form category snippet and [`generic_form.html`](apps/app_operation/templates/app_operation/generic_form.html)
  expose the single `has_category` flag; the detail header
  ([`address_bar.html`](apps/app_operation/templates/app_operation/snippets/address_bar.html))
  now badges the chosen category name instead of the removed type; the entity
  category cards show `aspect` and no longer display the removed type.

### Removed
- Operation `category_required` and `category_type` configuration, the `category_type`
  mismatch validation branch, and the `FinancialCategory.category_type` DB field —
  together with the tests, entity/seed/category-UI code, and specs that referenced them.

### Specs
- Updated [`docs/operations/op_8_expense.md`](docs/operations/op_8_expense.md) (config
  flag, VC13, §8 UI, branch catalog, coverage matrix), the `has_category` flag rows in
  the other operation contracts, [`docs/operations/_OPERATION_SPEC_TEMPLATE.md`](docs/operations/_OPERATION_SPEC_TEMPLATE.md)
  and [`docs/entities/entity_6_financial_categories.md`](docs/entities/entity_6_financial_categories.md).

---

## 2026-09-04 — Operation config cleanup: adjustability flags single-sourced

### Changed
- [`apps/app_operation/models/operation.py`](apps/app_operation/models/operation.py) —
  removed the `can_adjust` property, which duplicated the `is_adjustable` class
  flag; accounting-adjustment eligibility now has a single source of truth
  (`is_adjustable`). The former `is_items_adjustable` class flag is now a
  property returning `has_invoice` — item adjustments apply exactly where
  invoice items exist (PURCHASE / SALE) — and the redundant per-proxy
  `is_items_adjustable` overrides were dropped (Purchase, Sale, Expense).
- [`apps/app_operation/views/adjustment.py`](apps/app_operation/views/adjustment.py) —
  the accounting-adjustment guard now checks `operation.is_adjustable` instead
  of the removed `operation.can_adjust`.
- [`apps/app_operation/tests/test_operation_mixins.py`](apps/app_operation/tests/test_operation_mixins.py) —
  added `AdjustabilityConfigTest` covering the flag/property contract.

## 2026-09-04 — Harden the one-shot `create()` payment test

### Fixed
- [`apps/app_operation/tests/operations/test_operation_create.py`](apps/app_operation/tests/operations/test_operation_create.py) —
  `CashInjectionCreateTest.test_create_without_payment_does_not_call_process_payment`
  now spies on `process_payment` (asserting it is never called for a `can_pay=False`
  proxy) and asserts the real transaction map — 1 issuance + 1 automatic one-shot
  payment — replacing the weak `pk is not None`-only check and correcting the
  misleading claim that `create()` produces no payment transaction at all.

## 2026-09-04 — Entity app primary-source contracts (`docs/entities`)

Documentation only — no code, model, migration or test changes.

### Added
- New [`docs/entities/`](docs/entities/README.md) spec tree mirroring
  `docs/operations/`: shared
  [`_ENTITY_SPEC_TEMPLATE.md`](docs/entities/_ENTITY_SPEC_TEMPLATE.md) +
  [`README.md`](docs/entities/README.md) index + one primary-source contract per
  `app_entity` area — Entity Lifecycle & Types
  ([`entity_1_lifecycle.md`](docs/entities/entity_1_lifecycle.md)), Person
  ([`entity_2_person.md`](docs/entities/entity_2_person.md)), Project & Setup
  Wizard ([`entity_3_project.md`](docs/entities/entity_3_project.md)),
  Stakeholder ([`entity_4_stakeholder.md`](docs/entities/entity_4_stakeholder.md)),
  Contact Info ([`entity_5_contact_info.md`](docs/entities/entity_5_contact_info.md)),
  Financial Categories
  ([`entity_6_financial_categories.md`](docs/entities/entity_6_financial_categories.md)).
  Each contract registers its implementing code (models → base machinery →
  consumers → views) and maps every branch to a pinning test, recording known
  coverage gaps (e.g. contact/category view tests, `max_limit` spending
  enforcement, add-flow single-primary gap).
- [`docs/README.md`](docs/README.md) — the Specifications section now links the
  live spec trees (`docs/entities/`, `docs/operations/`, `docs/features/`)
  instead of the stale `specs/...` paths.

---

## 2026-09-04 — Default the setup wizard project to act as Client & Vendor

Step 1 (Project Info) of the project setup wizard now defaults the new project
to act as **both** a Client (`is_client`) and a Vendor (`is_vendor`): the two
checkboxes render pre-checked on a fresh draft, so the created farm project can
receive invoices and charge expenses out of the box. Users can still uncheck
either option — an unchecked box stores `False` exactly as before.

### Changed
- [`apps/app_entity/views/project_setup_wizard.py`](apps/app_entity/views/project_setup_wizard.py) —
  `_default_info()` now defaults `is_vendor=True` and `is_client=True` for a
  fresh (unstarted) draft; the summary create (`_apply_create_project`) already
  applies those flags to the new project entity.

### Added
- [`apps/app_entity/tests/test_project_setup_wizard_project_setup_wizard_step1.py`](apps/app_entity/tests/test_project_setup_wizard_project_setup_wizard_step1.py) —
  `test_wizard_step_1_defaults_client_and_vendor` asserts a fresh step-1 form
  defaults both flags to `True` and renders both checkboxes checked.

---

## 2026-09-04 — Defer project creation in the setup wizard + Summary step

The project setup wizard no longer creates the project at step 1. It now collects
steps 1–6 into a session draft (no DB writes) and adds a 7th **Summary** step that
reviews everything and provides a **Create Project** button. The create action
applies the steps sequentially inside a single atomic transaction; on any failure
nothing is created and the user is redirected to the step whose data failed, with
the draft preserved so they can correct it. The wizard is now **create-only** — the
entity-pk edit/continue route (`project_setup_step`) was removed; editing an
existing project stays out of the wizard (`ProjectEditView` and the per-project
management views are unaffected).

### Changed
- [`apps/app_entity/views/project_setup_wizard.py`](apps/app_entity/views/project_setup_wizard.py) —
  rewritten as a create-only, 7-step wizard backed by a session draft
  (`project_setup_wizard` key); step handlers persist nothing; the summary create
  (`_apply_create_project`) applies the stages (project entity, categories,
  product templates, worker/vendor/shareholder stakeholders) sequentially inside
  `transaction.atomic()` and raises a per-stage error that redirects to the failing
  step; new `project_setup_cancel_view()` clears the draft.
- [`apps/app_entity/urls.py`](apps/app_entity/urls.py) — added
  `project/setup/<int:step>/` (`project_setup`) and `project/setup/cancel/`
  (`project_setup_cancel`); removed the entity-pk `project_setup_step` route.
- [`apps/app_entity/templates/app_entity/project_setup_wizard.html`](apps/app_entity/templates/app_entity/project_setup_wizard.html)
  and the `setup/step_*.html` partials — 7-step progress, create-only navigation,
  draft prefill/checked state; new `setup/step_7_summary.html` review page.
- Wizard tests rewritten for the create-only session flow (24 targeted tests pass;
  full `apps.app_entity` suite otherwise green).

---

## 2026-09-04 — Remove the executable coverage manifest

Removed `COVERAGE_MANIFEST` / `CoverageManifestTest`, the executable drift guard
that pinned one canonical test method per `(operation_type, action, side_effect)`
cell of the operation test-suite plan matrix. The guard only verified that each
declared `module:Class.method` path still resolved — the ~100 granular tests it
pointed at all remain and still run under `manage.py test`.

### Changed
- [`apps/app_operation/tests/base.py`](apps/app_operation/tests/base.py) — removed
  the `COVERAGE_MANIFEST` dict, `_path()`, `_test_method_exists()`,
  `CoverageManifestTest` and the now-unused `importlib` import (the Phase E block).
- Deleted the discovery shim
  `apps/app_operation/tests/test_coverage_manifest.py` (the manifest test is no
  longer discoverable by `test*.py`).
- Docs/specs: dropped the "Coverage manifest (executable branch registry)" rows
  from [`docs/operations/op_13_death.md`](docs/operations/op_13_death.md) and
  [`docs/operations/op_14_consumption.md`](docs/operations/op_14_consumption.md),
  and the "coverage manifest SE3/SE4" footnote in
  [`docs/operations/op_6_loan.md`](docs/operations/op_6_loan.md); reworded the
  now-dangling references in the `ai-plans/` summaries.
- [`ui_tests/manifest.py`](ui_tests/manifest.py) (its own self-contained mirrored
  manifest) is intentionally left unchanged.

---

## 2026-09-04 — Split `app_base` tests into a `tests` package

Converted the monolithic [`tests.py`](apps/app_base/tests.py) into an
`apps/app_base/tests/` package to match the rest of the project: the shared
fixtures moved to [`general.py`](apps/app_base/tests/general.py), and the test
classes were split into [`test_base_model.py`](apps/app_base/tests/test_base_model.py)
(BaseModel timestamps / soft-delete / post-save dispatch),
[`test_managers.py`](apps/app_base/tests/test_managers.py) (ActiveManager /
SafeQuerySet), [`test_mixins.py`](apps/app_base/tests/test_mixins.py)
(OfficerMixin / AmountCleanMixin), [`test_transaction_auto_creation.py`](apps/app_base/tests/test_transaction_auto_creation.py)
and [`test_seed_command.py`](apps/app_base/tests/test_seed_command.py).

### Changed
- `apps/app_base/tests.py` removed; `apps/app_base/tests/` package added with
  the same 39 test methods — pure structural refactor, no behavior change.

---

## 2026-09-04 — Remove the dormant `deletable` field

`BaseModel.deletable` was kept only for schema compatibility — deletion never
consulted it (every delete is a soft delete via `deleted_at`). The field, its
`save()` defaulting, and all references are now removed and the column is
dropped from every table.

### Changed
- [`BaseModel`](apps/app_base/models.py) — removed the `deletable` BooleanField
  and the new-row defaulting in `save()`.
- Removed `deletable=False` kwargs from test builders (operation view tests and
  [`general.py`](apps/app_inventory/tests/general.py)) and the
  `deletable`-field test in [`app_base/tests.py`](apps/app_base/tests.py).

### Added
- RemoveField migrations across the six apps (app_entity `0007`, app_inventory
  `0019`, app_operation `0012`, app_transaction `0005`, app_adjustment `0006`,
  app_animal `0003`). `app_animal/0003` depends on `app_inventory/0013`
  (MedicalRecord move copy) so the column is dropped only after that raw copy.

---

## 2026-09-04 — Add `manage.py clean` to purge soft-deleted rows

Soft delete accumulates tombstones forever; this is the admin/ops counterpart
that hard-deletes them. New `clean` management command
([`apps/app_base/management/commands/clean.py`](apps/app_base/management/commands/clean.py))
physically removes soft-deleted rows through Django's deletion collector (raw
SQL, so the soft-delete manager is bypassed) while respecting the `PROTECT`
schema: a tombstone still referenced by any other row is skipped until its
dependents are purged first (leaf-up, in rounds). Live rows are never touched.

### Added
- `manage.py clean` with options:
  - `--model APP.Model` — limit to one model (default: every model with
    `deleted_at`);
  - `--older-than DAYS` — only purge tombstones older than *DAYS* days;
  - `--dry-run` — report what would be purged without deleting.
- Purged rows are written to the audit channel (`<model>_purged` lines).
- Tests in [`test_clean_command.py`](apps/app_entity/tests/test_clean_command.py):
  leaf-up purge keeps live rows, dry-run removes nothing, `--older-than` skips
  recent tombstones, and a `--model`-scoped run leaves referenced tombstones in
  place.

---

## 2026-09-04 — Document that delete() is an admin-only action

`Model.delete()` (soft delete) is documented as an **admin-only** action. The
project UI must not render a view, form, or button that actually calls
`.delete()`; user-facing flows use deactivation, status transitions, or
reversal instead, and any real removal happens through Django admin so the
deletion guard and audit log apply.

### Added
- [`AGENTS.md`](AGENTS.md) — mandatory "Deletion policy" section.
- [`docs/guides/MODEL_CONVENTIONS.md`](docs/guides/MODEL_CONVENTIONS.md) —
  admin-only delete callout.

---

## 2026-09-04 — Soft-delete parent guard with configurable auto-delete

Deleting a parent that still has **live** dependents is now refused, mirroring
the DB `PROTECT` semantics under soft delete. [`BaseModel.delete()`](apps/app_base/models.py)
raises a `ValidationError` (`code="delete_blocked"`) listing, per dependent
type, what must be deleted (or reversed) first. Each model can declare reverse
relations in `_delete_auto_relations` that are **auto soft-deleted** with the
parent (excluded from the guard) — the mechanism for breaking circular
references so the guard cannot deadlock models that point at each other.
`_delete_guard_ignore_relations` lets a model fully ignore a relation.

### Changed
- [`BaseModel.delete()`](apps/app_base/models.py) — now guarded and
  transactional: refuse deletion while live non-auto dependents exist; auto
  soft-delete `_delete_auto_relations` dependents; re-entrancy safe so an
  auto-delete loop back to a record being deleted is a no-op.
- [`Entity`](apps/app_entity/models/__init__.py) — declares
  `_delete_auto_relations` for its owned light rows (`contacts`,
  `stakeholders`, `memberships`,
  `financial_categories_entities_relations`, `financial_periods`); financial
  history (products, operations, transactions) still blocks deletion.

### Added
- [`BaseModel.get_delete_blockers()`](apps/app_base/models.py) — reusable list
  of live dependent labels; [`BaseModel._auto_soft_delete_dependents()`](apps/app_base/models.py).
- [`test_soft_delete_guard.py`](apps/app_entity/tests/test_soft_delete_guard.py)
  — guard blocks + message, no partial deletes on failure, leaf-up delete,
  auto-delete of owned rows, and circular (mutually linked) entities deletable
  via auto relations.
- Documented the guard/configuration in
  [`docs/guides/MODEL_CONVENTIONS.md`](docs/guides/MODEL_CONVENTIONS.md).

---

## 2026-09-04 — Document mandatory `on_delete=PROTECT` model convention

Added a project instruction and guide so every new relationship declares
`on_delete=models.PROTECT` (no `CASCADE` / `SET_NULL` / `SET_DEFAULT`), matching
the PROTECT-only schema adopted earlier. Optionality stays expressed by
`null=True`, never by `SET_NULL`.

### Added
- [`AGENTS.md`](AGENTS.md) — mandatory "Model conventions" section stating that
  every new `ForeignKey` / `OneToOneField` / many-to-many `through` FK must use
  `on_delete=models.PROTECT`, with the soft-delete rationale and the
  review-required exception rule.
- [`docs/guides/MODEL_CONVENTIONS.md`](docs/guides/MODEL_CONVENTIONS.md) —
  guide covering why the project only soft-deletes, the rule with good/bad
  examples, `PROTECT` rationale, the leaf-up deletion workflow, exceptions, and
  a quick verification grep.
- Linked the new guide from
  [`docs/guides/README.md`](docs/guides/README.md).

---

## 2026-09-04 — Mark every foreign key PROTECT (no CASCADE / SET_NULL)

Deletion is always a soft delete — [`BaseModel.delete()`](apps/app_base/models.py)
stamps `deleted_at` and re-saves — so neither `on_delete=CASCADE` nor
`on_delete=SET_NULL` ever fires. Keeping those declarations was misleading
(Django admin treated cascade dependents as deletable and set-null relations as
"will be nulled") and left dependents silently referencing a hidden parent.
Every FK is now `PROTECT`: no relation is auto-removed or auto-nulled at the
schema level, all dependents are uniformly protected, and Django admin refuses
to delete a parent while any such row exists. This is the schema-side
precursor to the parent-with-children deletion guard.

### Changed
- `on_delete=CASCADE` → `PROTECT`: [`InvoiceItem.operation`](apps/app_inventory/models.py),
  [`Transaction.content_type`](apps/app_transaction/models.py),
  [`InvoiceItemAdjustmentLine.adjustment`](apps/app_adjustment/models.py),
  [`Stakeholder.parent` / `Stakeholder.target`](apps/app_entity/models/__init__.py),
  [`FinancialCategoriesEntitiesRelations.entity` / `.category`](apps/app_entity/models/category.py).
- `on_delete=SET_NULL` → `PROTECT` (nullability unchanged):
  [`InvoiceItemAdjustment.adjustment`](apps/app_adjustment/models.py),
  [`MedicalRecord.officer`](apps/app_animal/models.py),
  [`ProductTemplate.gives_birth_to`](apps/app_inventory/models.py),
  [`Product.mother`](apps/app_inventory/models.py),
  [`Transaction.reversal_of`](apps/app_transaction/models.py).

### Added
- Migrations: app_inventory `0017`, `0018`; app_transaction `0003`, `0004`;
  app_adjustment `0004`, `0005`; app_entity `0006`; app_animal `0002`.

---

## 2026-09-04 — Scope unique indexes to live (non-deleted) rows

Soft delete keeps rows forever, so a plain `unique=True` / `unique_together`
still considered a tombstone's value "taken" and re-creating the row raised
`IntegrityError`. Those constraints are now conditional (partial) unique indexes
over `deleted_at IS NULL`, so only live rows compete — an entity name,
product-template identity, product tag, financial-category name or
(entity, category) relation can be reused after a soft delete. The unique
idempotency key is intentionally **not** scoped: tombstones must keep those
values reserved so the same logical event can never be recorded twice.

### Changed
- [`Entity`](apps/app_entity/models/__init__.py) — `name` uniqueness moved from
  `unique=True` to the conditional `UniqueConstraint`
  `unique_entity_name_live` (`deleted_at IS NULL`).
- [`FinancialCategory`](apps/app_entity/models/category.py) and
  [`FinancialCategoriesEntitiesRelations`](apps/app_entity/models/category.py) —
  `unique=True` / `unique_together` replaced by the conditional
  `UniqueConstraint`s `unique_financial_category_name_live` and
  `unique_entity_category_relation_live`.
- [`ProductTemplate`](apps/app_inventory/models.py) — the six-field
  `unique_together` is now the conditional `UniqueConstraint`
  `unique_product_template_live`.
- [`Product`](apps/app_inventory/models.py) — the existing
  `unique_product_tag_per_entity` constraint now also requires
  `deleted_at IS NULL`, so a soft-deleted product no longer reserves its tag for
  the entity.

### Added
- Migrations
  [`apps/app_entity/migrations/0005_alter_financialcategoriesentitiesrelations_unique_together_and_more.py`](apps/app_entity/migrations/0005_alter_financialcategoriesentitiesrelations_unique_together_and_more.py)
  and
  [`apps/app_inventory/migrations/0016_remove_product_unique_product_tag_per_entity_and_more.py`](apps/app_inventory/migrations/0016_remove_product_unique_product_tag_per_entity_and_more.py).
- [`test_soft_delete_unique_reuse.py`](apps/app_entity/tests/test_soft_delete_unique_reuse.py) —
  entity name, financial-category name and (entity, category) relation reuse
  after soft delete; live duplicates are still rejected with a friendly
  `ValidationError`.
- Tag-reuse regression tests in
  [`test_product.py`](apps/app_inventory/tests/test_product.py).

---

## 2026-09-04 — Centralize delete logging in BaseModel

Removed the per-model `delete()` overrides that existed only to log an audit
line — they all forwarded to [`BaseModel.delete()`](apps/app_base/models.py),
which already performed the actual soft delete. Delete logging now lives in one
place.

### Changed
- [`BaseModel.delete()`](apps/app_base/models.py) — now emits the soft-delete
  logging itself: a `logger.warning` plus a flat, greppable `<model>_deleted`
  audit line carrying the model name, `pk`, `deleted_at` timestamp and the
  identifying fields the record exposes, so the context previously logged per
  model (operation type/amount/source/destination, contact type/value/entity,
  stakeholder parent/target/role, product template/quantity/status, ...) is
  preserved centrally.
- Removed the audit-only `delete()` overrides (they all forwarded to
  `BaseModel.delete()` and would otherwise double-log): `ContactInfo.delete()`,
  `Stakeholder.delete()`, `Operation.delete()`, `Adjustment.delete()` and
  `Product.delete()`. `Entity.delete()` is unchanged.

### Added
- `_DELETE_LOG_CONTEXT_FIELDS` and `_delete_log_context()` in
  `apps/app_base/models.py` — generic, field-driven context builder used by the
  central delete log.

---

## 2026-09-04 — Simplify deletion: every delete is now a soft delete

Removed the hard-delete machinery. Previously a record was physically removed
when `DEBUG` was on, or when the superuser-only `deletable` flag was set and the
acting user was a superuser; any other attempt either soft-deleted or raised.
Now `delete()` always soft-deletes — nothing is ever hard-deleted.

### Changed
- [`BaseModel.delete()`](apps/app_base/models.py) — always stamps `deleted_at`
  and re-saves. Removed the `DEBUG` bypass, the `deletable` gate (`RuntimeError`),
  the superuser hard-delete branch and the `crum` current-user dependency.
- Removed the `__setattr__` superuser guard for `deletable`. The `deletable`
  column is kept dormant for schema compatibility — deletion no longer consults
  it (dropping it needs a migration and is tracked separately).
- [`SafeQuerySet.delete()`](apps/app_base/managers.py) and
  [`OperationQuerySet.delete()`](apps/app_operation/models/managers.py) — iterate
  and soft-delete each row individually (no `DEBUG` bulk hard delete and no
  `NotImplementedError`), returning the standard `(count, {label: count})` tuple.
- [`EntityListView`](apps/app_entity/views/entity_list.py) — builds its queryset
  from `Entity.all_objects` so the "Deleted Only" and "All" deletion tabs can see
  soft-deleted entities.

### Added
- [`SoftDeleteTests`](apps/app_base/tests.py) in `apps/app_base/tests.py`:
  single and bulk `delete()` always soft-delete and are idempotent, and deleted
  rows stay hidden from `objects` yet remain reachable in `all_objects` and can
  be restored.

---

## 2026-09-04 — Complete ActiveManager soft-delete test coverage

### Added
- Expanded [`ActiveManagerTests`](apps/app_base/tests.py) in `apps/app_base/tests.py`
  to fully cover the soft-delete semantics of [`ActiveManager`](apps/app_base/managers.py):
  the default `objects` manager is an `ActiveManager` that excludes soft-deleted rows
  (`.all()`, `.count()`, `.filter()`, `.exists()`, and `.get()` raising
  `DoesNotExist`), while `all_objects` keeps soft-deleted rows reachable. Added
  manager-type assertions, restore (`deleted_at = None`) and multi-delete exclusion
  cases. Soft-deleted rows are produced through the real `delete()` path.

---

## 2026-09-03 — Docs reorganization (guides, operations, logging/testing)

Reorganized the Markdown docs site: pruned stale pages, moved the logging and
testing sections under the Guides area, and renumbered the per-operation specs.

### Removed
- `docs/operations/operations-comparison.md` — the consolidated cross-operation
  comparison. Dropped its per-operation "Cross-op reference" table rows, the
  operations `README.md` callout, the `_OPERATION_SPEC_TEMPLATE.md` template row,
  and the `docs/features/stock.md` cross-reference.
- `docs/guides/AUTHENTICATION.md` and `docs/guides/PROJECT_WALKTHROUGH.md`
  (their links were removed from `docs/guides/README.md`).

### Changed
- `docs/logging/` → `docs/guides/logging/` and `docs/testing/` →
  `docs/guides/testing/` (physical move). Repo-relative links inside the logging
  pages were bumped from `../../` to `../../../`.
- Renamed `docs/operations/op_*.md` to a sequential **1–15** series: internal
  transfer `op_5`, loan `op_6`, worker advance `op_7`, expense `op_8`, purchase
  `op_9`, sale `op_10`, correction `op_11`, birth `op_12`, death `op_13`,
  consumption `op_14`, capital valuation `op_15`. Updated every reference
  (`docs/operations/README.md`, `docs/features/stock.md`, cross-links inside the
  consumption spec).

### Updated
- [`docs/README.md`](docs/README.md) — Logging and Testing are now nested under
  the Guides category.
- [`docs/guides/README.md`](docs/guides/README.md) — links the Logging and
  Testing sub-sections.
- [`docs.py`](docs.py) — dropped Logging/Testing from the top navigation bar
  (now reachable under Guides).

---

## 2026-09-03 — Merge docs tooling into one docs.py pipeline

Consolidated the two standalone docs tools
([`debug_tools/build_pydoc_api.py`](debug_tools/build_pydoc_api.py) and
[`debug_tools/serve_docs.py`](debug_tools/serve_docs.py)) into a single pipeline
file [`debug_tools/docs.py`](debug_tools/docs.py) so the whole site (pydoc API
pages + rendered Markdown) is produced and served with one command.

### Added
- [`debug_tools/docs.py`](debug_tools/docs.py) — one entry point for the docs
  pipeline with subcommands:
  - `docs.py build [modules...]` — generate the pydoc API pages under
    `docs/api-docs/` (Django is bootstrapped lazily, only for this subcommand);
  - `docs.py serve [port]` — serve `docs/` as the styled site (default port
    8766);
  - `docs.py` (no args) — full pipeline: build, then serve on 8766.
- Kept the previous `build` behaviour of rendering a single named module, e.g.
  `docs.py build apps.app_entity.models`.

### Removed
- `debug_tools/build_pydoc_api.py` and `debug_tools/serve_docs.py` (folded into
  `debug_tools/docs.py`; run `.venv/bin/python debug_tools/docs.py` instead).

### Updated
- [`docs/README.md`](docs/README.md) — regenerate command now points to
  `debug_tools/docs.py build`.

### Verification
- Full `docs.py build` renders 129 module pages with 0 failures;
  `docs.py serve` returns HTTP 200 for the docs home, `README.md`, and
  `api-docs/`; the no-arg pipeline builds then serves successfully.

---

## 2026-09-03 — Consolidate logging & debugging docs into docs/logging

Merged the overlapping `docs/debugging/` and `docs/logging/` sections into one
canonical [`docs/logging/`](docs/logging/) section and removed stale docs that
pointed to the deleted custom debug machinery (`apps/app_base/debug.py`,
`queryset_logging.py`, `farm/middlewares_audit.py`, the `farm_debug` logger),
which had already been replaced with standard Python logging.

### Changed
- [`docs/logging/LOGGING_STANDARDS.md`](docs/logging/LOGGING_STANDARDS.md) —
  logging conventions; absorbed the per-area "Where logging lives" coverage
  (models/views/forms) previously in `docs/debugging/DEBUG_POINTS_INDEX.md`.
- [`docs/logging/LOGGING_IMPLEMENTATION_GUIDE.md`](docs/logging/LOGGING_IMPLEMENTATION_GUIDE.md) —
  how-to guide, no longer framed around the removed debug system.
- [`docs/logging/README.md`](docs/logging/README.md) — index for the merged section.

### Removed
- `docs/debugging/` (README, DEBUG_README, DEBUG_IMPLEMENTATION_SUMMARY,
  DEBUG_POINTS_INDEX, DEBUG_QUICK_REFERENCE).
- `docs/logging/COMPREHENSIVE_LOGGING_IMPLEMENTATION.md` — stale migration narrative.

### Updated
- [`docs/README.md`](docs/README.md) — dropped the Debugging category.
- [`debug_tools/serve_docs.py`](debug_tools/serve_docs.py) — removed the
  `Debugging` nav entry and now replies `404` for `.md` pages that no longer
  exist (previously the handler crashed that request thread).

---

## 2026-09-03 — docs/ as the documentation root (styled Markdown site)

Made `docs/` the single documentation root and added a server that renders the
Markdown pages as a styled, cross-linked site next to the pydoc API pages.

### Changed
- Generated pydoc API pages now live under `docs/api-docs/` (git-ignored);
  [`docs/README.md`](docs/README.md) links to them and the API index links back
  to the Markdown categories.
- Added [`debug_tools/serve_docs.py`](debug_tools/serve_docs.py): a stdlib HTTP
  server that renders every `docs/**/*.md` into styled HTML on the fly (shared
  CSS, top navigation bar, breadcrumbs, and an auto-generated "Related pages"
  sidebar), while serving `api-docs/` and other static files unchanged. It needs
  the pure-Python `markdown` package (`pip install markdown`).

### Usage
- Serve the docs root: `.venv/bin/python debug_tools/serve_docs.py` →
  http://localhost:8766/ (docs home) and http://localhost:8766/api-docs/ (API).

### Verification
- Home, guides, specs, operation specs, directory READMEs and `api-docs/` all
  return HTTP 200 as styled HTML; relative `.md` links resolve to rendered
  pages.

## 2026-09-03 — pydoc API-docs generator

Added a pydoc-based tool that renders the project's docstrings as static HTML
API reference pages.

### Added
- [`debug_tools/build_pydoc_api.py`](debug_tools/build_pydoc_api.py) — bootstraps
  Django (`DJANGO_SETTINGS_MODULE=farm.settings`, `django.setup()`), discovers
  every source module under `apps/` and `farm/` (excluding migrations, tests,
  `ui_tests`, `wsgi`/`asgi`/`settings`), writes one standalone pydoc HTML page
  per module into `docs/api-docs/` (flat dotted filenames so pydoc's
  cross-module links resolve), and builds a grouped `index.html`.
- `docs/` is the documentation root: [`docs/README.md`](docs/README.md) links to
  the generated API pages, and the API index links back to the raw Markdown
  categories. Serve `docs/` to browse everything on one origin:
  `python -m http.server 8766 --directory docs` → http://localhost:8766/ (docs
  home) and http://localhost:8766/api-docs/ (API reference).
- Output is intentionally git-ignored (`docs/api-docs/**`); regenerate with
  `.venv/bin/python debug_tools/build_pydoc_api.py`.

### Verification
- Full run renders **129 module pages with 0 failures**; pages carry the
  docstrings added across the models/mixins/proxies/views (verified in rendered
  HTML, e.g. `Entity.create`, `Entity.is_system`, `LoanOperation.clean_source`).
- `manage.py check` clean.

## 2026-09-03 — Method & remaining class docstrings

Added docstrings to the **business-logic methods** that lacked them, and the
remaining non-model **class** docstrings, across all apps. Documentation-only —
no behavior changes.

### Added
- Method docstrings on the core model classes and mixins:
  - [`app_base`](apps/app_base/models.py): `BaseModel` (`__setattr__`,
    `post_save`, `save`, `delete`), `ReversableModel` (`is_reversed`,
    `is_reversal`, validation guards, `_get_reverse_kwargs`, `reverse`).
  - [`app_base/mixins.py`](apps/app_base/mixins.py): `ImmutableMixin`,
    `AmountCleanMixin`, `OfficerMixin`, `AdjustableMixin`, the fund mixins,
    `HasRelatedTransactions`, `AutoTransactionMixin`, and the issuance /
    payment / repayment mixins.
  - [`app_base/managers.py`](apps/app_base/managers.py): `SafeQuerySet`
    methods and `ActiveManager.get_queryset`.
  - [`app_entity`](apps/app_entity/models/__init__.py): `Stakeholder.clean`,
    `Entity` type predicates, `create`, `payables_at` / `receivables_at`,
    `can_pay`, `save`; [`category.py`](apps/app_entity/models/category.py).
  - [`app_operation`](apps/app_operation/models/operation.py): reversal type
    lists, `get_related_entities`, `cast`, `clean`, `save`;
    [`period.py`](apps/app_operation/models/period.py);
    [`managers.py`](apps/app_operation/models/managers.py); every operation
    proxy in [`proxies/`](apps/app_operation/models/proxies/) (`clean_source`,
    `clean_destination`, fund/project/client/vendor properties, `clean`,
    reversal helpers).
  - [`app_inventory`](apps/app_inventory/models.py): `ProductTemplate`,
    `InvoiceItem`, `Product`, `InventoryMovementLine`, `ProductCapitalValuation`.
  - [`app_adjustment`](apps/app_adjustment/models.py): `AdjustmentType`
    classifiers, `Adjustment`, `InvoiceItemAdjustment`,
    `InvoiceItemAdjustmentLine`.
  - [`app_transaction`](apps/app_transaction/models.py): `owner`, reversal
    predicates, `clean`, `create`, `get_absolute_url`.
  - [`app_animal`](apps/app_animal/models.py): `MedicalRecord` choices.
- Remaining class docstrings:
  - The 7 `app_base` mixins (`BaseModelMixin`, `OfficerMixin`,
    `SourceFundMixin`, `TargetFundMixin`, `HasRelatedTransactions`,
    `LinkedIssuanceTransactionMixin`, `LinkedRePaymentTransactionMixin`) plus
    `SafeQuerySet`, `OperationQuerySet` / `OperationManager`.
  - The 4 view classes still missing one: `LoginView`, `OperationCreateView`,
    `BirthCreateView`, `DeathCreateView`.
  - The 8 `AppConfig` classes (each `apps.py`), the 11 choices/enum classes
    (`AdjustmentType`, `InvoiceItemAdjustmentType`, `OperationType`,
    `TransactionType`, `RecordType`, `HealthStatus`, `TrackingMode`, `Nature`,
    both `Gender`s, `Status`) and the 11 admin classes.
- Docstrings on **non-boilerplate view methods** across every app: entity
  (add/edit contact, stakeholder, person/project, category-relation views,
  detail/list), inventory (`StockDetailView`, `StockHistoryView`,
  `QuickConsumeView`, movement create/reverse/register views), operation
  (generic create, evaluation, purchase/sale wizards, adjustment recording,
  record payment/repayment, period close, operation reverse, list/detail/
  invoice-items/edit), transaction (payment list, payables/receivables,
  transaction detail/reverse), report (hub + statement views) and `app_base`
  (login/profile).
- Style kept consistent with the existing docstrings (concise English).

### Verification
- Re-ran the missing-docstring AST scanner: all class-level gaps in the four
  target areas are closed; remaining uncovered items are out-of-scope
  boilerplate/helpers (form `clean`/`__init__`, seed-command internals,
  module-level transaction-type helpers, validators, middleware, templatetag
  helpers).
- `manage.py check` clean; full app suite **1,471 tests OK**
  (`manage.py test apps --parallel=10 --keepdb`). The `ui_tests` browser suite
  was not run (repo convention).

## 2026-09-02 — Class docstrings for model classes

Added a class-level docstring to every Django model class that lacked one, so
each record type states what it represents and how it is used.

### Added
- Class docstrings for the core model classes across all apps:
  - [`app_base`](apps/app_base/models.py): `BaseModel`, `ReversableModel`.
  - [`app_entity`](apps/app_entity/models/__init__.py): `Entity`, `Stakeholder`,
    `ContactInfo`, `EntityType`, `StakeholderRole`; [`category.py`](apps/app_entity/models/category.py):
    `FinancialCategory`, `FinancialCategoriesEntitiesRelations`.
  - [`app_inventory`](apps/app_inventory/models.py): `ProductTemplate`,
    `InvoiceItem`, `Product`.
  - [`app_transaction`](apps/app_transaction/models.py): `Transaction`.
  - [`app_adjustment`](apps/app_adjustment/models.py): `Adjustment`.
  - [`app_operation`](apps/app_operation/models/proxies/): the 10 operation
    proxies without docstrings (`CashInjectionOperation`,
    `CashWithdrawalOperation`, `ExpenseOperation`, `InternalTransferOperation`,
    `LoanOperation`, `ProjectFundingOperation`, `ProjectRefundOperation`,
    `PurchaseOperation`, `SaleOperation`, `WorkerAdvanceOperation`).
- Docstrings describe each model's role, key fields and invariants (immutability,
  reversibility, stock/money effects), matching the surrounding code style.

### Verification
- Re-ran the model-class scanner: **every model class** in the project now has a
  class docstring; **0 syntax errors**.
- `manage.py check` clean.
- Full app test suite **1,445 tests OK**
  (`manage.py test apps --parallel=10 --keepdb`).

## 2026-09-02 — Module docstrings across the codebase

Added a purpose / overview docstring at the top of every project source module
that was missing one, so each module states what it provides.

### Added
- Module docstrings for **98 source modules** that previously had none, across
  the 8 apps (`app_adjustment`, `app_animal`, `app_base`, `app_entity`,
  `app_inventory`, `app_operation`, `app_report`, `app_transaction`) and the
  `farm/` project package — models, views, forms, urls, admin, apps.py, managers,
  mixins, templatetags, management commands, operation proxies and the
  `__init__.py` public namespaces.
- Purpose docstrings for **14 empty package `__init__.py` markers**.
- Kept style consistent with existing module docstrings (concise, English,
  `:class:`/`:mod:` cross-references). Excluded tests, migrations and
  `debug_tools`/`ui_tests` as planned.

### Verification
- Re-ran the module-docstring scanner: **0 source modules missing** a module
  docstring, **0 syntax errors**.
- `manage.py check` clean.
- Full app test suite **1,445 tests OK**
  (`manage.py test apps --parallel=10 --keepdb`). The `ui_tests` browser suite
  was not run (repo convention); its harness errors are unrelated to this change.
- Note: `apps/app_base/__init__.py` remains an empty package marker — its inode
  cannot be written on this filesystem (OS I/O error on every write path), so it
  was left as the conventional empty `__init__.py`.

## 2026-09-02 — Complete Arabic (ar) translation of the UI

Completed the Arabic localization of the whole application. The Arabic catalog
([`locale/ar/LC_MESSAGES/django.po`](locale/ar/LC_MESSAGES/django.po)) previously
covered only ~486 strings from an April snapshot; the current codebase carries
~1,216 translation-wrapped strings, so roughly **814 UI strings fell back to
English** when Arabic was selected.

### Changed
- Expanded the Arabic catalog from **486 → 1,216** message entries (labels,
  buttons, help text, validation messages, report headings, statuses, and
  screen text) across all apps and templates.
- Translated **6 plural counters** (`product(s)`, `movement(s)`, `item(s)`,
  `operation(s)`, `period(s)`, `transaction(s)`) with the full **6-form Arabic
  plural** set matching the catalog's `Plural-Forms` rule.
- Recompiled the binary catalog [`django.mo`](locale/ar/LC_MESSAGES/django.mo)
  from the updated `.po` (it had been stale since 2026-04-16).
- Pruned **84 stale entries** that no longer correspond to any string in the
  current source (removed features/old file paths).

### Verification
- All translation keys present in the source are now in the catalog and every
  entry has a non-empty Arabic translation.
- Confirmed end-to-end via Django: `Accounting System`, reports, forms and
  RTL screens resolve to Arabic, and plural counters inflect correctly
  (e.g. `7 عمليات`, `2 منتجان`, `12 حركةً`).
- `manage.py check` clean; full test suite **1,471 tests OK** (126 app_base /
  app_report / app_adjustment + 1,345 across the other apps).

## 2026-09-01 — Full UI test coverage for all operation actions

Completed the spec-driven browser UI suite for **every operation action's happy
path** ([`ai-plans/auto-ui-test-suite-plan.md`](ai-plans/auto-ui-test-suite-plan.md)),
checking all expected visible results per operation and honouring the dependency
chain between operations (e.g. a Sale requires an active project, received
purchase stock, and an active client). The full `ui_tests` suite now runs
**54 tests OK** (was 44).

### Added
- op_13 **Purchase** happy path ([`ui_tests/operations/test_purchase.py`](ui_tests/operations/test_purchase.py)):
  wizard create → receive items → pay → reverse; asserts flash, detail totals,
  movement status, fund movement and settlement.
- op_14 **Sale** happy path ([`ui_tests/operations/test_sale.py`](ui_tests/operations/test_sale.py)):
  dependency-aware (active project + received purchase stock + active funded
  client), wizard create → dispatch goods → collect → reverse (movement undone first).
- op_17 **Birth** happy path ([`ui_tests/operations/test_birth.py`](ui_tests/operations/test_birth.py)):
  mother → newborn; auto inbound movement, ACTIVE newborn, no transactions, reverse
  removes the newborn.
- op_18 **Death** happy path ([`ui_tests/operations/test_death.py`](ui_tests/operations/test_death.py)):
  write-off an existing animal; DEAD status, reverse restores ACTIVE.
- op_19 **Consumption** happy path ([`ui_tests/operations/test_consumption.py`](ui_tests/operations/test_consumption.py)):
  consume a FEED batch; CONSUMED status, reverse restores ACTIVE.
- Wizard/frame helpers in [`ui_tests/base.py`](ui_tests/base.py): `click_wizard_next`,
  `goto_query`, `fill_date`, `reverse_transaction`; `make_product_template` now
  derives the tracking mode from the nature in [`ui_tests/operations/helpers.py`](ui_tests/operations/helpers.py);
  new clauses registered in [`ui_tests/manifest.py`](ui_tests/manifest.py).

### Fixed
- [`invoice_formset.html`](apps/app_operation/templates/app_operation/snippets/create-form/invoice_formset.html)
  now renders the select-mode `selected_product` picker for **Death/Consumption**
  create forms — previously only the create-mode `product_template` was rendered,
  leaving those forms unusable through the browser (spec §8 contract restored).
- Pre-existing UI tests: Capital Gain/Loss evaluation now fills the required `date`
  field; Expense happy path reverses the payment transaction before the operation
  reversal (matching the VR3 reversal guard).

---

## 2026-09-01 — Fresh refactor scan: logging standardization & error-details dedup

A behavior-preserving cleanup following the fresh refactor scan
([`ai-plans/fresh-refactor-scan-plan.md`](ai-plans/fresh-refactor-scan-plan.md)). Verified
with `manage.py check`, `makemigrations --check` (no changes), and the full non-UI suite
(**1469 tests OK**).

### Refactor
- Replaced all **12 raw `traceback.print_exc()`** calls with structured
  `logger.exception(...)` in [`apps/app_inventory/views.py`](apps/app_inventory/views.py),
  [`apps/app_base/reversal.py`](apps/app_base/reversal.py), and the operation
  `record_transaction` / `evaluation` / `base` views; removed now-unused `traceback`
  imports.
- Added [`build_error_details()`](apps/app_base/logging_utils.py) to
  [`apps/app_base/logging_utils.py`](apps/app_base/logging_utils.py) and refactored the
  25+ duplicated `error_details = {...}` exception blocks (entity views, wizard steps,
  category views, reversal, operation views) to delegate to it — log/audit/message
  strings preserved byte-for-byte.

---

## 2026-09-01 — Code quality & refactoring sweep (Phase 2)

A large, mostly behavior-preserving refactoring pass across views, models, and shared
helpers. See [`ai-plans/IMPLEMENTED_PLANS_SUMMARY.md`](ai-plans/IMPLEMENTED_PLANS_SUMMARY.md)
for the consolidated plan record and [`ai-plans/long-function-refactor-phase-2-plan.md`](ai-plans/long-function-refactor-phase-2-plan.md).

### Refactor
- Split long functions/methods project-wide per the phase-2 plan (phases 2–10),
  including the earlier Phase 3 pass.
- Converted function-based views to **class-based views** ([`877c536`]).
- Split [`AddStakeholderView`] into focused methods and added tests ([`0db29c4`]).
- Extracted shared helpers across apps and split long functions ([`6b0e99b`]).
- Moved POST/business logic into models, forms, and shared helpers
  ([`01ad71c`]); decoupled `EvaluationCreateView` from `OperationCreateView`
  ([`8c8baa0`]).
- Consolidated the stock-detail direction queryset into
  `stock.portfolio_direction_q` ([`de14d77`]).
- Removed `Entity.fund` property and its `hasattr` sentinel ([`9d508ef`]).
- Replaced the custom debug/audit machinery with **standard Python logging**
  ([`bc0399e`]).
- Dead-code removal: Phase 0 cleanup ([`7f81264`]), a second cleanup sweep
  ([`c031b11`]), and removal of the dead `initial_period` signal ([`b166923`]).

### Fixed
- Implemented the **VA3 guard**: an item's quantity can no longer shrink below the
  quantity already moved ([`a02eee3`]).

### Docs
- Consolidated implemented `ai-plans/*.md` into
  [`ai-plans/IMPLEMENTED_PLANS_SUMMARY.md`](ai-plans/IMPLEMENTED_PLANS_SUMMARY.md)
  and removed the per-plan files that were fully implemented.
- Fixed broken markdown links across the `docs/` tree ([`921dd01`]).
- Merged the Capital Gain & Capital Loss specs into a single
  `capital_valuation_operation.md` ([`733ba9f`]).
- Added this `CHANGES.md`.

### Other
- Added a [`VERSION`](VERSION) file at the repo root, establishing a semantic
  versioning baseline (`1.0.0`) for the project.

---
 
 ## 2026-08-15 — Reports, operation mixins, proxy merges, UI test suite

### Added
- **Financial statements UI** in a new `apps/app_report` app: hub + Income Statement,
  Balance Sheet, Cash Flow, and Statement of Changes in Equity, period-scoped with
  drill-down links and print-friendly layouts ([`60a1326`]).
- Selenium UI test suite phases: Phase 0 harness + op_1 clauses ([`8fc54c5`]),
  Phase 1 one-shot operations op_2–op_7 / op_15 ([`ad6544a`]), and payable-op /
  global clause tests (loan, worker advance, auth, entities, crosscutting)
  ([`64bf66e`]).

### Refactor
- Extracted inventory behavior from `Operation` into mixins
  (`InventoryOperationMixin`, `StockEventMixin`) ([`ba9c565`]).
- Abstracted one-shot operation config via `OneShotTransactionMixin` ([`0b01b9e`]).
- Merged `CapitalGainOperation` + `CapitalLossOperation` into a single
  `CapitalValuationOperation` proxy ([`982f289`]).
- Merged `CorrectionCreditOperation` + `CorrectionDebitOperation` into a single
  `CorrectionOperation` proxy ([`6fcf4d7`]).

### Other
- "Fast testing" settings optimization for `manage.py test` ([`5173aee`]).

---

## 2026-08-14 — Spec test-pinning & stock-event cleanup

### Fixed
- Strip accounting/transaction mixins from the 5 stock-event operations (Birth, Death,
  Consumption, Capital Gain, Capital Loss) so they no longer create `Transaction`
  rows ([`1d7ff7e`]).
- Replaced the `InvoiceItem` M2M value link for Capital Gain/Loss with a dedicated
  `ProductCapitalValuation` table ([`1bfc930`]).

### Tests
- Closed `op_19` consumption spec coverage gaps ([`2e0ecb5`]).
- Added comprehensive Death (`op_18`) coverage ([`7dc3ba3`]).
- Closed Birth (`op_17`) spec coverage gaps ([`df00a23`]).
- Closed operations spec test-coverage gaps (VR4 guard, SR9/SR10) ([`91f55d6`]).

### Docs
- Pinned every operation contract branch to its test ([`887991a`]).
- Fully rewrote the 5 stock-event operation specs to remove stale transaction/COGS
  references ([`b04d93d`]); synced `stock.md` with the stock-event specs ([`de28a65`]).
- Added the financial reports feature spec ([`514f185`]) and stripped Arabic from it,
  adding model-level calculation recipes ([`34c71c7`]).

---

## 2026-08-13 — Movement-based inventory, sale rework, spec V2 contracts

### Added / Changed
- **Dropped `ProductLedgerEntry`**; stock is now computed from movement lines via
  [`apps/app_inventory/stock.py`](apps/app_inventory/stock.py) ([`10598ac`]).
- **Sale from existing stock**: the sale wizard is now the only sale path, selecting
  the seller's existing products (`f778a77`).
- Moved `MedicalRecord` into a new `apps/app_animal` app ([`f0ad0cf`]).
- Birth double-count fix: made virtual value ops (Birth/Death/Capital Gain/Loss)
  **non-cash** and switched `FinancialPeriod.end_assets` to movement-based inventory
  value ([`c40fc05`]).
- Removed **Profit Distribution & Loss Coverage** operations ([`53901b4`]).
- Allowed purchase operation reversal once payments and movements are reversed
  ([`194ea5b`]).
- External and virtual funds may now pay without balance checks ([`13c5c0e`]).
- Restricted the Birth mother picker to ACTIVE female/mixed animals (VC17)
  ([`9f8e2f2`]).
- Added a red-outlined **Reverse** link beside Print on the operation detail page
  ([`2f72bc0`]).
- Removed dead code ([`a311d83`]).
- Widened nearly every operation spec to the **v2 contract format** (cash injection
  [`5bc51fc`], withdrawal [`2963b36`], funding/refund [`e94e05f`], transfer [`5af8fc1`],
  loan [`055e9cd`], expense [`8787ac6`], purchase [`5fa98ed`], sale [`eef9ec8`],
  correction [`3b6740c`], birth/death [`58362a1`], consumption [`88f1acf`],
  capital gain/loss [`0fbf349`]).

### Tests
- Added focused Internal Transfer tests for SC3, SR9, SR10 ([`3fe2951`]).
- Pinned reversal-op-owns-no-txs (CC35/CD35) for correction ([`9dc53d2`]).
- Closed stock spec coverage gaps in `app_inventory` ([`4c793e0`]).

---

## 2026-08-12 — UI rework, loan fixes, test overhaul

### Added / Changed
- Reworked **stock detail** with per-product physically-present cards, and added a new
  **stock history** page ([`ea403fb`]).
- Marked reversed-born products as removed and enforced product ownership
  ([`09f49eb`]).
- Blocked loan repayment without disbursement and capped repayments by the paid sum
  ([`0fd6150`]).
- Excluded reversal mirrors from payables and receivables ([`d710c41`]).
- Showed source-fund balance on operation and transaction create pages ([`3bbd37d`]).
- Showed payables, receivables, and stock value on the entity detail page ([`c7f587a`]).
- Reworked the operations list with a balance card, statuses, and progress bars
  ([`3498e2f`]).
- Improved operation-detail navigation and settlement actions ([`a334b59`]).
- Restored the repaid state after a repayment transaction is reversed ([`fdb8cfb`]).
- Added an entity transactions list view for balance tracking ([`a3d841a`]).

### Tests
- Overhauled the operation test suite with granular one-side-effect-per-test coverage
  ([`a628b08`]).
- Added the internal entity stock-transfer plan and updated the TODO tracker
  ([`a3b799b`]).

---

## 2026-08-10/08-11 — Animal tracking, seeding, integrity

### Added
- Animal tracking fields on `ProductTemplate` / `Product` and a new `MedicalRecord`
  model ([`e0c4605`], [`519f100`], [`eb7df55`]).
- Captured newborn gender, birth date, and mother in birth operations ([`48a2aa9`]).
- Seeded animal templates by **species × stage × gender** ([`869790b`]).
- Individual-animal tracking, closed-period guards, and inventory-integrity fixes
  ([`4b74127`]).
- Improved login redirect behavior ([`f67c10f`]).

---

## 2026-05 — Financial periods, logging, UI test expansion

### Added / Changed
- Added financial-period views and balance-calculation methods ([`666df06`]).
- Refactored `FinancialPeriod` lifecycle to automatic reconciliation ([`f3bd8db`]) and
  converted `FinancialPeriod.amount` from a stored field to a calculated property
  ([`b2cf717`]).
- Blocked manual period creation for active entities with existing periods
  ([`65b36df`]) and switched the period-creation guard to a redirect-with-messages
  ([`024aed6`]).
- Added a comprehensive navigation row across all views ([`035044d`]).
- Applied comprehensive logging across the entire project ([`77199e1`], [`8aef009`]),
  with test-mode guards on `DebugContext` ([`2494a4a`]).
- `InvoiceItem` now respects adjustments ([`3b44432`]); flattened products on deferred
  movement ([`ccf53cb`]).
- Added paid/remaining amount columns to the operation list ([`39afd97`]).

### Tests
- Expanded the UI test suite to cover 10 key views across all modules ([`80ebec0`]) and
  fixed viewport/authentication handling ([`66efaf5`]).
- Split test files into one file per test class (29 → 135 files) ([`e7a71b6`]).

---

## 2026-04 — Core implementation & early tests

### Added
- Project setup and the personal-operation model ([`3bdb63e`]).
- Expense & financial categories ([`dde5cd8`]).
- Adjustments implementation ([`df0d558`]).
- Fixed the post-save task dispatch key matching in `BaseModel` / `Operation`
  ([`70fce21`]) and the purchase wizard ([`fabedda`]).

### Tests
- Cash-injection test ([`0652051`]), AI tests ([`c79548d`]), test suites for
  Capital Loss / Internal Transfer / Loan and spec-file renames ([`3545b93`]),
  financial-period tests ([`76c7e57`]), and distribution-plan tests ([`39277a9`]).

---

## 2026-03 — Project inception

- Initial Entity model & views (person, project, category, fund) ([`c23fd37`]).
- Moved "get related entities" logic to the operation proxy ([`bc7631f`]).
- Fixes to adjustments ([`07b132e`]).
- Expense & categories groundwork ([`dde5cd8`]).



## How this file is maintained

- Grouped by date (most recent first), then by type (Added / Changed / Fixed / Tests /
  Docs / Refactor / Other).
- References the relevant git commit(s) and related planning documents in
  [`ai-plans/`](ai-plans/).
- For feature-level behavior, see the specs in [`docs/specs/`](docs/specs/) and the
  consolidated [`ai-plans/IMPLEMENTED_PLANS_SUMMARY.md`](ai-plans/IMPLEMENTED_PLANS_SUMMARY.md).
