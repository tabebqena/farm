# Death — Operation Contract

**Epic:** Inventory / Livestock — One-Shot (stock event)
**Type:** Stock event (no accounting transactions), removes assets (`has_invoice=True`)
**Actions:** `create`, `move items` (auto), `reverse`
**Contract status:** v2 (widened) — all branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Death** operation.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> See [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md) for the shared structure and
> [`op_1_cash_injection.md`](op_1_cash_injection.md) for a fully worked example.
> The physical movement layer a death writes to (auto outbound lines, status DEAD) is the [`stock.md`](../features/stock.md) contract — keep that spec in sync when this operation's movement behavior changes.

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.DEATH` (`"DEATH"`) | |
| Proxy class | `DeathOperation` | |
| URL slug | `"death"` | |
| Label | `"Death"` | |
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
| `creates_assets` | `False` (default) | links to **existing** assets; no lazy product creation |

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy class + type-specific config + `clean_source`/`clean_destination` + payment funds | |
| Proxy registry / URL→class resolution | |
| Shared `Operation` engine (`clean`, `save`, `reverse`, `create`, `resolve_request`, period assignment, reversable tx types) + `InventoryOperationMixin` (`save_inventory`, `_auto_create_inventory_movements`, reversal dependency guard, inventory ownership helpers); non-accounting config from `StockEventMixin` | |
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
| **None** — Death creates no `Transaction` rows | (no transaction mixins inherited) |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Fund balance never affected (no payment) | `Entity.balance_at` (no Death tx types are payment types) |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 Inventory layer (death-specific)

| Concern | Implementing code |
|---------|-------------------|
| Die-able template gating: ANIMAL nature **and** `can_die=True` | (`accepts_operation`), `can_die` field |
| Product selection (existing asset, not created) — `InvoiceItemSelectFormSet` | |
| Status-eligibility guard: selected product must be ACTIVE — not SOLD/DEAD/CONSUMED/REMOVED | `Product.validate_active` + `save_inventory` |
| Ownership guard: selected product belongs to the source project | `save_inventory` |
| Availability guard: quantity ≤ physically-present on-hand (movement-ledger) | `_auto_create_inventory_movements` + `InventoryMovementLine.clean` |
| Auto outbound movement lines; product status DEAD; restored to ACTIVE on reversal | `Product.status` |
| Movement-based valuation (`movement_state`, `inventory_value`) — dead value leaves inventory **once** | `inventory_value`, `_OUTBOUND_TYPES` |
| Reversal dependency guard (products moved again later) | `Operation.reverse()` |

### 2.6 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (dedicated Death) | `DeathCreateView` |
| POST parsing/validation | `OperationDataValidator` |
| Reverse view (reason required) | `operation_reverse_view` |
| Detail view (aggregate amount + movement lines + reversal action; no transaction list — Death creates no transactions) | `operation_detail_view` |
| URL: `/<pk>/death/create` | |
| URL: `/<pk>/reverse/` | |
| URL: `/<pk>/detail/` | |
| Templates | |

### 2.7 Tests

| Concern | Test file (plain name) |
|---------|------------------------|
| Create branches (config, validation, no transactions, no settlement machinery, movement lines, status DEAD, no period assigned) | `test_death_death_create` (`DeathCreateTest`, `DeathCreateInventoryTest`) |
| Reverse branches (reversal record, no counter-tx, auto lines reversed, ledger negation, status DEAD→ACTIVE) | `test_death_death_reversal` (`DeathReversalTest`) |
| `can_die` gating + animal-template rules | `test_death_death_create` (`DeathCreateInventoryTest.test_non_animal_template_rejected_for_death`), shared `test_animal_attributes` (`AcceptsOperationGatingTest`) |
| View contract — create route + reverse reason (VR6) | `test_views_death_create_and_reverse` (`DeathCreateViewTest`, `DeathReverseViewTest`) |

---

## 3. Money flow & entities

- **Source (role):** the **Project** entity in the URL (`is_project=True`). It owns the dead asset.
- **Destination (role):** the single **System** entity (`is_system=True`). Virtual.
- **No transactions are created.** A death reduces the project's `end_assets` **exactly once**, via movement-based inventory value (the dead animal's carried cost, `inventory_value()`). The project's fund balance, payables and receivables are never affected.

---

## 4. Settlement model

There is **no settlement model** — Death does not inherit the payment/settlement machinery.
`amount_settled`, `is_fully_settled`, `amount_remaining_to_settle`, `payment_transactions` do
**not** exist on a `DeathOperation`. The operation's value lives in inventory.

---

## 5. Actions

### 5.1 `create`

Entry points: model `DeathOperation.save()` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()`, then the invoice formset → `save_inventory()` → `_auto_create_inventory_movements()`.

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source is Project | `source.is_project` | `ValidationError` | `"Death source must be a Project entity."` | `clean_source` | `DeathCreateTest.test_source_must_be_a_project_entity`, `test_source_world_entity_raises_validation_error`, `test_source_system_entity_raises_validation_error` |
| VC2 | Destination is System | `destination.is_system` | `ValidationError` | `"Death destination must be the System entity."` | `clean_destination` | `DeathCreateTest.test_destination_must_be_system_entity`, `test_destination_person_entity_raises_validation_error` |
| VC3 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `DeathCreateTest.test_source_must_be_active` |
| VC4 | Destination entity active | `destination.active` | `ValidationError` | same as VC3 | `Operation.clean()` | shared engine suite |
| VC5 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `DeathCreateTest.test_amount_zero_raises_validation_error`, `test_amount_negative_raises_validation_error` |
| VC6 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `DeathCreateTest.test_officer_must_be_a_staff_user` |
| VC7 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `DeathCreateTest.test_officer_must_be_active` |
| VC8 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC10 | Template is die-able ANIMAL | `nature == ANIMAL` **and** `can_die=True` | `ValidationError` | template rejected by `accepts_operation(DEATH)` | `ProductTemplate.accepts_operation` | `DeathCreateInventoryTest.test_non_animal_template_rejected_for_death` (flow); shared `AcceptsOperationGatingTest.test_death_gated_by_can_die` (template) |
| VC11 | Product linked (must be an existing asset) | `selected_product` present on the invoice item | form/`ValidationError` | missing-product error | `InvoiceItemSelectFormSet` + `save_inventory` | `DeathCreateInventoryTest.test_create_movement_line_uses_selected_product` |
| VC12 | Product status eligible — ACTIVE (not SOLD/DEAD/CONSUMED/REMOVED) | `Product.status == ACTIVE` | `ValidationError` | `"Product '%(id)s' has status %(status)s and cannot be used in new operations."` | `Product.validate_active` + `save_inventory` | shared `test_product` (`test_validate_active_raises_for_dead_product`) |
| VC18 | Ownership — product belongs to source project | `selected.entity == inventory_owner_entity` | `ValidationError` | `"Product '%(p)s' does not belong to '%(entity)s' and cannot be used in this operation."` | `save_inventory` | shared inventory suite |
| VC19 | Availability — quantity ≤ on-hand | `quantity ≤ movement_state(product).quantity` | `ValidationError` | availability error | `InventoryMovementLine.clean` + `_auto_create_inventory_movements` | shared `test_inventory_movement` (`test_death_movement_rejects_qty_beyond_on_hand`) |
| VC20 | Unit consistency | quantity is a multiple of `product_template.minimum_quantity` | `ValidationError` | unit-step error | inventory form / movement clean | shared inventory suite |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | No transactions created | `get_all_transactions().count() == 0` (no issuance, no payment) | (no transaction mixins) | `DeathCreateTest.test_save_creates_no_transactions` |
| SC2 | No settlement machinery | `amount_settled`/`is_fully_settled`/`create_payment_transaction` absent | (no payment mixin) | `DeathCreateTest.test_no_period_and_no_settlement_machinery` |
| SC3 | Auto outbound movement lines | one movement line per item at item qty, valued at the product's carried cost | `_auto_create_inventory_movements` | `DeathCreateInventoryTest.test_create_auto_creates_outbound_movement_line`, `test_create_multiple_items_each_get_a_movement_line` |
| SC4 | Status DEAD | the written-off product `status == DEAD` | `Product.status` | `DeathCreateInventoryTest.test_create_marks_product_dead` |
| SC5 | Inventory value drops once | `inventory_value()` decreases by the carried cost | `movement_state` + `inventory_value` | `DeathCreateInventoryTest.test_create_drops_inventory_value_once`, `test_create_drops_movement_state_to_zero` |
| SC6 | No period assigned | the operation carries **no** financial period (period assignment was removed); date gating is the entry floor + books lock | (periods removed) | `DeathCreateTest.test_no_period_and_no_settlement_machinery` |
| SC7 | Fund balance unchanged | `balance_at()` unaffected (no payment) | `Entity.balance_at` | `DeathCreateInventoryTest.test_create_does_not_drain_fund_balance`, `test_create_leaves_payables_receivables_unchanged` |

