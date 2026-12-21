# Sale — Operation Contract

**Epic:** 11.2 — Payable Operations
**Type:** Multi-stage — non-one-shot, partially payable, invoice-based (receivable + inventory)
**Actions:** `create`, `pay` (collection), `move items`, `adjust items`, `adjust`, `write off (bad debt)`, `reverse`
**Contract status:** v2 (widened) — all branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Sale** operation.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> See [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md) for the shared structure and
> [`op_1_cash_injection.md`](op_1_cash_injection.md) for a fully worked example.

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.SALE` (`"SALE"`) | |
| Proxy class | `SaleOperation` | |
| URL slug | `"sale"` | |
| Label | `"Sale Issuance"` | |
| Theme | n/a — not defined on proxy (defaults) | |
| Source role | `post` (a Client entity, selected) | |
| Destination role | `url` (a Project entity) | |
| Registered in | `PROXY_MAP` | |

**Configuration flags**:

| Flag | Value | Meaning |
|------|-------|---------|
| `_issuance_transaction_type` | `SALE_ISSUANCE` | receivable tx created on save (non-cash) |
| `_payment_transaction_type` | `SALE_COLLECTION` | cash tx created per collection |
| `_is_one_shot_operation` | `False` | no payment fires at create; standalone collection action |
| `can_pay` | `True` | `process_payment()` is active |
| `is_partially_payable` | `True` | collections can be any fraction of the amount |
| `max_payment_transaction_count` | `-1` | unlimited partial collections |
| `check_balance_on_payment` | `True` | each collection is balance-checked against the client fund as of its payment date (internal clients) |
| `has_category` | `False` | no financial category |
| `has_repayment` | `False` | no repayment action |
| `has_invoice` | `True` | invoice items + inventory movements |
| `is_adjustable` / `is_items_adjustable` | `True` / `True` | amount + invoice-item adjustments allowed |
| Bad-debt write-off | `SaleWrittenOffMixin` | the collectible remainder = effective − collected − written off; see [`settlement.md`](../features/settlement.md) |

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy class + type-specific config + `clean_source`/`clean_destination` + `create_from_session` | |
| Proxy registry / URL→class resolution | |
| Shared `Operation` engine (`clean`, `save`, `reverse`, `process_payment`, period assignment, reversable tx types) | |
| Operation type enum | |

### 2.2 Core engine (mixins / base)

| Concern | Implementing code |
|---------|-------------------|
| Immutability of `source`/`destination`/`amount`/`period` | `ImmutableMixin` + `_immutable_fields` |
| Amount must be > 0 | `AmountCleanMixin` |
| Officer must be staff + active | `OfficerMixin` |
| Source fund exists + active | `SourceFundMixin` |
| Target fund exists + active | `TargetFundMixin` |
| Issuance tx creation on save (skipped for reversals) | `LinkedIssuanceTransactionMixin` |
| Collection / settlement (`amount_settled`, `remaining`, `is_fully_settled`, balance check, over-collection guard) | `LinkedPaymentTransactionMixin` |
| Repayment | n/a — `has_repayment=False` |
| Reversal mechanics (clone, `reversal_of`, implicit tx reversal, guards) | `ReversableModel` + `Operation.reverse()` |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| `Transaction` model + `create()` (entity-type + operation-type guards) + `reverse()` | |
| `SALE_ISSUANCE` (client → project, non-cash receivable) | |
| `SALE_COLLECTION` (client → project, affects balance) | |
| `SALE_ADJUSTMENT_INCREASE` (client → project, non-cash) | |
| `SALE_ADJUSTMENT_DECREASE` (project → client, non-cash) | |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Balance derivation | `Entity.balance_at` |
| Payables / receivables derivation (issuance + adjustment types) | `payables_at` / `receivables_at` |
| Balance check for internal payer funds (external clients exempt) | `Entity.can_pay` |
| Open period auto-creation | `Entity.save()` |

### 2.5 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Sale wizard (create flow — steps 1–3, session-only) | `sale_wizard_view` |
| Invoice / product selection / item add-edit-delete / submit | `sale_invoice_view`, `sale_select_product_view`, `sale_add_item_view`, `sale_delete_item_view`, `sale_submit_view` |
| Factory: full create pipeline (items + movements + optional collection) | `create_from_session` |
| Generic create view redirects SALE to the wizard | `OperationCreateView` |
| POST parsing/validation | `OperationDataValidator` |
| Reverse view | `operation_reverse_view` |
| Record collection view (standalone) | `record_transaction_payment` |
| Adjust view (amount) / adjust items view | `record_accounting_adjustment` / `record_item_adjustment` |
| Move items (detail-page / inventory shortcut) | `create_inventory_movement` |
| Detail view | `operation_detail_view` |
| URLs (wizard, invoice, item, collection, adjust, detail, reverse) | |
| Templates | |

### 2.6 Tests

| Concern | Test file |
|---------|-----------|
| Create branches | |
| Collection branches | |
| Collection balance guard (internal vs external client) | |
| Reversal branches | |
| Wizard / movement / internal-client branches | |
| Movement branches | |
| Adjustment / adjust-items branches | |
| Coverage manifest (executable branch registry) | |

---

## 3. Money flow & entities

- **Source (payer):** a **Client** entity (`source.is_client=True`). It must be an **active client stakeholder** of the destination project (`Stakeholder(parent=project, target=client, role=CLIENT, active=True)`). Its fund is the payer fund; `check_balance_on_payment=True` means an **internal** client's fund must have enough balance at each collection (external clients are exempt — VC6 §7).
- **Destination (receiver):** a **Project** entity (`destination.is_project=True`). Its fund is the target fund.
- **Transaction flow:**

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `SALE_ISSUANCE` | `client.fund → project.fund` | none (issuance, non-cash receivable) |
| 2 | `SALE_COLLECTION` (0..n) | `client.fund → project.fund` | ▼ client fund, ▲ project fund by collection amount |
| 3 | `SALE_ADJUSTMENT_INCREASE` | `client.fund → project.fund` | none (non-cash; raises client payable) |
| 4 | `SALE_ADJUSTMENT_DECREASE` | `project.fund → client.fund` | none (non-cash; lowers client payable) |

- **Payment source fund:** `self.source` (client)
- **Payment target fund:** `self.destination` (project)
- **Effect split:** the issuance tx records the receivable once (project receivables ↑, client payables ↑); fund balances move **only** on collection.

---

## 4. Settlement model

Derived from `LinkedPaymentTransactionMixin` using `SALE_COLLECTION` transactions only. Because the operation is adjustable, `total_settlable_amount = effective_amount` (amount ± active adjustments).

| Property | After create | After partial collection | After full collection | After reverse |
|----------|--------------|--------------------------|-----------------------|---------------|
| `amount_settled` | `0.00` | `Σ collections` | `== effective_amount` | `0.00` |
| `total_settlable_amount` (`effective_amount`) | `== amount` | unchanged | unchanged | unchanged |
| `amount_remaining_to_settle` | `== amount` | `amount − Σ collections` | `0.00` | `== amount` |
| `is_fully_settled` | `False` | `False` | `True` | `False` |

Collections are **multi-stage**: the sale is created as a pure receivable; the client then pays the project in one or more installments up to the (adjusted) total.

> **After-reverse column:** reversal is blocked while any collection exists (VR3), so the "After reverse" values equal the after-create state — reversal itself clears no settlement (the collections were already absent).

---

## 5. Actions

### 5.1 `create`

Entry points: model `SaleOperation.save()` (tests) or the wizard → `SaleOperation.create_from_session()` (view). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx only — not one-shot).

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source is Client | `source.is_client` | `ValidationError` | `"Sale source must be a Client entity."` | `clean_source` | `SaleCreateTest.test_source_must_be_a_client_entity` · `test_source_project_entity_raises_validation_error` |
| VC2 | Source is an active client stakeholder of the destination project | active `Stakeholder(parent=destination, target=source, role=CLIENT)` | `ValidationError` | `"Sale source must be an active client of the destination project."` | `clean_source` | `SaleCreateTest.test_destination_must_be_active_stakeholder_project` · `test_destination_with_inactive_stakeholder_raises_validation_error` |
| VC3 | Destination is Project | `destination.is_project` | `ValidationError` | `"Sale destination must be a Project entity."` | `clean_destination` | `SaleCreateTest.test_destination_must_be_a_project_entity` |
| VC4 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `SaleCreateTest.test_source_must_be_active` |
| VC5 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | `SaleCreateTest.test_source_fund_must_be_active` |
| VC6 | Destination entity active | `destination.active` | `ValidationError` | same as VC4 | `Operation.clean()` | merged with VC2 (inactive stakeholder) |
| VC7 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | merged with VC6 |
| VC8 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `SaleCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| VC9 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `SaleCreateTest.test_officer_user_must_be_staff` |
| VC10 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `SaleCreateTest.test_officer_must_be_active` |
| VC11 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC13 | Balance exempt @ create (issuance unguarded) | not one-shot; issuance is non-cash | never fails | — | `_is_one_shot_operation=False` | structural (see `test_project_fund_balance_unchanged_after_save`) |
| VC14 | Tx entity-type contract | `source.is_client` and `target.is_project` | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by VC1/VC2/VC3 |
| VC15 | Tx operation-type allowed | document is `SALE` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by VC1/VC2/VC3 |
| VC16 | Source ≠ target | client ≠ project | always true | `"Source and target funds must be different."` | `Transaction.clean()` | structural (client ≠ project) |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | Issuance tx created | exactly 1 × `SALE_ISSUANCE`, amount `== op.amount`, `client → project` | `LinkedIssuanceTransactionMixin.save()` | `SaleCreateTest.test_save_creates_exactly_one_issuance_transaction` |
| SC2 | No collection tx on save | not one-shot → `LinkedPaymentTransactionMixin.save()` is a no-op | `LinkedPaymentTransactionMixin.save()` | `SaleCreateTest.test_no_collection_transaction_created_on_save` |
| SC3 | Issuance direction | `tx.source=client.fund`, `tx.target=project.fund` | | `SaleCreateTest.test_issuance_transaction_direction_is_client_to_project` |
| SC4 | Issuance amount matches | `tx.amount == op.amount` | transaction creation | `SaleCreateTest.test_issuance_transaction_amount_matches_operation` |
| SC5 | Issuance is non-cash | project fund balance unchanged after save | `Entity.balance_at` | `SaleCreateTest.test_project_fund_balance_unchanged_after_save` |
| SC6 | Client fund unchanged | `SALE_ISSUANCE` does not move client balance | `Entity.balance_at` | `SaleCreateTest.test_client_fund_balance_unchanged_after_save` |
| SC7 | Remaining equals full amount | `amount_remaining_to_settle == amount` | `LinkedPaymentTransactionMixin` | `SaleCreateTest.test_amount_remaining_to_settle_equals_full_amount_after_creation` |
| SC8 | Not fully settled | `is_fully_settled is False` | `LinkedPaymentTransactionMixin` | `SaleCreateTest.test_is_not_fully_settled_after_creation` |
| SC9 | Project receivables ▲ | `project.receivables == amount` | `receivables_at` | `SaleCreateTest.test_create_project_receivables_increase` |
| SC10 | Client payables ▲ | `client.payables == amount` | `payables_at` | `SaleCreateTest.test_create_client_payables_increase` |
| SC11 | Project payables unchanged | `project.payables == 0` | `payables_at` | `SaleCreateTest.test_create_project_payables_unchanged` |
| SC12 | Client receivables unchanged | `client.receivables == 0` | `receivables_at` | `SaleCreateTest.test_create_client_receivables_unchanged` |
| SC13 | Product linked; `SOLD` status is **movement-driven** | the issuance only records the receivable + invoice-item linkage — it does **not** mark the product. The product is marked `SOLD` by the `SALE_MOVEMENT` line at movement time (`net presence ≤ 0` with a terminal outbound SALE movement → `SOLD`); a partial dispatch keeps `ACTIVE`. (No-movement fallback: a registered-but-unmoved product linked to a non-reversed SALE item reports `SOLD` via linked-operation status only.) | `Product.status` via `create_from_session` | `SaleReversalProductStatusRestorationTest.test_sale_links_product_as_sold` · `SaleCreateFromSessionStockTest.test_sale_full_disposal_leaves_zero` |
| SC14 | Internal client receives an ACTIVE clone | when `client.is_internal`, the buyer gets a clone (ACTIVE) + inbound receipt movement; seller's copy keeps remaining presence | `create_from_session` | `SaleCreateFromSessionStockTest.test_internal_client_receives_active_product` · `test_internal_client_receipt_movement_can_be_reversed` |
| SC15 | External client gets no buyer copy | no new product row for an external buyer | `create_from_session` | `SaleCreateFromSessionStockTest.test_external_client_gets_no_buyer_copy` |

