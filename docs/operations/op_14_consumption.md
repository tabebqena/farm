# Consumption — Operation Contract

**Epic:** Inventory / Livestock — One-Shot (stock event)
**Type:** Stock event (no accounting transactions), removes assets (`has_invoice=True`)
**Actions:** `create`, `reverse` (auto `move items`)
**Contract status:** v3 — Consumption is a **stock event**, not an accounting operation: it creates **no** `Transaction` rows, has no payment/settlement/repayment/adjustment machinery, and is **not** assigned to a financial period (period assignment was removed; date gating is the entry floor + books lock only).

> **Primary source of contract.** This document is the authoritative contract for the **Consumption** operation.
> Every clause below names its implementing code (model → mixin → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> See [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md) for the shared structure and
> [`op_1_cash_injection.md`](op_1_cash_injection.md) for a fully worked example.
> The physical movement layer a consumption writes to (auto outbound lines, status CONSUMED, quick-consume shortcut) is the [`stock.md`](../features/stock.md) contract — keep that spec in sync when this operation's movement behavior changes.

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.CONSUMPTION` (`"CONSUMPTION"`) | |
| Proxy class | `ConsumptionOperation` | |
| URL slug | `"consumption"` | |
| Label | `"Consumption"` | |
| Theme | `danger` / `bi-box-arrow-up-right` (inherited default) | |
| Source role | `url` (must be a Project) | |
| Destination role | `system` | |
| Registered in | `PROXY_MAP` | |

**Configuration flags**:

| Flag | Value | Meaning |
|------|-------|---------|
| `can_pay` | `False` | no payment action |
| `is_partially_payable` | `False` | n/a (no settlement) |
| `check_balance_on_payment` | `False` | n/a (no payment) |
| `has_category` | `False` | no financial category |
| `has_repayment` | `False` | no repayment action |
| `has_invoice` | `True` | invoice items (selected existing products) + auto inventory movements |
| `creates_assets` | `False` | links to **existing** assets; no lazy product creation |
| `is_adjustable` / `is_items_adjustable` | `False` | no accounting or item adjustments |

> **No accounting mixins.** `ConsumptionOperation` inherits only `ImmutableMixin`,
> `AmountCleanMixin`, `OfficerMixin`, `ReversableModel`, `BaseModel` (via the lean `Operation`
> base) plus the shared `StockEventMixin` (non-accounting config) and `InventoryOperationMixin`
> (inventory engine). It does **not** inherit `LinkedIssuanceTransactionMixin`,
> `LinkedPaymentTransactionMixin`, `LinkedRePaymentTransactionMixin` or `AdjustableMixin` —
> so no transactions, no settlement, no repayment, no adjustments, no COGS in `profit_loss()`.

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy class + type-specific config + `clean_source`/`clean_destination` + `project` | |
| Proxy registry / URL→class resolution | |
| Shared `Operation` engine (`clean`, `save`, `reverse`, `create`, `resolve_request`, period assignment, reversable tx types) + `InventoryOperationMixin` (`save_inventory`, `_auto_create_inventory_movements`, reversal dependency guard, inventory ownership helpers) | |
| Operation type enum | |

### 2.2 Core engine (mixins / base)

| Concern | Implementing code |
|---------|-------------------|
| Immutability of `source`/`destination`/`amount`/`period` | `ImmutableMixin` + `_immutable_fields` |
| Amount must be > 0 | `AmountCleanMixin` |
| Officer must be staff + active | `OfficerMixin` |
| Reversal mechanics (clone, `reversal_of`, guards) | `ReversableModel` + `Operation.reverse()` |
| Effective amount == amount (not adjustable) | `Operation.effective_amount` (base fallback) |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| **None** — Consumption creates no `Transaction` rows | (no transaction mixins inherited) |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Fund balance never affected (no payment, no COGS) | `Entity.balance_at` (no Consumption tx types) |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 Inventory layer (consumption-specific)

| Concern | Implementing code |
|---------|-------------------|
| Consumable template gating: FEED/MEDICINE nature **and** `can_be_consumed=True`; ANIMAL always rejected | (`accepts_operation`), `can_be_consumed` gating, nature allow-list |
| Product selection (existing asset, not created) — `InvoiceItemSelectFormSet` | + `_build_formset` |
| Ownership guard: selected product belongs to the source project | `save_inventory` + `InventoryMovementLine.clean` |
| Availability guard: quantity ≤ physically-present on-hand (movement-ledger) | `_validate_availability` + `InventoryMovementLine.clean` |
| Unit consistency: quantity multiple of `product_template.minimum_quantity` | `InventoryMovementLine.clean` |
| Auto outbound movement lines; product status ACTIVE while partial on-hand remains, CONSUMED once fully written off (net presence 0); restored to ACTIVE on reversal | `Product.status` |
| Movement-based valuation (`movement_state`, `inventory_value`) — consumed value leaves inventory **once**; the movement line **is** the ledger (no separate `ProductLedgerEntry` table) | `inventory_value`, `_OUTBOUND_TYPES` |
| Reversal dependency guard (products moved again later) | `Operation.reverse()` |

### 2.6 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (generic — resolves the project URL source + system destination, builds the select formset) | `OperationCreateView` |
| Product picker (consumable + on-hand only, useful option labels, max allowed) | `InvoiceItemSelectForm` / `ProductSelect` |
| Create-form selection guards (per-line cap, unit increment, one line per product) | `InvoiceItemSelectForm.clean` / `BaseInvoiceItemSelectFormSet.clean` |
| POST parsing/validation | `OperationDataValidator` |
| Quick-consume view (one-step from stock detail) | `quick_consume` |
| Reverse view (reason required) | `operation_reverse_view` |
| Detail view (aggregate amount + movement lines + reversal action; no payment/settlement UI) | `operation_detail_view` |
| URL: `/<pk>/<op_type>/create` (op_type = `consumption`) | |
| URL: `entity/<int:entity_pk>/stock/consume/` (name `quick_consume`) | |
| URL: `/<pk>/reverse/` | |
| URL: `/<pk>/detail/` | |
| Templates | |

### 2.7 Tests

| Concern | Test file |
|---------|-----------|
| Create branches (movement lines, status, no transactions, no period assigned, non-cash) | `test_consumption_consumption_create` (`ConsumptionCreateTest` + `ConsumptionCreateValidationTest`) |
| Reverse branches (reversal record, no counter-tx, auto lines reversed, ledger negation, status CONSUMED→ACTIVE, VR1/VR2/VR4, SR10) | `test_consumption_consumption_reversal` (`ConsumptionReversalTest`) |
| Stock detail/history UI branches | `test_consumption_stock_detail` (`ConsumptionStockDetailTest`) |
| One-step quick-consume branches | `test_quick_consume_from_stock` (`QuickConsumeFromStockTest`) |
| Full create-form selection/availability/duplicate branches | `test_views_consumption_create_form` (`ConsumptionCreateFormSelectionTests` + `ConsumptionCreateFormPostTests`) |

---

## 3. Money flow & entities

- **Source (role):** the **Project** entity in the URL (`is_project=True`). It owns the consumed asset.
- **Destination (role):** the single **System** entity (`is_system=True`). Virtual.
- **No transactions are created.** A consumption removes the consumed asset's value **exactly once**, via movement-based inventory value (`inventory_value()`). The project's fund balance, payables and receivables are **never** affected, and `profit_loss()` is **not** reduced (no COGS).

---

## 4. Settlement model

There is **no settlement model** — Consumption does not inherit the payment/settlement machinery.
`amount_settled`, `is_fully_settled`, `amount_remaining_to_settle`, `payment_transactions` do
**not** exist on a `ConsumptionOperation`. The operation's value lives in inventory.

---

## 5. Actions

### 5.1 `create`

Entry points: model `ConsumptionOperation.save()` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()`, then the invoice formset → `save_inventory()` → `_auto_create_inventory_movements()`.

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source is Project | `source.is_project` | `ValidationError` | `"Consumption source must be a Project entity."` | `clean_source` | `ConsumptionCreateValidationTest.test_source_must_be_a_project_entity` / `test_source_system_entity_raises_validation_error` — mirror of [`op_13`](op_13_death.md) VC1 |
| VC2 | Destination is System | `destination.is_system` | `ValidationError` | `"Consumption destination must be the System entity."` | `clean_destination` | `ConsumptionCreateValidationTest.test_destination_must_be_system_entity` / `test_destination_person_entity_raises_validation_error` — mirror of [`op_13`](op_13_death.md) VC2 |
| VC3 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `ConsumptionCreateValidationTest.test_source_must_be_active` |
| VC4 | Destination entity active | `destination.active` | `ValidationError` | same as VC3 | `Operation.clean()` | shared engine suite (System always active) |
| VC5 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `ConsumptionCreateValidationTest.test_amount_zero_raises_validation_error` / `test_amount_negative_raises_validation_error` |
| VC6 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `ConsumptionCreateValidationTest.test_officer_must_be_a_staff_user` |
| VC7 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `ConsumptionCreateValidationTest.test_officer_must_be_active` |
| VC8 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC10 | Template is consumable | `nature ∈ {FEED, MEDICINE}` **and** `can_be_consumed=True` (ANIMAL is always rejected — `can_be_consumed` forced off) | `ValidationError` | template rejected by `accepts_operation(CONSUMPTION)` | `ProductTemplate.accepts_operation` + nature allow-list | `ConsumptionCreateTest.test_non_consumable_template_rejected_for_consumption` (ANIMAL) / `test_non_consumable_flag_rejected_for_consumption` (FEED `can_be_consumed=False`) |
| VC11 | Product linked (must be an existing asset) | `selected_product` present on the invoice item | form/`ValidationError` | missing-product error | `InvoiceItemSelectFormSet` + `save_inventory` | implied by create flow |
| VC12 | Ownership — product belongs to source project | `selected.entity == inventory_owner_entity` | `ValidationError` | `"Product '%(p)s' does not belong to '%(entity)s' and cannot be used in this operation."` | `save_inventory` + `InventoryMovementLine.clean` | shared inventory suite (`QuickConsumeFromStockTest.test_quick_consume_rejects_product_not_in_entity`) |
| VC13 | Availability — quantity ≤ on-hand | `quantity ≤ movement_state(product, as_of=date)["quantity"]` | `ValidationError` | availability error | `InventoryMovementLine.clean` + `_auto_create_inventory_movements` | shared inventory suite (`QuickConsumeFromStockTest.test_quick_consume_over_consumption_is_rejected`; `InventoryMovementCreationTest.test_consumption_movement_rejects_qty_beyond_on_hand`) |
| VC14 | Unit consistency | quantity is a multiple of `product_template.minimum_quantity` | `ValidationError` | unit-step error | `InventoryMovementLine.clean` | shared inventory suite (`QuickConsumeFromStockTest.test_quick_consume_rejects_quantity_not_multiple_of_minimum`) |
| VC15 | Product not already terminal | `Product.status` is not CONSUMED/SOLD/DEAD/REMOVED (unless reversal/adjustment) | `ValidationError` | `"Product '%(id)s' has status %(status)s and cannot be used in new operations."` | `Product.validate_active` | `ConsumptionCreateTest.test_consumed_product_validate_active_blocks_reuse` |
| VC16 | One line per product | each `selected_product` appears on at most one row | row error, no operation | `"'%(product)s' is already selected on another line."` | `BaseInvoiceItemSelectFormSet.clean` | `test_views_consumption_create_form.ConsumptionCreateFormPostTests.test_duplicate_product_lines_are_rejected` |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | No transactions created | `get_all_transactions().count() == 0` (no issuance, no payment) | (no transaction mixins) | `ConsumptionCreateTest.test_create_creates_no_transactions` |
| SC2 | No settlement machinery | `amount_settled`/`is_fully_settled`/`create_payment_transaction` absent | (no payment mixin) | `ConsumptionCreateTest.test_no_period_and_no_settlement_machinery` |
| SC3 | No cash flow / fund unchanged | `balance_at()` unaffected by consumption (no payment, no COGS) | `Entity.balance_at` | `ConsumptionCreateTest.test_create_does_not_drain_fund_balance` |
| SC4 | Auto outbound movement lines | one movement line per item at item qty (shared `group_key`), linked to the selected product, valued at the product's carried cost | `_auto_create_inventory_movements` | `ConsumptionCreateTest.test_create_auto_creates_movement_line` · `test_movement_line_uses_the_selected_product` · `test_movement_line_quantity_matches_invoice_item` · `test_multiple_items_each_get_a_movement_line_with_shared_group` |
| SC5 | Product status: ACTIVE → CONSUMED at zero on-hand | the consumed product's movement-based `status` derives from the net movement presence: while the remaining on-hand quantity is `> 0` (partial consumption, e.g. 2 of 5) the product stays **ACTIVE**; once the net quantity reaches `0` (fully consumed) the status becomes **CONSUMED**. Physically moved (not obligated-only) | `Product.status` | `ConsumptionCreateTest.test_create_marks_product_consumed` · `test_partial_consumption_keeps_product_active` · `test_consumed_product_is_physically_moved` |
| SC6 | Inventory value drops once | `inventory_value()` decreases by the carried cost (net presence → 0) | `movement_state` + `inventory_value` | `ConsumptionCreateTest.test_create_writes_movement_and_issuance_ledger_entries` |
| SC7 | No period assigned | the operation carries **no** financial period (period assignment was removed); date gating is the entry floor + books lock | (periods removed) | `ConsumptionCreateTest.test_no_period_and_no_settlement_machinery` |
| SC8 | profit_loss unchanged | consumption is not an accounting transaction → `profit_loss()` is unaffected | `Entity.profit_loss` | `ConsumptionCreateTest.test_create_does_not_change_profit_loss` |

#### 5.1.3 `quick-consume` from stock (one-step shortcut)

A lightweight entry point on the stock detail page that removes the friction of the full consumption form for daily feeding: pick the product and a quantity, click **Consume**, and the whole pipeline runs in one POST.

- View: `quick_consume()` — POSTs a minimal form (`product_id`, `quantity`, `unit_price`, optional `date`/`description`), builds the single-item formset internally, and delegates to the unchanged `ConsumptionOperation.create(...)` factory — so the auto movement line and the CONSUMED product status reuse the proven path (SC1–SC8). No transactions are created.
- Route: `entity/<int:entity_pk>/stock/consume/` (name `quick_consume`).
- Guards are checked in the view for a friendly message **and again at the model layer** via `InventoryMovementLine.clean()` / `save_inventory()`:

| # | Guard | Pass condition | Friendly message (view) | Enforced by | Pinned by test |
|---|-------|----------------|-------------------------|-------------|----------------|
| QC1 | Officer | `request.user.is_staff` | `"You must be an officer to consume from stock."` | `quick_consume` | `QuickConsumeFromStockTest.test_quick_consume_requires_officer` |
| QC2 | Ownership | `product.entity == entity` | `"Product does not belong to this stock."` | `quick_consume` | `QuickConsumeFromStockTest.test_quick_consume_rejects_product_not_in_entity` |
| QC3 | Consumable nature + flag | `product_template.accepts_operation(CONSUMPTION)` (FEED/MEDICINE + `can_be_consumed`) | `"'%(name)s' cannot be consumed."` | `quick_consume` | `QuickConsumeFromStockTest.test_quick_consume_rejects_non_consumable_nature` · `test_quick_consume_rejects_non_consumable_flag` |
| QC4 | Quantity > 0 | `quantity > 0` | `"Quantity must be greater than zero."` | `quick_consume` | `QuickConsumeFromStockTest.test_quick_consume_rejects_zero_quantity` · `test_quick_consume_rejects_invalid_quantity` |
| QC5 | Availability | `quantity ≤ movement_state(product, as_of=date)["quantity"]` | `"Insufficient stock: %(qty)s requested but only %(avail)s available."` | `quick_consume` | `QuickConsumeFromStockTest.test_quick_consume_over_consumption_is_rejected` |
| QC6 | Unit consistency | quantity multiple of `minimum_quantity` | `"Quantity %(qty)s must be a multiple of the minimum increment %(min)s."` | `quick_consume` | `QuickConsumeFromStockTest.test_quick_consume_rejects_quantity_not_multiple_of_minimum` |
| QC7 | Date parseable | optional `date` field is a valid date | `"Invalid date format."` | `quick_consume` | `QuickConsumeFromStockTest.test_quick_consume_rejects_invalid_date` · `test_quick_consume_rejects_invalid_unit_price` |
| QC8 | System entity available | a System entity exists (or is created) | — | `quick_consume` | structural |

- Redirects back to the stock detail page on success or error (Django message). The success path and the partial-consumption path are covered by the quick-consume tests (see §10).

#### 5.1.4 Full create form — multi-line selection

`/<project_pk>/consumption/create` is the aggregator form: it starts with one item row and **Add Item** appends more, so a daily feeding batch is recorded as **one** `ConsumptionOperation` (one reversal undoes the whole batch). For consumption the product picker is stock-aware:

- **Consumable only.** `InvoiceItemSelectForm` restricts `selected_product` to the project's products whose template `accepts_operation(CONSUMPTION)` (FEED/MEDICINE + `can_be_consumed=True`); ANIMAL / non-consumable templates never appear.
- **On-hand only.** Only products with a positive movement-based quantity as of the form date are offered (`stock.portfolio_queryset`), and each option carries its max allowed quantity.
- **Useful label.** Options read `"<template name> — <available> <unit> available"`, never the default `Product object (N)`.
- **Max allowed.** The option's `data-available`/`data-step`/`data-price` drive the row JS: the qty input gets `min`/`step`/`max`, the available quantity is shown, and the carried unit price is prefilled (editable).
- **Enforced, not just shown.** `InvoiceItemSelectForm.clean` rejects a row above the available quantity (VC13) or off the minimum increment (VC14); `BaseInvoiceItemSelectFormSet.clean` rejects the same product on two rows (VC16). The model layer keeps the final say on save (VC10/VC12/VC13/VC14/VC15).
- The **Add Item** row limit is therefore honest: a product can be consumed once, and never more than is physically present as of the operation date.

### 5.2 `reverse`

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `ConsumptionReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `ConsumptionReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No non-reversed adjustments | n/a — Consumption is not adjustable | never fails | — | `is_adjustable=False` | n/a |
| VR4 | Reversal dependency guard | none of the consumed products were moved again in a later non-reversed outbound op (SALE/DEATH/CONSUMPTION) | `ValidationError` | `"Cannot reverse this operation: its products were moved again in a later operation."` | `Operation.reverse()` | `ConsumptionReversalTest.test_reversal_blocked_when_product_moved_again_in_later_consumption` — partial consumption then full write-off |
| VR5 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `ConsumptionReversalTest.test_reverse_creates_reversal_record` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | structural (same engine as [`op_1`](op_1_cash_injection.md) SR2) |
| SR3 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | structural (same engine as [`op_1`](op_1_cash_injection.md) SR3) |
| SR4 | No counter-transactions | neither the original nor its reversal owns any `Transaction` | (no transaction mixins) | `ConsumptionReversalTest.test_reverse_creates_no_transactions` |
| SR5 | Auto movement lines reversed | one reversal line per original (equal qty, `reversal_of` link, same product); originals preserved | `Operation.reverse()` → `line.reverse()` | `ConsumptionReversalTest.test_reverse_reverses_auto_movement_lines` |
| SR6 | Ledger negated | the consumed product's net presence restored to its pre-consumption on-hand (`qty`/`value` back to baseline) | `movement_state` | `ConsumptionReversalTest.test_reverse_negates_ledger_entries` · `test_reverse_movement_ledger_negation_exact_set` |
| SR7 | Product status restored to ACTIVE | reversal-aware `Product.status` → `ACTIVE` (reversal operations are excluded from the status derivation) | `Product.status` | `ConsumptionReversalTest.test_reversed_product_returns_to_active_status` |
| SR8 | profit_loss unchanged | reversal does not touch `profit_loss()` | `Entity.profit_loss` | `ConsumptionReversalTest.test_reverse_does_not_change_profit_loss` |
| SR9 | Fund balance unchanged | neither the consumption nor its reversal affects `balance_at()` | `Entity.balance_at` | `ConsumptionReversalTest.test_reverse_keeps_fund_balance_unchanged` |
| SR10 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger, inventory value) | whole engine | `ConsumptionReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.3 `pay`

There is **no pay action** for Consumption — it has no payment machinery at all
(`create_payment_transaction` does not exist on the class). Payment-related code is never
reachable.

### 5.4 Immutability

`source`, `destination`, `amount` (and `period`) **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`. Shared with every operation (see [`op_1`](op_1_cash_injection.md) §5.4).

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **source project** (`_source_role = "url"`) — `Operation.url_entity`. Virtual parties are exempt from the entry-date floor/lock.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- Project is the only allowed source; System the only allowed destination — enforced at model (VC1/VC2).
- No transactions → the project's fund balance, payables and receivables are **never** affected by a consumption.
- The consumed asset's value leaves **exactly once**, via movement-based inventory value (`inventory_value()`); `reporting.balance_sheet` assets = cash + movement-based inventory + receivables, so a consumption reduces assets exactly once, via inventory.

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `POST/GET /<project_pk>/consumption/create` → `OperationCreateView` (generic; resolves the proxy via the `op_type` URL segment) |
| Source selection | the **Project** from the URL (`_source_role="url"`); no picker |
| Destination selection | locked to the single **System** entity (`_dest_role="system"`); no secondary-entity field |
| Category | hidden (no category) |
| Amount | computed from item totals (Σ quantity × unit_price, each line rounded half-up to the money quantum (`0.0001`, four decimals) via `line_total`) via `_compute_amount`; validated > 0 at model |
| Invoice items | `InvoiceItemSelectFormSet` (`creates_assets=False` → `_build_formset`) — one row per affected product, picking an **existing** product (`selected_product`) owned by the project |
| Consumable product | the picker offers only the project's products whose template is FEED/MEDICINE **and** `can_be_consumed=True` (`accepts_operation(CONSUMPTION)`) **and** physically on hand as of the form date (`stock.portfolio_queryset`); ANIMAL / non-consumable / zero-stock products are never selectable. Options show the template name + available quantity; the row's qty input is capped at the max allowed and the carried price is prefilled (editable) |
| One line per product | the same product cannot be selected on two rows (`BaseInvoiceItemSelectFormSet.clean`, VC16); `Add Item` is the multi-line aggregator (one operation per batch) |
| POST parsing | `OperationDataValidator` — date format, description, category (n/a), `amount_paid` (n/a, forced 0) |
| Quick-consume | stock detail `live` tab renders an inline form posting to `entity/<entity_pk>/stock/consume/` (name `quick_consume`) — see §5.1.3; redirects back to stock detail with a Django message |
| List entry | "Consumption" link |
| Detail | `operation_detail_view` — shows the operation total + auto movement lines + reversal action; **no** payment/settlement sections (rendered as one-shot) |
| Stock history | the consumed product's OUT movement appears on the Stock History page (`stock_history`); the `live` tab excludes CONSUMED products (`stock_detail`) |
| Reverse | `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

> **Create-form selection contract.** The full create form is stock-aware: `InvoiceItemSelectForm` filters to consumable, on-hand products and labels each option with its available quantity; the row JS shows the max allowed (`max`/`step` on the qty input) and the set validates the cap and the one-line-per-product rule on submit (VC13/VC14/VC16). See §5.1.4.

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source=project · VC2 dest=system · VC3 source active · VC4 dest active · VC5 amount>0 · VC6 officer staff · VC7 officer active · VC10 consumable FEED/MEDICINE (`can_be_consumed`) · VC11 product linked · VC12 ownership · VC13 availability ≤ on-hand · VC14 unit multiple · VC15 product not terminal · VC16 one line per product

**create form — selection:** only consumable, on-hand project products are listed; options carry the max allowed; over-cap, off-increment and duplicate rows are rejected before creation (§5.1.4)

**create — effects:** SC1 no transactions · SC2 no settlement machinery · SC3 no cash flow / fund unchanged · SC4 auto outbound lines · SC5 status ACTIVE/CONSUMED · SC6 inventory value ▼ once · SC7 no period assigned · SC8 profit_loss unchanged

**quick-consume — guards:** QC1 officer staff · QC2 ownership · QC3 consumable nature + flag · QC4 quantity > 0 · QC5 availability ≤ on-hand · QC6 unit multiple · QC7 date parseable · QC8 system entity present

**quick-consume — effects:** QCS1 delegates to `ConsumptionOperation.create(...)` → SC1–SC8 full pipeline in one POST

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no adjustments (n/a) · VR4 reversal dependency guard · VR5 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 identity copied · SR4 no counter-txs · SR5 auto lines reversed · SR6 ledger negated · SR7 status restored to ACTIVE · SR8 profit_loss unchanged · SR9 fund balance unchanged · SR10 differential invariant

**immutability:** IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| Auto movement line | `ConsumptionCreateTest.test_create_auto_creates_movement_line` · `test_movement_line_uses_the_selected_product` · `test_movement_line_quantity_matches_invoice_item` · `test_multiple_items_each_get_a_movement_line_with_shared_group` | SC4, VC11 |
| Ledger / stock state | `ConsumptionCreateTest.test_create_writes_movement_and_issuance_ledger_entries` | SC6 |
| Status: ACTIVE while partial → CONSUMED at zero | `ConsumptionCreateTest.test_partial_consumption_keeps_product_active` (partial → ACTIVE) + `test_create_marks_product_consumed` (zero → CONSUMED) | SC5 |
| Status reuse blocked | `ConsumptionCreateTest.test_consumed_product_validate_active_blocks_reuse` | VC15 |
| No transactions | `ConsumptionCreateTest.test_create_creates_no_transactions` | SC1 |
| No settlement machinery | `ConsumptionCreateTest.test_no_period_and_no_settlement_machinery` | SC2 |
| No cash flow / fund unchanged | `ConsumptionCreateTest.test_create_does_not_drain_fund_balance` | SC3 |
| profit_loss unchanged | `ConsumptionCreateTest.test_create_does_not_change_profit_loss` | SC8 |
| No period assigned | `ConsumptionCreateTest.test_no_period_and_no_settlement_machinery` | SC7 |
| Reverse happy path | `ConsumptionReversalTest.test_reverse_creates_reversal_record` | SR1 |
| Auto lines reversed | `ConsumptionReversalTest.test_reverse_reverses_auto_movement_lines` | SR5, SR6 |
| Ledger negation | `ConsumptionReversalTest.test_reverse_negates_ledger_entries` · `test_reverse_movement_ledger_negation_exact_set` | SR6 |
| No counter txs | `ConsumptionReversalTest.test_reverse_creates_no_transactions` | SR4 |
| Status restored ACTIVE | `ConsumptionReversalTest.test_reversed_product_returns_to_active_status` | SR7 |
| Reversal dependency guard | `ConsumptionReversalTest.test_reversal_blocked_when_product_moved_again_in_later_consumption` | VR4 |
| Already reversed / is-a-reversal | `ConsumptionReversalTest.test_cannot_reverse_already_reversed_operation` / `test_cannot_reverse_a_reversal` | VR1, VR2 |
| Differential invariant (create + reverse unchanged) | `ConsumptionReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR10 |
| Source role (model clean) | `ConsumptionCreateValidationTest.test_source_must_be_a_project_entity` / `test_source_system_entity_raises_validation_error` | VC1 |
| Destination role (model clean) | `ConsumptionCreateValidationTest.test_destination_must_be_system_entity` / `test_destination_person_entity_raises_validation_error` | VC2 |
| Template gating (full create pipeline) | `ConsumptionCreateTest.test_non_consumable_template_rejected_for_consumption` / `test_non_consumable_flag_rejected_for_consumption` | VC10 |
| Stock history shows OUT | `ConsumptionStockDetailTest.test_consumed_product_movement_in_stock_history` | SC4, SC5 (UI) |
| Live tab excludes consumed | `ConsumptionStockDetailTest.test_live_stock_excludes_consumed_product` | SC5 (UI) |
| Quick-consume full pipeline | `QuickConsumeFromStockTest.test_quick_consume_creates_full_pipeline` | QCS1, SC1–SC8 |
| Quick-consume form renders | `QuickConsumeFromStockTest.test_stock_detail_renders_quick_consume_form` | QC (UI) |
| Quick-consume partial | `QuickConsumeFromStockTest.test_quick_consume_partial_consumption` | QCS1 (partial) |
| Quick-consume availability | `QuickConsumeFromStockTest.test_quick_consume_over_consumption_is_rejected` | QC5, VC13 |
| Quick-consume officer | `QuickConsumeFromStockTest.test_quick_consume_requires_officer` | QC1, VC6 |
| Quick-consume nature | `QuickConsumeFromStockTest.test_quick_consume_rejects_non_consumable_nature` · `test_quick_consume_rejects_non_consumable_flag` | QC3, VC10 |
| Quick-consume ownership | `QuickConsumeFromStockTest.test_quick_consume_rejects_product_not_in_entity` | QC2, VC12 |
| Quick-consume unit / qty / date | `QuickConsumeFromStockTest.test_quick_consume_rejects_zero_quantity` · `test_quick_consume_rejects_invalid_quantity` · `test_quick_consume_rejects_quantity_not_multiple_of_minimum` · `test_quick_consume_rejects_invalid_date` · `test_quick_consume_rejects_invalid_unit_price` | QC4, QC6, QC7 |
| Create form — picker filtering / labels / max | `ConsumptionCreateFormSelectionTests.test_get_lists_only_consumable_on_hand_products` · `test_option_label_shows_name_and_available_quantity` · `test_options_expose_max_allowed_for_the_quantity_input` · `test_non_consumption_form_keeps_the_plain_picker` | VC10, VC12, VC13 (§5.1.4) |
| Create form — multi-line / cap / duplicates | `ConsumptionCreateFormPostTests.test_multiple_products_create_one_operation_with_one_line_each` · `test_consumption_equal_to_max_allowed_is_accepted` · `test_over_consumption_is_rejected` · `test_duplicate_product_lines_are_rejected` | SC4, VC13, VC16 |
| Create form — invalid picks / increments / empty | `ConsumptionCreateFormPostTests.test_non_consumable_product_is_rejected` · `test_zero_stock_product_is_rejected` · `test_foreign_product_is_rejected` · `test_quantity_not_multiple_of_minimum_is_rejected` · `test_blank_formset_is_rejected` | VC10, VC12, VC13, VC14, VC5 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** source **Project** (the System destination is excluded).

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Project | — | — | — | — | no Transaction; triggers the auto outbound movement |
| `move items` (auto) | Project | — | — | — | ▼ consumed qty × carried cost (`Product.unit_price`) | auto outbound `InventoryMovementLine`; no Transaction |
| `reverse` | Project | — | — | — | restored (net qty/value back to pre-consumption baseline) | auto movement reversal lines; no counter-Transaction |

`quick-consume` delegates to the same create path, so it has the same effects. `create` runs the auto movement in the same atomic save; the rows are split to pin the stock effect separately.
