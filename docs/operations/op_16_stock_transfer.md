# Stock Transfer — Operation Contract

**Epic:** Inventory / Livestock — Stock event + non-cash issuance
**Type:** Stock event with a non-cash inter-project issuance (no payment)
**Actions:** `create`, `reverse`
**Contract status:** v1 — transfer of existing stock between two projects with
a destination cost/payable and a source income/receivable, **no cash flow**.

> **Primary source of contract.** This document is the authoritative contract for
> the **Stock Transfer** operation. Every clause names its implementing code and
> its pinning test. Where code and spec disagree, the spec states the intended
> behavior — fix the code, not the spec.
> See `_OPERATION_SPEC_TEMPLATE.md` for the shared structure and
> `op_14_consumption.md` for the stock-event pattern.

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.STOCK_TRANSFER` (`"STOCK_TRANSFER"`) | `operation_type.py` |
| Proxy class | `StockTransferOperation` | `op_stock_transfer.py` |
| URL slug | `"stock-transfer"` | proxy |
| Label | `"Stock Transfer"` | proxy |
| Theme | `secondary` / `bi-arrow-left-right` | proxy |
| Source role | `url` (a Project — the giver) | proxy |
| Destination role | `post` (an internal Project — the receiver) | proxy |
| Registered in | `PROXY_MAP` | `proxies/__init__.py` |

**Configuration flags:**

| Flag | Value | Meaning |
|------|-------|---------|
| `_issuance_transaction_type` | `STOCK_TRANSFER_ISSUANCE` | one non-cash issuance on create |
| `_payment_transaction_type` | n/a | no payment/collection |
| `can_pay` | `False` | no payment UI |
| `is_partially_payable` | `False` | no payment action — the transfer itself is complete; the intercompany balance is separate |
| `max_payment_transaction_count` | `0` | no payments |
| `check_balance_on_payment` | `False` | no cash |
| `has_category` | `False` | no financial category |
| `has_repayment` / `is_adjustable` | `False` | not repayable/adjustable |
| `has_invoice` | `True` | one invoice line per transferred stock line |
| `creates_assets` | `False` | the formset selects an existing source product; the destination copy is minted in `save_inventory` |
| `supports_item_adjustments` | `False` | stock events are not item-adjustable |

---

## 2. Registered business logic

### 2.1 Model / transaction layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy config, source/destination validation, destination picker | `StockTransferOperation` in `op_stock_transfer.py` |
| Proxy registry / URL resolution | `PROXY_MAP`, `get_canonical_type` |
| Non-cash issuance destination → source | `TransactionType.STOCK_TRANSFER_ISSUANCE` |
| Issuance creation | `LinkedIssuanceTransactionMixin`, `payment_source_fund` = destination, `payment_target_fund` = source |
| Payable (receiver) / receivable (giver) | `Entity.payables_at` / `Entity.receivables_at` |
| Cost (receiver) / income (giver) | `Entity.profit_loss` type buckets; `app_report.reporting` income/cost buckets |
| Reversal of the issuance | `Operation._reversable_transaction_types` / `_implicit_reversable_transaction_types` |

### 2.2 Inventory layer

| Concern | Implementing code |
|---------|-------------------|
| Owner / receiver mapping | `InventoryOperationMixin.inventory_owner_entity` / `inventory_receiving_entity` |
| Source outbound + destination inbound lines | `InventoryOperationMixin._build_transfer_lines` |
| Destination product copy (commodity / tagged animal) | `InvoiceItem.create_products_for_item` |
| Source tag preservation when free; conflict rejection | `_build_transfer_lines`, `InvoiceItemSelectForm._validate_transfer_line` |
| Direction-aware signed quantity | `stock.movement_delta`, `stock._movement_sign_case` |
| Direction display / history filters | `stock.line_direction`, `stock.history_direction_q` |
| Source status `TRANSFERRED` / destination `ACTIVE` | `Product.status`, `TERMINAL_STATUS_BY_OP`, `_status_from_linked_operations` |
| Reversal of both movement lines | `Operation._reverse_inventory_movements` |
| Downstream-move reversal guard | `Operation._validate_reversal_inventory_guards` |

### 2.3 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create page | generic `OperationCreateView` at `<pk>/stock-transfer/create` |
| Destination picker | `StockTransferOperation.get_related_entities` |
| Product picker / availability / destination tag | `InvoiceItemSelectForm` / `InvoiceItemSelectFormSet` |
| Formset wiring | `OperationCreateView._build_formset`, `Operation._process_creation_invoice` |
| Operation list link | `operation_list.html` “Stock Transfer” |
| Stock card link | `stock_detail.html` “Transfer” |
| Detail page | generic operation detail (invoice items + movement lines) |
| Reverse | generic `operation_reverse_view` |

---

## 3. Money flow & entities

**No cash moves.** The transfer creates one **non-cash** issuance:

```text
STOCK_TRANSFER_ISSUANCE
    source = destination project (receiver / payer)
    target = source project      (giver / payee)