### 5.2 `reverse`

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `SaleReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `SaleReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No non-reversed collection tx | no `SALE_COLLECTION` exists (collections are explicit, not implicit) | `ValidationError` | `"You can't reverse this object as it has non-reversed transactions…"` | `ReversableModel._requires_transaction_reversal` + `Operation._implicit_reversable_transaction_types` | `SaleReversalTest.test_reversal_blocked_when_collection_exists` |
| VR4 | No non-reversed movement lines | all user-driven movements reversed first | `ValidationError` | `"Reverse all inventory movements first."` | `Operation.reverse()` | covered by inventory suite (`SaleCreateFromSessionStockTest.test_internal_client_receipt_movement_can_be_reversed`) |
| VR4b | Reversal dependency guard | none of the sold products were moved again in a later non-reversed outbound op (SALE/DEATH/CONSUMPTION) | `ValidationError` | `"Cannot reverse this operation: its products were moved again in a later operation."` | `Operation.reverse()` | `SaleCreateFromSessionStockTest.test_reversal_blocked_when_product_moved_again_in_later_sale` — partial sale then full disposal |
| VR5 | No non-reversed adjustments | all adjustments reversed first | `ValidationError` | `"You can't reverse this object as it has non-reversed adjustments…"` | `ReversableModel.reverse()` | covered by adjustment suite (`AdjustmentReversalTest`) |
| VR6 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `SaleReversalTest.test_reverse_creates_reversal_operation` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `SaleReversalTest.test_reverse_marks_original_as_reversed` |
| SR3 | Reversal marked as `is_reversal` | `reversal.reversal_of == original`, not reversed | `ReversableModel` | `SaleReversalTest.test_reversal_is_marked_as_reversal` |
| SR4 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `SaleReversalTest.test_reverse_inherits_amount_source_destination` |
| SR5 | Counter-tx for issuance only | 1 original + 1 counter `SALE_ISSUANCE`; collections block reversal | `Operation._implicit_reversable_transaction_types` | `SaleReversalTest.test_reverse_creates_counter_transaction_for_issuance` |
| SR6 | Counter-tx flips funds | `counter.source == original.target`, `counter.target == original.source` | `Transaction.reverse()` | `SaleReversalTest.test_reverse_counter_transaction_flips_funds` |
| SR7 | Fund balances unchanged | issuance is non-cash; reversal leaves fund balances untouched | `Entity.balance_at` | `SaleReversalTest.test_fund_balances_unchanged_after_reversal` |
| SR8 | Project receivables restored | `project.receivables` back to `0.00` | `receivables_at` | `SaleReversalTest.test_reverse_restores_project_receivables` |
| SR9 | Client payables restored | `client.payables` back to `0.00` | `payables_at` | `SaleReversalTest.test_reverse_restores_client_payables` |
| SR10 | Differential invariant | create + reverse leaves balances, payables, receivables and ledger unchanged | whole engine | `SaleReversalTest.test_create_then_reverse_leaves_world_unchanged` |
| SR11 | Product status restored to ACTIVE | reversing the sale excludes the SOLD link, so the product returns to ACTIVE | `Product.status` | `SaleReversalProductStatusRestorationTest.test_reverse_restores_sold_product_to_active` |
| SR12 | Reversal op owns no txs | `reversal.get_all_transactions().count() == 0` (save skips tx creation for reversals) | `LinkedIssuanceTransactionMixin.save()` | implied by reversal tests |