### 5.2 `reverse`

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `DeathReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `DeathReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No explicit txs to reverse | Death creates no transactions, so `_reversable_transaction_types`/`_implicit_reversable_transaction_types` are empty and `_requires_transaction_reversal` returns `False` | never fails | — | `Operation._reversable_transaction_types` (`getattr`-guarded) + `ReversableModel._requires_transaction_reversal` | `DeathReversalTest.test_reverse_creates_no_transactions` |
| VR4 | Reversal dependency guard | none of the dead products were moved again in a later non-reversed outbound op | `ValidationError` | `"Cannot reverse this operation: its products were moved again in a later operation."` | `Operation.reverse()` | **Reachable only for partial deaths:** an **INDIVIDUAL** animal has quantity 1, so its death always writes off the full on-hand quantity — the product becomes terminal (DEAD) and `Product.validate_active()` blocks any later outbound move, making the guard unreachable for individuals. A **COMMODITY** animal product (e.g. a flock of 10,000 chickens with 100 dying) **can** die partially (VC19 allows `quantity ≤ on-hand`): the product stays ACTIVE with the remaining presence, so a later SALE/CONSUMPTION is possible and the guard **is reachable**. The guard is pinned by the reachable partial-outbound scenarios in the SALE and CONSUMPTION suites (`test_reversal_blocked_when_product_moved_again_in_later_sale` and `test_reversal_blocked_when_product_moved_again_in_later_consumption`) — the same `Operation.reverse()` clause. |
| VR5 | No non-reversed adjustments | n/a — Death is not adjustable | never fails | — | `is_adjustable=False` | n/a |
| VR6 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | `DeathReverseViewTest.test_reverse_view_rejects_missing_reason` |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `DeathReversalTest.test_reverse_creates_reversal_record` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `DeathReversalTest.test_reverse_marks_original_as_reversed` |
| SR3 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | structural (same engine as [`op_1`](op_1_cash_injection.md) SR3) |
| SR4 | No counter-transactions | neither the original nor its reversal owns any `Transaction` | (no transaction mixins) | `DeathReversalTest.test_reverse_creates_no_transactions` |
| SR5 | Auto movement lines reversed | one reversal line per original (equal qty, `reversal_of` link); originals preserved | `Operation.reverse()` → `line.reverse()` | `DeathReversalTest.test_reverse_reverses_auto_movement_lines` |
| SR6 | Ledger negated | the dead product's net presence restored to its pre-death on-hand (`qty`/`value` back to baseline) | `movement_state` | `DeathReversalTest.test_reverse_negates_ledger_entries`, `test_reverse_movement_ledger_negation_exact_set` |
| SR7 | Product status restored to ACTIVE | reversal-aware `Product.status` → `ACTIVE` (no resurrection of a dead stock item) | `Product.status` | `DeathReversalTest.test_reversed_product_returns_to_active_status` |
| SR8 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger, inventory value) | whole engine | `DeathReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.3 `pay`

There is **no pay action** for Death — it has no payment machinery at all (`create_payment_transaction`
does not exist on the class). Payment-related code is never reachable.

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
- No transactions → the project's fund balance, payables and receivables are **never** affected by a death.
- The dead asset's value leaves **exactly once** from movement-based inventory value (`inventory_value()`); `reporting.balance_sheet` assets = cash + movement-based inventory + receivables, so a death reduces assets exactly once, via inventory.
- System is **virtual**: `can_pay` always returns `True`, so deaths are never blocked by fund balance.

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `POST/GET /<project_pk>/death/create` → `DeathCreateView` |
| Source selection | the **Project** from the URL (`_source_role="url"`); no picker |
| Destination selection | locked to the single **System** entity (`_dest_role="system"`); no secondary-entity field |
| Category | hidden (no category) |
| Amount | computed from item totals; validated > 0 at model |
| Invoice items | `InvoiceItemSelectFormSet` (`creates_assets=False`) — one row per affected product, picking an **existing** product (`selected_product`) owned by the project |
| Die-able product | selection is restricted to **existing** products owned by the project (`InvoiceItemSelectForm` filters `selected_product` by `entity` only). The die-able / active / on-hand pre-filter described by the older draft is **not** applied in the picker — those rules are enforced at the model layer (`InvoiceItem.clean()` → `accepts_operation`, `InventoryMovementLine.clean` → availability/status/ownership). **TODO(code):** pre-filter the picker queryset by `accepts_operation(DEATH)` (ANIMAL **and** `can_die=True`), active status, and on-hand quantity so ineligible rows are not offered. |
| POST parsing | `OperationDataValidator` — date format, description, category (n/a), `amount_paid` (n/a, forced 0) |
| List entry | Death operations appear as history rows with a detail link. **Intended:** there is **no create entry in the operations-list "New Operation" dropdown** — creation is entered only from the stock detail page's per-ANIMAL "Record Death" button (`stock_detail.html` → `death_create_view`). |
| Detail | `operation_detail_view` — shows the operation total + auto movement lines + reversal action; no payment/settlement sections and no transaction list (Death creates no transactions) |
| Reverse | `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source=project · VC2 dest=system · VC3 source active · VC4 dest active · VC5 amount>0 · VC6 officer staff · VC7 officer active · VC10 die-able ANIMAL (`can_die`) · VC11 product linked · VC12 product status ACTIVE (not SOLD/DEAD/CONSUMED/REMOVED) · VC18 ownership · VC19 availability ≤ on-hand · VC20 unit multiple