```

| Side | P&L | Balance sheet |
|------|-----|---------------|
| Destination | cost 55k | inventory +55k, payable 55k |
| Source | income/credit 55k | inventory −55k, receivable 55k |

- Fund balances are unchanged (`STOCK_TRANSFER_ISSUANCE` is not a payment type).
- No `ProjectFunding`, no external cash, no balance check.
- The intercompany payable/receivable remains until a later settlement or
  closing elimination (optional `STOCK_TRANSFER_SETTLEMENT` is a follow-up).

---

## 4. Stock flow

| Movement | Product | Quantity | Status effect |
|----------|---------|----------|---------------|
| Source outbound | selected source product | line quantity | `ACTIVE` if quantity remains, `TRANSFERRED` when fully transferred |
| Destination inbound | new destination copy | same quantity (1 per head for INDIVIDUAL) | `ACTIVE` |

- **COMMODITY:** one destination product carrying the full quantity.
- **INDIVIDUAL:** one destination product per animal (quantity must be 1 per
  line). The destination tag is chosen explicitly; a conflict with a live
  destination tag is rejected with a `next_tag` suggestion. The source tag is
  recorded in the line description/notes for audit.
- Gender / birth date are preserved. If the mother is also transferred, the
  destination copy should point to the destination mother copy (documented
  follow-up); otherwise the source mother reference is kept.

---

## 5. Actions

### 5.1 `create`

Entry point: the generic create view, then `StockTransferOperation.create()`
(same pipeline as `Operation.create`).

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Error (on failure) |
|---|--------|----------------|--------------------|
| VC1 | Source is Project | `source.is_project` | “Stock Transfer source must be a Project entity.” |
| VC2 | Destination is Project | `destination.is_project` | “Stock Transfer destination must be a Project entity.” |
| VC3 | Destination is internal | `destination.is_internal` | “Stock Transfer destination must be an internal project.” |
| VC4 | Source ≠ destination | `source.pk != destination.pk` | “Stock Transfer source and destination projects must differ.” |
| VC5 | Both active | base `Operation.clean` | “Entity … must be active…” |
| VC6 | Amount positive | line total > 0 | `AmountCleanMixin` |
| VC7 | Officer staff + active | `OfficerMixin` | existing messages |
| VC8 | Entry floor/lock (source & destination) | base `Operation.clean` | entry-date floor/lock message |
| VC10 | Product belongs to the source | formset + `InventoryMovementLine.clean` | “Product … does not belong to …” |
| VC11 | Availability | `quantity ≤ movement_state(source_product, as_of=date)` | “Insufficient stock…” |
| VC12 | Unit increment | multiple of `minimum_quantity` | “must be a multiple of the minimum increment…” |
| VC13 | One line per product | formset clean | “‘…’ is already selected on another line.” |
| VC14 | Individual quantity = 1 | formset clean | “Each animal must be transferred on its own line with quantity 1.” |
| VC15 | Value-neutral | `unit_price == product.unit_price` | “The transfer value must equal the carried value…” |
| VC16 | Template accepts transfer | `accepts_operation(STOCK_TRANSFER)` | template compatibility error |
| VC17 | Product not terminal/obligated | `validate_active` | existing terminal/obligated messages |
| VC18 | Destination tag present (individual) | non-empty tag | “A destination tag is required…” |
| VC19 | Destination tag unique in destination | no live product with the tag | “Tag ‘X’ is already used in the destination project…” + suggestion |
| VC20 | Destination tags unique within the transfer | no duplicate tags | “Tag ‘X’ is used on more than one line.” |
| VC21 | Issuance entity/operation types | destination/source are projects; document is `STOCK_TRANSFER` | `Transaction.create` message |

#### 5.1.2 Success effects

| # | Effect | Detail |
|---|--------|--------|
| SC1 | Source movement | one outbound line, `-quantity` |
| SC2 | Destination copy + movement | one product per commodity / animal; inbound `+quantity` |
| SC3 | Non-cash issuance | exactly one `STOCK_TRANSFER_ISSUANCE` (destination → source) |
| SC4 | Fund balances unchanged | not a payment type |
| SC5 | Destination cost/payable | 55k |
| SC6 | Source income/receivable | 55k |
| SC7 | Source status | `ACTIVE` / `TRANSFERRED` |
| SC8 | Destination status | `ACTIVE` |
| SC10 | No item adjustments | `supports_item_adjustments = False` |

### 5.2 `reverse`

- Reverses every active transfer movement line (source and destination).
- Reverses the non-cash issuance implicitly (counter-transaction); **no cash
  counter-transaction**.
- Restores the source product to `ACTIVE` and marks the destination copy
  `REMOVED`.
- Clears the destination cost/payable and the source income/receivable.
- Reversal guards:
  - not already reversed / not a reversal;
  - blocked if the destination product (or source product) was moved again in a
    later `SALE` / `DEATH` / `CONSUMPTION` / `STOCK_TRANSFER`;
  - checked on their own (current) entry date via the same floor/lock validation.

---

## 6. Entry-date & books-lock contract

- Both the source and destination must be active, and the date must be on/after
  each party's entry floor and after its books-lock date.
- Date-range reporting derives membership from `source/destination + date`;
  the transfer is visible in the standard entity operation list and the
  entity-based reports.

---

## 7. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `GET/POST /operations/<source_pk>/stock-transfer/create` |
| Source | the project in the URL (locked) |
| Destination | select from active internal projects, excluding the source |
| Items | one row per existing source product; on-hand only; qty capped at the available quantity; carried price prefilled |
| Individual lines | quantity 1; “Destination Tag” input prefilled from the source tag; conflict error with suggestion |
| Total | computed from line totals (read-only) |
| Payment | none |
| Detail | invoice items + movement lines; no payment/settlement or item-adjustment sections |
| List | “Stock Transfer” in the project's New Operation menu |
| Stock page | “Transfer” button on each live stock card |
| Reverse | generic reverse view (reason required) |
| Access | staff only (read-only middleware) |

---

## 8. Branch catalog

**create — validation:** VC1–VC21.  
**create — effects:** SC1–SC8, SC10.  
**reverse:** not reversed · not a reversal · downstream-move guard · movement
lines reversed · issuance reversed · source ACTIVE · destination REMOVED ·
payable/receivable cleared · balances unchanged.

---

## 9. Test coverage matrix

| Area | Test |
|------|------|
| Commodity transfer stock/value/status | `test_stock_transfer_create.StockTransferCreateTest.test_transfer_moves_stock_and_value` |
| Non-cash issuance direction/amount | `...test_transfer_creates_one_non_cash_issuance` |
| Destination cost/payable, source receivable/income | `...test_transfer_recognises_destination_cost_and_source_receivable` |
| Partial transfer | `...test_partial_transfer_keeps_source_active` |
| Consumption after transfer → current result | `...test_consumption_after_transfer_leaves_destination_cost_in_current_result` |
| Amount == line totals | `...test_amount_equals_line_totals` |
| Source/destination/equal validation | `...test_source_must_be_project`, `...test_destination_must_be_internal_project`, `...test_source_and_destination_must_differ`, `...test_destination_is_required` |
| Over-transfer / value mismatch | `...test_over_transfer_is_rejected`, `...test_value_must_equal_carried_price` |
| Individual tag free/conflict/duplicate/model backstop | `...test_individual_animal_keeps_tag_when_free`, `...test_individual_animal_conflicting_tag_is_rejected`, `...test_model_backstop_rejects_taken_destination_tag`, `...test_model_backstop_rejects_duplicate_destination_tags` |
| Reversal happy path/P&L/payables/balances | `test_stock_transfer_reversal.StockTransferReversalTest` |
| Reversal guards | `...test_cannot_reverse_already_reversed_operation`, `...test_cannot_reverse_a_reversal`, `...test_reverse_blocked_when_destination_product_moved_again` |
| Stock queries/direction/pending | `apps.app_inventory.tests.test_stock_transfer.StockTransferQueryTest` |
| Create form picker/availability/tags | `apps.app_operation.tests.views.test_views_stock_transfer_create_form` |
| Animal population report | `apps.app_report.tests.SoldAnimalProfitabilityReportingTest.test_stock_transfer_receiver_counts_as_population` |
| Mixin config | `apps.app_operation.tests.test_operation_mixins` |

---

## 10. Deferred (reporting completeness)

- Full-accrual income statement / COGS recognised at consumption.
- Equity-statement `other_changes` presentation cleanup.
- Optional `STOCK_TRANSFER_SETTLEMENT` to clear the intercompany balance.
- Mother-animal lineage remapping when the mother is transferred in the same
  operation.

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** source **Project** (giver/payee) and destination **Project** (receiver/payer) — both internal projects.

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Destination Project (receiver) | — | ▲ amount | — | ▲ transferred qty × carried cost (`InvoiceItem.unit_price` = source `Product.unit_price`) | `STOCK_TRANSFER_ISSUANCE` (non-cash, destination → source) + inbound `InventoryMovementLine` |
| `create` | Source Project (giver) | — | — | ▲ amount | ▼ transferred qty × carried cost | same issuance + outbound `InventoryMovementLine` |
| `reverse` | Destination Project | — | restored | — | restored (destination copy marked `REMOVED`) | counter-`STOCK_TRANSFER_ISSUANCE` + reversal of both movement lines |
| `reverse` | Source Project | — | — | restored | restored (source product back to `ACTIVE`) | same counter-tx and movement reversals |

No payments, adjustments, or write-offs exist; the intercompany payable/receivable remains until a future settlement (deferred).