### 5.3 `pay` (collection)

Standalone action — from the wizard (step 3, optional initial payment), later from the sale detail page, or via `record_transaction_payment`. Model entry points: `create_payment_transaction()` / `process_payment()`.

#### 5.3.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VP1 | Balance enforced per collection (internal client) | `payment_source_fund.can_pay(amount, as_of=payment_date)` | `ValidationError` | `"Insufficient funds: fund balance … as of …"` | `create_payment_transaction` | `SaleBalanceGuardTest.test_collection_blocked_when_internal_client_fund_has_insufficient_balance` · `test_collection_succeeds_when_amount_within_client_fund_balance` |
| VP1b | External client exempt from balance check | `client.is_internal` is False | no check | — (collection proceeds; balance may go negative) | `Entity.can_pay` virtual exemption | `SaleBalanceGuardTest.test_collection_allowed_when_external_client_fund_has_insufficient_balance` |
| VP2 | Amount > 0 | `amount > 0` | `ValidationError` | `"The amount should be more than 0"` | `validate_settlement_amount` | `SaleCollectionTest.test_zero_collection_raises_validation_error` · `test_negative_collection_raises_validation_error` |
| VP3 | Amount ≤ remaining (over-collection guard) | `amount <= amount_remaining_to_settle` | `ValidationError` | `"The paid amount … exceeds the remaining …"` | `validate_settlement_amount` | `SaleCollectionTest.test_collection_exceeding_operation_amount_raises_validation_error` · `test_partial_collection_then_over_collection_raises_validation_error` |
| VP4 | Negative blocked | `amount > 0` | `ValidationError` | same as VP2 | `validate_settlement_amount` | `SaleCollectionTest.test_negative_collection_raises_validation_error` |
| VP5 | Partial allowed — multiple collections | `max_payment_transaction_count == -1` | — | — | `LinkedPaymentTransactionMixin` | `SaleCollectionTest.test_multiple_partial_collections_are_allowed` |
| VP6 | Collection date writable for both funds | `date` on/after both funds' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `create_payment_transaction` + `Transaction.clean` | `DownstreamEntryDateGuardTest.test_payment_rejected_in_locked_zone` |