**create — effects:** SC1 no transactions · SC2 no settlement machinery · SC3 auto outbound lines · SC4 status DEAD · SC5 inventory value ▼ once · SC6 no period assigned · SC7 fund balance unchanged

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no explicit txs · VR4 reversal dependency guard · VR5 no adjustments (n/a) · VR6 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 identity copied · SR4 no counter-txs · SR5 auto lines reversed · SR6 ledger negated · SR7 status restored to ACTIVE · SR8 differential invariant

**immutability:** IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method (plain name) | Branch(es) |
|------|--------------------------|------------|
| Config flags | `DeathCreateTest.test_has_category_config_is_false`, `test_can_pay_config_is_false`, `test_is_one_shot_operation_config_is_false`, `test_is_partially_payable_config_is_false` | flags |
| No transactions | `DeathCreateTest.test_save_creates_no_transactions`, `test_no_period_and_no_settlement_machinery` | SC1, SC2 |
| Auto outbound lines | `DeathCreateInventoryTest.test_create_auto_creates_outbound_movement_line`, `test_create_movement_line_uses_selected_product`, `test_create_multiple_items_each_get_a_movement_line` | SC3 |
| Status DEAD | `DeathCreateInventoryTest.test_create_marks_product_dead`; `DeathReversalTest.test_death_moves_product_to_dead_status` | SC4 |
| Inventory value drops once | `DeathCreateInventoryTest.test_create_drops_inventory_value_once`, `test_create_drops_movement_state_to_zero` | SC5 |
| No period assigned | `DeathCreateTest.test_no_period_and_no_settlement_machinery` | SC6 |
| Fund balance unchanged | `DeathCreateInventoryTest.test_create_does_not_drain_fund_balance`, `test_create_leaves_payables_receivables_unchanged` | SC7 |
| Source validation | `DeathCreateTest.test_source_must_be_a_project_entity`, `test_source_world_entity_raises_validation_error`, `test_source_system_entity_raises_validation_error`, `test_source_must_be_active` | VC1, VC3 |
| Destination validation | `DeathCreateTest.test_destination_must_be_system_entity`, `test_destination_person_entity_raises_validation_error` | VC2 |
| Amount | `DeathCreateTest.test_amount_zero_raises_validation_error`, `test_amount_negative_raises_validation_error` | VC5 |
| Officer | `DeathCreateTest.test_officer_must_be_a_staff_user`, `test_officer_must_be_active` | VC6, VC7 |
| `can_die` gating | `DeathCreateInventoryTest.test_non_animal_template_rejected_for_death` (death flow); shared `AcceptsOperationGatingTest.test_death_gated_by_can_die` (template) | VC10 |
| Product status eligible (ACTIVE) | shared `test_product` (`test_validate_active_raises_for_sold_product`, `test_validate_active_raises_for_dead_product`, `test_validate_active_raises_for_removed_product`) | VC12 |
| Reverse happy path | `DeathReversalTest.test_reverse_creates_reversal_record`, `test_reverse_marks_original_as_reversed` | SR1, SR2 |
| No counter-txs | `DeathReversalTest.test_reverse_creates_no_transactions` | SR4 |
| Auto lines reversed | `DeathReversalTest.test_reverse_reverses_auto_movement_lines` | SR5 |
| Ledger negation | `DeathReversalTest.test_reverse_negates_ledger_entries`, `test_reverse_movement_ledger_negation_exact_set` | SR6 |
| Status restored ACTIVE | `DeathReversalTest.test_reversed_product_returns_to_active_status` | SR7 |
| Reverse constraints | `DeathReversalTest.test_cannot_reverse_already_reversed_operation`, `test_cannot_reverse_a_reversal` | VR1, VR2 |
| Reversal dependency guard | defensive — shared guard pinned via SALE/CONSUMPTION partial-outbound tests (see §5.2.1 VR4) | VR4 |
| Differential invariant | `DeathReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR8 |
| View — create + reverse reason | `DeathCreateViewTest.test_get_death_create_renders_death_form`, `test_post_death_create_creates_death_with_movement`; `DeathReverseViewTest.test_reverse_view_rejects_missing_reason`, `test_reverse_view_with_reason_reverses_and_flows_reason` | §8, VR6 |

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
| `move items` (auto) | Project | — | — | — | ▼ dead qty × carried cost (`Product.unit_price`) | auto outbound `InventoryMovementLine`; no Transaction |
| `reverse` | Project | — | — | — | restored (net qty/value back to pre-death baseline) | auto movement reversal lines; no counter-Transaction |

`create` runs the auto movement in the same atomic save; the rows are split to pin the stock effect separately.