#### 5.3.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SP1 | Collection tx created | 1 × `SALE_COLLECTION`, `client.fund → project.fund` | `create_payment_transaction` | `SaleCollectionTest.test_collection_creates_sale_collection_transaction` |
| SP2 | Remaining decreases | `amount_remaining_to_settle` ↓ by collection | `LinkedPaymentTransactionMixin` | `SaleCollectionTest.test_amount_remaining_to_settle_decreases_after_collection` |
| SP3 | Settled accumulates | `amount_settled = Σ collections` | `LinkedPaymentTransactionMixin` | `SaleCollectionTest.test_multiple_collections_accumulate_correctly` |
| SP4 | Full collection → fully settled | `is_fully_settled`, remaining `0.00` | `LinkedPaymentTransactionMixin` | `SaleCollectionTest.test_full_collection_marks_operation_as_fully_settled` |
| SP5 | Client fund ▼ | `client.balance` decreases by collection (cash) | `Entity.balance_at` | `SaleCollectionTest.test_client_fund_decreases_by_collection_amount` |
| SP6 | Project fund ▲ | `project.balance` increases by collection | `Entity.balance_at` | `SaleCollectionTest.test_project_fund_increases_by_collection_amount` |
| SP7 | Tx count after partial collection | 1 issuance + 1 collection = 2 | — | `SaleCollectionTest.test_total_transactions_after_partial_collection_is_two` |

### 5.4 `move items`

Dispatching sold goods out of the selling project — from the wizard (invoice step), later from the sale detail page, or via `create_inventory_movement`. The wizard path uses `create_from_session`.

#### 5.4.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VM1 | Operation not reversed; movements enabled | `can_create_movement=True`; no active reversal | `ValidationError` | — | `Operation.reverse()` + stock layer | covered by inventory suite (`SaleReversalTest.test_reversal_blocked_when_collection_exists` guard family) |
| VM2 | Qty ≤ item remaining qty | `qty ≤ adjusted_quantity − moved` (item-adjustment effective quantity) | `ValidationError` | `"Total moved quantity … would exceed the invoice item quantity."` | `InventoryMovementLine._validate_over_delivery` / `build_movement_json` / `pending_items` | `InventoryMovementCreationTest.test_quantity_exceeds_invoice_item` · `SaleQuantityAdjustmentInventoryTest.test_sale_increase_allows_extra_dispatch` |
| VM3 | Product allowed + officer valid | product active/obligated; officer staff + active | `ValidationError` | — | `InventoryMovementLine.save()` | `InventoryMovementCreationTest.test_non_staff_cannot_create_movement` |
| VM4 | Inventory ownership | moved product must belong to the selling project | `ValidationError` | `"Selected product not found or does not belong to this project."` | `create_from_session` | `SaleCreateFromSessionStockTest.test_sale_rejects_product_not_owned_by_project` · `InventoryMovementCreationTest.test_sale_movement_rejects_product_owned_by_another_entity` · `test_sale_movement_rejects_product_without_owner` · `test_sale_movement_accepts_product_owned_by_selling_project` |
| VM5 | Availability | for a physically-present (received) product, qty must not exceed on-hand | `ValidationError` | `"Insufficient stock: … only %(avail)s available …"` | `movement_state` via `create_from_session` | `InventoryMovementCreationTest.test_sale_movement_rejects_qty_beyond_on_hand` · `SaleCreateFromSessionStockTest.test_sale_over_sell_rejected_atomically` |
| VM6 | Unit consistency | qty must be a positive multiple of `product_template.minimum_quantity` | `ValidationError` | — | `InventoryMovementLine.clean` | `InventoryMovementCreationTest.test_invoice_item_rejects_quantity_not_multiple_of_minimum` · `test_movement_rejects_quantity_not_multiple_of_minimum` |
| VM7 | Operation/inventory type match | movement op type matches the view's op type | `ValidationError` | — | `create_inventory_movement` | `InventoryMovementCreationTest.test_sale_movement_rejects_operation_mismatch` |

#### 5.4.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SM1 | `SALE_MOVEMENT` ledger entry | outbound movement against the seller's **existing** product; no new product minted | `create_from_session` | `SaleCreateFromSessionStockTest.test_sale_affects_existing_product_no_mint` |
| SM2 | Product status SOLD; remaining ↓ | full disposal leaves `movement_state == 0`, status `SOLD` | `Product.status` | `SaleCreateFromSessionStockTest.test_sale_full_disposal_leaves_zero` · `SaleReversalProductStatusRestorationTest.test_sale_links_product_as_sold` |
| SM3 | Partial sale keeps ACTIVE | partial dispatch leaves remaining presence; status stays `ACTIVE` | `Product.status` | `SaleCreateFromSessionStockTest.test_sale_individual_animal_affected` (partial disposition keeps ACTIVE) |
| SM4 | INDIVIDUAL product sale | an individual (tagged) animal is moved qty 1, status `SOLD` | `create_from_session` | `SaleCreateFromSessionStockTest.test_sale_individual_animal_affected` |
| SM5 | Internal client receives buyer copy | inbound receipt movement for the client-owned clone (direction-aware) | `create_from_session` | `SaleCreateFromSessionStockTest.test_internal_client_receives_active_product` · `test_internal_client_receipt_movement_can_be_reversed` · `StockDetailViewTest.test_internal_client_receipt_appears_in_buyer_stock` |
| SM6 | Movements reversible | reversing a movement (incl. the buyer's receipt) negates the ledger row | `InventoryMovementLine` reversal | `SaleCreateFromSessionStockTest.test_internal_client_receipt_movement_can_be_reversed` · `MovementActionViewsTest.test_reverse_movement_line_success` |

### 5.5 `adjust items`

Invoice-item correction (qty / unit price) via `record_item_adjustment`. This is the sanctioned way to change the sale issuance amount. The view feeds the uniform `apply_line_changes` service; each changed item creates **one** `InvoiceItemAdjustment` row linked 1:1 to an accounting `Adjustment`; a submit changing several items creates one row/Adjustment/transaction per item, shares one `batch_number`, and is atomic (any invalid item rolls the whole submit back). Only existing invoice items can be adjusted (or new ones added via the Adjust Items screen). `InvoiceItemAdjustment` shares `LineAdjustmentMixin` with the expense line-adjustment document (batch allocation, `finalize()`, latest-active reversal guard and atomic reversal).

**Add / edit / zero in one view.** The Adjust Items screen can also add one or more new sale items (`kind=ADDED`) in the same submit as edits/zeros: the app creates each `InvoiceItem` (`origin=MANUAL`) plus an `InvoiceItemAdjustment` (`value_delta = qty × price`) and linked `Adjustment` (`*_ITEM_CORRECTION_INCREASE`). No movement lines are created here — added items and quantity increases are dispatched manually later through the sale movement screen, which lets the officer select active product(s) from the selling project matching the item template (INDIVIDUAL: qty-1 lines per tagged product; COMMODITY: qty ≤ on-hand), links them to the item, and creates the internal-client buyer receipt when applicable. Reversing an `ADDED` row with no movements restores effective 0 and marks the item VOID; reversing with movements is blocked until movements are reversed.

**SALE INDIVIDUAL max quantity 1.** Enforced in `SaleItemForm`, `InvoiceItem.clean` (SALE only), `InvoiceItemAdjustment.clean` (quantity changes/adds must be 1) and sale `InventoryMovementLine` (individual product movements qty 1). Extra animals are sold by adding new sale items, not by increasing an individual line's quantity. Sale price adjustments change revenue only; product cost (`Product.unit_price`) is not modified. Quantity edits must be multiples of the template minimum increment and unit prices must be positive.

#### 5.5.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VA1 | Adjustable + not reversed / not a reversal | `is_items_adjustable=True`; no active reversal | `ValidationError` | — | `InvoiceItemAdjustment` | `ValidationTest.test_item_adjustment_requires_purchase_or_sale` · `test_type_must_match_operation` |
| VA2 | ≥ 1 item changed; qty/price parse | at least one delta, valid decimal, each row non-zero and belonging to the operation | `ValidationError` | — | `InvoiceItemAdjustment.clean` / `apply_changes` / `finalize` | `ValidationTest.test_row_requires_at_least_one_change_field` · `test_row_must_belong_to_same_operation` · `test_apply_changes_rejects_empty_and_reversed_operation` · `FinalizationTest.test_apply_changes_rolls_back_all_rows_on_failure` |
| VA3 | New qty ≥ already moved | `new_qty ≥ moved_qty` | `ValidationError` | `"New quantity (%(new)s) cannot be less than the already-moved quantity (%(moved)s) for '%(item)s'…"` | `InvoiceItemAdjustment.clean` | `DecreaseWithMovementsTest.test_decrease_below_moved_quantity_raises` · `test_decrease_to_moved_quantity_succeeds` · `test_sale_decrease_below_moved_quantity_raises` · `test_decrease_quantity_with_moved_products_succeeds` |
| VA8 | Only the latest active row for the item may be reversed | no later active (`pk > self.pk`, non-reversed, non-mirror) row on the same `invoice_item` | `ValidationError` | `"This is not the latest adjustment for this item. Reverse the later adjustments for this item first."` | `InvoiceItemAdjustment` (`LineAdjustmentMixin._validate_no_later_active_for_line` / `reverse`) | `ReversalTest.test_reversing_earlier_adjustment_blocked_until_later_reversed` · `test_later_active_adjustment_on_other_item_does_not_block` |
| VA9 | Reversal effective qty ≥ already moved | quantity after reversal (latest prior active row, else original) ≥ active moved quantity | `ValidationError` | `"Cannot reverse this item adjustment: the resulting quantity … Reverse the movements first, then reverse the adjustment."` | `InvoiceItemAdjustment._validate_reversal_quantity_guard` / `reverse` | `ReversalTest.test_reversing_quantity_increase_blocked_when_extra_movements_received` · `test_sale_quantity_increase_reversal_blocked_after_extra_dispatch` |

> **VA3 — implemented:** the `new_qty ≥ moved_qty` guard is enforced in
> `InvoiceItemAdjustment.clean()`. Item adjustments remain **purely financial** (no
> product/movement re-sync since the "Flatten products / Deferred movement" refactor — see
> `ai-plans/sale-va3-new-qty-moved-guard-plan.md`), but the contract may no longer be shrunk
> below what has already been moved (delivered for SALE, received for PURCHASE). `moved_qty`
> is read from the same `active_lines_for_item()` helper used by `Operation.get_items_data`,
> so the guard matches the detail page's "moved" figure. To lower the quantity below moved,
> reverse the movements first, then adjust. Applies to PURCHASE and SALE alike.
>
> **Inventory follows `adjusted_quantity`:** movement caps and pending obligations
> (`InventoryMovementLine._validate_over_delivery`, `InvoiceItem.build_movement_json`,
> deferred-movement remaining quantity, `stock.pending_items`) all read the effective
> quantity. Increasing the quantity creates an additional receivable/dispatch obligation
> that is satisfied by later movement lines; decreasing caps movement at the new quantity.

#### 5.5.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SA1 | One row per changed item | each changed item gets its own `InvoiceItemAdjustment` row / qty-price change; multi-item submit shares `batch_number` and rolls back together | `record_item_adjustment` / `apply_changes` | shared engine (`FinalizationTest.test_finalize_purchase_decrease_creates_correct_adjustment` · `test_apply_changes_multiple_items_creates_one_row_and_adjustment_each`) |
| SA2 | Accounting `Adjustment` + tx | one `*_ADJUSTMENT` transaction per changed item (non-cash) | `InvoiceItemAdjustment.finalize()` (`LineAdjustmentMixin`) | `FinalizationTest.test_finalize_creates_issuance_transaction` · `test_finalize_reflects_in_effective_amount` |
| SA3 | Inventory ledger entries | each row's effective qty/value deltas (`quantity_delta` / `value_delta`) | `InvoiceItemAdjustment` | `LedgerEntryTest.test_sale_price_decrease_ledger_entry` · `test_sale_item_removal_ledger_entry` |

### 5.6 `adjust`

Accounting adjustment on the operation amount via `record_accounting_adjustment`. Adjusting changes `effective_amount` → the total sale amount, project receivables and client payables all change accordingly.

#### 5.6.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VA4 | Adjustable + not reversed / not a reversal | `is_adjustable=True`; no active reversal | `ValidationError` | — | `Adjustment` | `AdjustmentValidationTest.test_sale_operation_is_adjustable` · `AdjustmentReversalTest.test_cannot_reverse_already_reversed_adjustment` · `test_cannot_reverse_a_reversal` |
| VA5 | Adjustment type allowed for SALE | type maps to `SALE_ADJUSTMENT_INCREASE` / `SALE_ADJUSTMENT_DECREASE` | `ValidationError` | — | adjustment type map | `AdjustmentDirectionTest` (sale direction matrix) |
| VA6 | Amount > 0; officer staff + active | valid amount + officer | `ValidationError` | — | `Adjustment` | `AdjustmentValidationTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` · `test_officer_user_must_be_staff` · `test_officer_must_be_active` |
| VA7 | Reduction can't drive below zero | `effective_amount ≥ 0` after reduction | `ValidationError` | — | `Adjustment` | `AdjustmentEffectiveAmountTest.test_single_decrease_reduces_effective_amount` (floor enforced by engine) |

#### 5.6.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SA4 | Adjustment tx (non-cash) + `effective_amount` delta | `SALE_ADJUSTMENT_INCREASE` (`client → project`) / `SALE_ADJUSTMENT_DECREASE` (`project → client`); receivables/payables reflect delta | `record_accounting_adjustment` + `AdjustableMixin.effective_amount` | `AdjustmentTransactionTest.test_sale_adjustment_creates_sale_adjustment_transaction` · `AdjustmentEffectiveAmountTest.test_single_decrease_reduces_effective_amount` · `test_single_increase_raises_effective_amount` |

### 5.7 Immutability

`source`, `destination`, `amount` (and `period`) **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`.

| Branch | Enforced by | Pinned by test |
|--------|-------------|----------------|
| `source` changed after save | `ImmutableMixin.save()` | `SaleCreateTest.test_source_is_immutable_after_save` |
| `destination` changed after save | `ImmutableMixin.save()` | `SaleCreateTest.test_destination_is_immutable_after_save` |
| `amount` changed after save | `ImmutableMixin.save()` | `SaleCreateTest.test_amount_is_immutable_after_save` |

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **destination project** (`_dest_role = "url"`) — `Operation.url_entity`.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- **Collections** dated before a fund's start date or inside its books-lock zone are rejected (VP6) — `create_payment_transaction`.
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- **Source:** must be a **Client** that is an **active client stakeholder** of the destination project — enforced at model (`clean_source`) and transaction layers (VC1/VC2/VC14).
- **Destination:** must be a **Project** — enforced at model (`clean_destination`) and transaction (VC14) layers (VC3).
- `project.receivables` and `client.payables` are derived from **issuance + adjustment** types (non-cash) — `receivables_at` / `payables_at`.
- `project.balance` and `client.balance` are derived exclusively from **payment-type** transactions (`SALE_COLLECTION`) — `balance_at`.
- **Internal vs external client balance guard:** the project fund is a real fund, but the **payer** is the client fund. `check_balance_on_payment=True` guards each collection against the client fund as of the **payment date** — but only **internal** clients are balance-checked (VP1); **external** counterparties are exempt (`can_pay` returns `True` for virtual/external payers, VP1b). Issuance itself is unguarded (VC13).

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | Wizard `GET/POST /<project_pk>/sale/wizard/` (+ `/…/<step>/`, `/cancel/`) → `sale_wizard_view`; the generic create view redirects SALE to the wizard |
| Source selection | active **client stakeholders** of the project (`get_related_entities`); picker on step 1 |
| Destination selection | locked to the **Project** from the URL (`_dest_role="url"`); no picker |
| Category | hidden (no category) |
| Amount | derived from invoice-item totals — each line amount (`quantity × unit_price`) is rounded half-up to the money quantum (`0.0001`, four decimals), summed, and validated by `_validate_item_totals` (`INVOICE_ROUNDING_TOLERANCE`, default 5 sub-units); user cannot manually diverge from item totals |
| POST parsing | `OperationDataValidator` |
| Invoice / items | `sale_invoice_view` (invoice page), `sale_select_product_view` (existing stock products), `sale_add_item_view` (add/edit), `sale_delete_item_view` (delete) |
| Initial collection | wizard step 3 — `amount_paid` (0 allowed); goes through `process_payment` |
| Record collection (later) | detail-page "Record Collection" → `record_transaction_payment` (URL `payment/<pk>/create`); template |
| Move items | wizard invoice step or detail-page shortcut → `create_inventory_movement` |
| Adjust / adjust items | `record_accounting_adjustment` / `record_item_adjustment` |
| Submit | `sale_submit_view` → `SaleOperation.create_from_session()` (atomic) → redirects to operation detail |
| Detail | `operation_detail_view` — total amount, collected so far, remaining; movement status; "Record Collection", adjust, and reversal actions |
| Reverse | `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source=client · VC2 source active client stakeholder of dest · VC3 dest=project · VC4 source active · VC5 source fund active · VC6 dest active · VC7 target fund active · VC8 amount>0 · VC9 officer staff · VC10 officer active · VC13 issuance balance exempt · VC14 tx entity-type · VC15 tx op-type · VC16 source≠target

**create — effects:** SC1 issuance tx only · SC2 no collection tx · SC3 direction client→project · SC4 amount matches · SC5 non-cash (project unchanged) · SC6 client fund unchanged · SC7 remaining == amount · SC8 not fully settled · SC9 project receivables ▲ · SC10 client payables ▲ · SC11 project payables unchanged · SC12 client receivables unchanged · SC13 product linked; SOLD via SALE_MOVEMENT (not issuance) · SC14 internal client clone (ACTIVE) · SC15 external client no copy

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no collections · VR4 no movements · VR5 no adjustments · VR6 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 is_reversal · SR4 identity copied · SR5 counter-tx for issuance only · SR6 counter flips funds · SR7 fund balances unchanged · SR8 project receivables restored · SR9 client payables restored · SR10 differential invariant · SR11 product status restored to ACTIVE · SR12 reversal owns no txs

**pay (collection) — validation:** VP1 balance per collection (internal) · VP1b external client exempt · VP2 amount>0 · VP3 over-collection guard · VP4 negative blocked · VP5 partial/multiple allowed · VP6 writable entry date

**pay (collection) — effects:** SP1 collection tx client→project · SP2 remaining ↓ · SP3 settled accumulates · SP4 full → fully settled · SP5 client fund ▼ · SP6 project fund ▲ · SP7 tx count

**move items — validation:** VM1 not reversed · VM2 qty ≤ remaining · VM3 product/officer valid · VM4 ownership (selling project) · VM5 availability (≤ on-hand) · VM6 unit multiple · VM7 op-type match

**move items — effects:** SM1 SALE_MOVEMENT ledger, no mint · SM2 full disposal → SOLD/0 · SM3 partial → ACTIVE · SM4 individual animal moved · SM5 internal client buyer copy · SM6 movements reversible

**adjust items — validation:** VA1 adjustable + not reversed · VA2 ≥1 changed (per-row, atomic, non-zero) · VA3 qty ≥ moved (`InvoiceItemAdjustment.clean`) · **effects:** SA1 one row per changed item · SA2 accounting adj + tx per item · SA3 ledger entries

**adjust — validation:** VA4 adjustable + not reversed · VA5 type allowed · VA6 amount>0/staff · VA7 reduction ≥ 0 · **effects:** SA4 `SALE_ADJUSTMENT_*` (non-cash) + `effective_amount` delta

**immutability:** IM1 source · IM2 destination · IM3 amount (all immutable after save)

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| Issuance tx count | `SaleCreateTest.test_save_creates_exactly_one_issuance_transaction` · `test_no_collection_transaction_created_on_save` | SC1, SC2 |
| Issuance direction + amount | `SaleCreateTest.test_issuance_transaction_direction_is_client_to_project` · `test_issuance_transaction_amount_matches_operation` | SC3, SC4 |
| Issuance non-cash | `SaleCreateTest.test_project_fund_balance_unchanged_after_save` · `test_client_fund_balance_unchanged_after_save` | SC5, SC6, VC13 |
| Settlement after create | `SaleCreateTest.test_amount_remaining_to_settle_equals_full_amount_after_creation` · `test_is_not_fully_settled_after_creation` | SC7, SC8 |
| Payables / receivables | `SaleCreateTest.test_create_project_receivables_increase` · `test_create_client_payables_increase` · `test_create_project_payables_unchanged` · `test_create_client_receivables_unchanged` | SC9–SC12 |
| Source validation | `SaleCreateTest.test_source_must_be_a_client_entity` · `test_source_project_entity_raises_validation_error` · `test_source_must_be_active` · `test_source_fund_must_be_active` | VC1, VC4, VC5 |
| Destination / stakeholder validation | `SaleCreateTest.test_destination_must_be_a_project_entity` · `test_destination_must_be_active_stakeholder_project` · `test_destination_with_inactive_stakeholder_raises_validation_error` | VC3, VC2, VC6 |
| Amount / officer | `SaleCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` · `test_officer_user_must_be_staff` · `test_officer_must_be_active` | VC8–VC10 |
| Immutability | `SaleCreateTest.test_source_is_immutable_after_save` · `test_destination_is_immutable_after_save` · `test_amount_is_immutable_after_save` | IM1–IM3 |
| Collection happy path | `SaleCollectionTest.test_collection_creates_sale_collection_transaction` | SP1 |
| Collection settlement | `SaleCollectionTest.test_amount_remaining_to_settle_decreases_after_collection` · `test_multiple_collections_accumulate_correctly` · `test_full_collection_marks_operation_as_fully_settled` · `test_multiple_partial_collections_are_allowed` | SP2–SP4, VP5 |
| Collection fund movement | `SaleCollectionTest.test_client_fund_decreases_by_collection_amount` · `test_project_fund_increases_by_collection_amount` | SP5, SP6 |
| Over-collection / zero / negative | `SaleCollectionTest.test_collection_exceeding_operation_amount_raises_validation_error` · `test_partial_collection_then_over_collection_raises_validation_error` · `test_zero_collection_raises_validation_error` · `test_negative_collection_raises_validation_error` | VP2, VP3, VP4 |
| Tx count | `SaleCollectionTest.test_total_transactions_after_partial_collection_is_two` | SP7 |
| Balance guard | `SaleBalanceGuardTest.test_collection_blocked_when_internal_client_fund_has_insufficient_balance` · `test_collection_succeeds_when_amount_within_client_fund_balance` · `test_collection_allowed_when_external_client_fund_has_insufficient_balance` · `test_check_balance_on_payment_is_enabled` | VP1, VP1b |
| Reverse happy path | `SaleReversalTest.test_reverse_creates_reversal_operation` · `test_reverse_marks_original_as_reversed` · `test_reversal_is_marked_as_reversal` · `test_reverse_inherits_amount_source_destination` | SR1–SR4 |
| Reverse counter-tx | `SaleReversalTest.test_reverse_creates_counter_transaction_for_issuance` · `test_reverse_counter_transaction_flips_funds` | SR5, SR6 |
| Reverse balances/payables | `SaleReversalTest.test_fund_balances_unchanged_after_reversal` · `test_reverse_restores_project_receivables` · `test_reverse_restores_client_payables` | SR7–SR9 |
| Reverse constraints | `SaleReversalTest.test_reversal_blocked_when_collection_exists` · `test_cannot_reverse_already_reversed_operation` · `test_cannot_reverse_a_reversal` | VR1, VR2, VR3 |
| Differential invariant | `SaleReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR10 |
| Product status (movement-driven) | `SaleCreateFromSessionStockTest.test_sale_full_disposal_leaves_zero` · `test_sale_individual_animal_affected` · `SaleReversalProductStatusRestorationTest.test_sale_links_product_as_sold` | SC13, SM2, SM3, SM4 |
| Product status (reversal restoration) | `SaleReversalProductStatusRestorationTest.test_reverse_restores_sold_product_to_active` | SR11, SC13 (no-movement fallback) |
| Wizard — affects existing product | `SaleCreateFromSessionStockTest.test_sale_affects_existing_product_no_mint` · `test_sale_full_disposal_leaves_zero` · `test_sale_individual_animal_affected` · `test_sale_issuance_transaction_created` | SM1–SM4 |
| Wizard — availability/ownership | `SaleCreateFromSessionStockTest.test_sale_over_sell_rejected_atomically` · `test_sale_rejects_product_not_owned_by_project` | VM5, VM4 |
| Wizard — issuance + internal client | `SaleCreateFromSessionStockTest.test_internal_client_receives_active_product` · `test_external_client_gets_no_buyer_copy` · `test_internal_client_receipt_movement_can_be_reversed` | SC14, SC15, SM5, SM6 |
| Movement (sale) | `InventoryMovementCreationTest.test_sale_operation_movement` · `test_sale_movement_rejects_product_owned_by_another_entity` · `test_sale_movement_rejects_qty_beyond_on_hand` · `test_sale_movement_rejects_operation_mismatch` | SM1, VM4, VM5, VM7 |
| Reversal dependency guard | `SaleCreateFromSessionStockTest.test_reversal_blocked_when_product_moved_again_in_later_sale` | VR4b |
| Adjust — transaction | `AdjustmentTransactionTest.test_sale_adjustment_creates_sale_adjustment_transaction` · `AdjustmentEffectiveAmountTest.test_single_decrease_reduces_effective_amount` · `LedgerEntryTest.test_sale_price_decrease_ledger_entry` | SA4 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline. Wizard `create_from_session` runs `create` + optional `move items` + initial `pay` in one transaction; apply those rows cumulatively.

**Parties:** source **Client** (buyer) and destination **Project** (seller). A client may be internal or external.

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Client (source) | — | ▲ amount | — | — | `SALE_ISSUANCE` (non-cash, client → project) |
| `create` | Project (destination) | — | — | ▲ amount | — | same issuance |
| `pay` (collection) | Client | ▼ collected amount | ▼ collected amount | — | — | `SALE_COLLECTION` (cash, client → project) |
| `pay` (collection) | Project | ▲ collected amount | — | ▼ collected amount | — | same collection |
| `payment-reverse` (individual `SALE_COLLECTION`) | Client | restored | restored | — | — | counter-`SALE_COLLECTION` |
| `payment-reverse` (individual `SALE_COLLECTION`) | Project | restored | — | restored | — | same counter-tx |
| `move items` (dispatch) | Project | — | — | — | ▼ dispatched qty × carried cost (`Product.unit_price`) | outbound `InventoryMovementLine` (SALE_MOVEMENT); no Transaction |
| `move items` (dispatch) | Client | — | — | — | — (external); ▲ received qty × buyer-copy valuation (`InvoiceItem.unit_price`) (internal) | inbound receipt line for the internal-client copy; no Transaction |
| `reverse movement` | Project | — | — | — | restored | reversal of the outbound movement line; no Transaction |
| `reverse movement` | Client | — | — | — | restored (internal receipt reversal); — (external) | reversal of the buyer receipt line (internal) |
| `adjust items` | Project | — | — | ▲/▼ net delta | — | `SALE_ADJUSTMENT_INCREASE` / `DECREASE` via linked `Adjustment`; purely financial, no stock-value change |
| `adjust items` | Client | — | ▲/▼ net delta | — | — | same adjustment tx |
| `adjust-items-reverse` | Project | — | — | restored | — | counter of the linked adjustment tx |
| `adjust-items-reverse` | Client | — | restored | — | — | same counter-tx |
| `adjust` (increase) | Client | — | ▲ adjustment amount | — | — | `SALE_ADJUSTMENT_INCREASE` (non-cash, client → project) |
| `adjust` (increase) | Project | — | — | ▲ adjustment amount | — | same adjustment tx |
| `adjust` (decrease) | Project | — | — | ▼ adjustment amount | — | `SALE_ADJUSTMENT_DECREASE` (non-cash, project → client) |
| `adjust` (decrease) | Client | — | ▼ adjustment amount | — | — | same adjustment tx |
| `adjustment-reverse` | Project | — | — | restored | — | counter of the adjustment tx |
| `adjustment-reverse` | Client | — | restored | — | — | same counter-tx |
| `write-off` (bad debt) | Project | — | — | ▼ write-off amount | — | `SALE_BAD_DEBT_WRITE_OFF` (non-cash, project → client) via `ObligationSettlement` |
| `write-off` (bad debt) | Client | — | ▼ write-off amount | — | — | same write-off tx |
| `write-off-reverse` | Project | — | — | restored | — | counter-`SALE_BAD_DEBT_WRITE_OFF` |
| `write-off-reverse` | Client | — | restored | — | — | same counter-tx |
| `reverse` (operation level) | Project | — | — | restored | — | counter-`SALE_ISSUANCE`; blocked while active collections, movements, adjustments, or write-offs exist |
| `reverse` (operation level) | Client | — | restored | — | — | same issuance counter-tx |

Operation reversal itself does not touch stock: movement lines must already be reversed (stock restored) before reversal is allowed. Item adjustments remain purely financial (no stock-value re-sync).
