# Adjustment
**App:** `app_adjustment`
**Concept:** Post-hoc corrections to the amount of a Purchase, Sale, or Expense operation. An adjustment creates a single transaction that either increases or decreases the effective obligation of the linked operation without changing the original operation's `amount` field.

---

---

## Single-active header + audit lines (ledger-authoritative)

- **One active accounting `Adjustment` header per operation.** It is immutable
  and edited by reverse-and-replace; only the header issues the operation's
  `*_ADJUSTMENT_INCREASE/DECREASE` ledger transaction. `Adjustment.amount` is
  the snapshot equal to its own issuance transaction, not a calculation
  source; header `type` is one of the six generic
  `PURCHASE/SALE/EXPENSE_ADJUSTMENT_INCREASE/DECREASE` values.
- **Transactions are authoritative for money calculations.** `effective_amount`
  and every as-of calculation sum active obligation transactions through
  `apps/app_transaction/obligation.py` (`Transaction.operation` indexed FK):
  issuance + adjustment increases − adjustment decreases; payments excluded.
- **Audit rows link to the operation (no 1:1 accounting link):**
  - `InvoiceItemAdjustment` — at most one active row per item (`is_active`
    partial unique constraint), complete baseline-relative snapshot; recording
    a change auto-reverses the previous active row. Reversing returns the item
    to baseline.
  - `ExpenseLineAdjustment` — at most one active row per line; baseline-relative
    `previous_amount`/`new_amount`/`delta`.
  - `PriceAdjustment` — sibling audit row for signed total adjustments without
    touching child lines; one active row per operation; `previous_amount = 0`,
    signed `new_amount`, `delta = new_amount`.
- The "reverse only the latest adjustment" guard is **removed**: each line/item
  has one active row, so the row to reverse is unambiguous. Superseded rows are
  already reversed and fail through the existing already-reversed path.
- All mutations go through `apps/app_adjustment/services.py`
  (`apply_line_changes`, `record_price_adjustment`, `reverse_audit_row`):
  operation-row lock → audit changes/auto-supersede → reverse old header → issue
  replacement header (none when net is zero).
- Datetimes are stored UTC; display is `Africa/Cairo`; `as_of` means the end of
  that Cairo business day. Migration pairs reverse and replace at the same run
  datetime.

## Shared line & adjustment contract

`InvoiceItem` (product-backed lines) and `ExpenseLine` (category-backed lines)
remain separate concrete tables, but share one behavioral layer in
`apps/app_base/line_contract.py`:

- **Line read contract** (`OperationLineMixin`) — both line kinds expose
  `quantity`, `unit_price`, `total_price`, `effective_quantity`,
  `effective_unit_price`, `effective_amount`, `has_adjustments`,
  `adjustment_rows()`, and `is_product_line` / `is_category_line`. Expense
  lines express their single amount as `quantity=1` and `unit_price=amount`;
  a removed expense line has effective quantity `0`.
- **Batch numbering** (`BatchNumberMixin`) — `InvoiceItem`, `ExpenseLine`,
  `InvoiceItemAdjustment`, `ExpenseLineAdjustment` and `PriceAdjustment` share
  one implementation of peek/allocate/sync, keeping their existing
  `NumberCounter.Kind` scopes.
- **Line-adjustment lifecycle** (`LineAdjustmentMixin`) — both adjustment
  documents share batch allocation, single-active auto-supersede, baseline
  snapshots and atomic reversal coordinated with the operation header.
  Kind-specific hooks keep product-only behavior (purchase cost sync,
  moved-quantity guard, template validation) on the invoice path and category
  validation on the expense path.
- **Uniform service** (`apps/app_adjustment/services.py::apply_line_changes`) —
  callers submit one uniform change shape (`add` / `edit` / `remove`) for
  Purchase, Sale or Expense operations; the service dispatches to the matching
  line-adjustment document. Existing adjustment classmethods remain available.

---

## AdjustmentType

Adjustments are typed and the type implicitly determines the effect (INCREASE or DECREASE):

**Purchase adjustments (decreasing what we owe vendor):**
- `PURCHASE_RETURN`, `PURCHASE_DISCOUNT`, `PURCHASE_OVERCHARGE`, `PURCHASE_SHORTAGE`, `PURCHASE_DAMAGE`, `PURCHASE_GENERAL_REDUCTION`

**Purchase adjustments (increasing what we owe vendor):**
- `PURCHASE_UNDERCHARGE`, `PURCHASE_TAX_ADDITION`, `PURCHASE_FREIGHT`, `PURCHASE_GENERAL_INCREASE`

**Sale adjustments (decreasing what client owes us):**
- `SALE_RETURN`, `SALE_DISCOUNT`, `SALE_OVERCHARGE`, `SALE_SHORTAGE`, `SALE_DAMAGE`, `SALE_GENERAL_REDUCTION`

> `SALE_WRITE_OFF` is **legacy**: bad debts are now recorded through the
> dedicated write-off document ([`settlement.md`](settlement.md)) so the loss
> is a separate cost line and the declared/effective amount is never rewritten.
> The type is hidden from the adjustment form but kept for historical rows.

**Sale adjustments (increasing what client owes us):**
- `SALE_UNDERCHARGE`, `SALE_TAX_ADDITION`, `SALE_LATE_FEE`, `SALE_GENERAL_INCREASE`

**Expense adjustments** (mapped to `EXPENSE_ADJUSTMENT_INCREASE` / `EXPENSE_ADJUSTMENT_DECREASE` transactions)
- General types: `EXPENSE_GENERAL_INCREASE`, `EXPENSE_GENERAL_REDUCTION` (reason required)
- Line-correction types: `EXPENSE_ITEM_CORRECTION_INCREASE`, `EXPENSE_ITEM_CORRECTION_DECREASE` (created by `ExpenseLineAdjustment` when an expense line is added, its effective amount changed, or the line removed — see below)

---

## Invoice item adjustments

`InvoiceItemAdjustment` records exactly one change to a PURCHASE or SALE
invoice: adding a new item (`kind=ADDED`), or editing an existing item's
quantity/unit price (`kind=EDITED`; quantity `0` is a financial removal). Each
row links 1:1 to an accounting `Adjustment` (`related_name="item_adjustment"`).

- The Adjust Items screen can add new items, edit existing items and zero
  items in one submit: `InvoiceItemAdjustment.apply_changes()` creates one row
  + one `Adjustment` + one transaction per changed/added item, shares one
  `batch_number`, and is atomic (all-or-nothing).
- `ADDED` rows create the `InvoiceItem` (`origin=MANUAL`) and use a 0/0
  baseline, so `value_delta = quantity × unit_price` and the linked
  `Adjustment` is `*_ITEM_CORRECTION_INCREASE`. No movement lines are created;
  the added item appears as a pending obligation and is moved manually later.
- `quantity_delta` / `value_delta` are computed from the item's before-effective
  state (latest prior active, non-mirror row), so sequential rows each report
  only their own incremental delta. For items created via `ADDED`, the base
  fallback is 0/0.
- `InvoiceItem.adjusted_quantity`, `adjusted_unit_price`,
  `adjusted_total_price` and `has_adjustments` read active non-reversed,
  non-mirror rows; an item whose `ADDED` row is reversed has effective 0/0 and
  is shown as **VOID** (`is_void_added_item`).
- Row `type` follows the signed delta (increase/decrease).
- Validation mirrors the invoice wizard: `new_quantity` (when positive) must be
  a multiple of the template's minimum increment, and `new_unit_price` must be
  positive. `new_quantity=0` remains financial removal, still capped by VA3
  (no active movement).
- Purchase unit-price adjustments sync the effective price onto the linked
  `Product.unit_price` rows (and newly received products use
  `adjusted_unit_price`); reversing the price adjustment restores the prior
  cost. Sale price adjustments change revenue only and leave product cost
  untouched.
- Reversing the linked `Adjustment` delegates to
  `InvoiceItemAdjustment.reverse()` (and vice versa), restoring the previous
  effective values. Only the newest active row for an item may be reversed: if a
  later active row exists, reversal raises a `ValidationError` ("not the latest
  adjustment for this item") before any linked adjustment/transaction is written.
  Reverse the later rows first; rows on different items remain independent.
- Reversing a row that sets `new_quantity` is also blocked when the effective
  quantity after reversal (latest prior active row, else base effective
  quantity; 0 for an `ADDED` row) would be below the active moved quantity —
  `ValidationError` telling the officer to reverse the movements first.
  Price-only rows are unaffected.
- **SALE INDIVIDUAL** items are limited to quantity 1: enforced in
  `SaleItemForm`, `InvoiceItem.clean` (SALE only), `InvoiceItemAdjustment.clean`,
  and sale movement lines (`InventoryMovementLine.clean`). PURCHASE INDIVIDUAL
  bulk invoice lines (e.g. 10 calves) remain allowed.
- Inventory treats `adjusted_quantity` as the effective contract quantity:
  movement caps, movement-form `max_allowed`, deferred-movement remaining and
  `pending_items` all follow it. Movement-date-aware validation uses the
  effective quantity as of the movement/operation date
  (`adjusted_quantity_as_of`), matching `pending_items(as_of=...)`. An
  adjustment itself is purely financial — it never creates or removes stock;
  extra quantity is received/dispatched via movement lines (INDIVIDUAL
  purchases mint new tagged `Product` rows for extra heads; SALE movements
  select active product(s) matching the item template).

---

## Expense line adjustments

`ExpenseLineAdjustment` is the expense counterpart of `InvoiceItemAdjustment`
(sharing `LineAdjustmentMixin` and the uniform `apply_line_changes` service): one
row records exactly one line change (`ADDED`, `EDITED`, `REMOVED`) on an
`ExpenseLine` and links 1:1 to an accounting `Adjustment`
(`related_name="expense_line_adjustment"`) that carries the signed delta into
`operation.effective_amount` and the ledger (`EXPENSE_ADJUSTMENT_INCREASE` /
`EXPENSE_ADJUSTMENT_DECREASE`).

- The line's base `amount` stays immutable; `ExpenseLine.effective_amount`
  applies the newest active row (a reversed `ADDED` leaves an added line at 0).
- Remove zeroes the effective amount via a decrease adjustment; the row is never
  deleted.
- `ExpenseLineAdjustment.apply_changes()` applies several changes atomically
  with one shared `batch_number`, creating one `Adjustment` per changed line.
- Reversing the linked `Adjustment` delegates to `ExpenseLineAdjustment.reverse()`
  (and vice versa), restoring the previous effective state. Only the newest active
  row for a line may be reversed: if a later active row exists, reversal raises a
  `ValidationError` ("not the latest adjustment for this expense line") before any
  linked adjustment/transaction is written. Reverse the later rows first; rows on
  different lines remain independent.

---

## Transaction flow

- The adjustment reuses the linked operation's `payment_source_fund` and `payment_target_fund`.
- A DECREASE adjustment creates a **counter-direction** transaction — the operation's target becomes the source and vice versa (e.g. `PURCHASE_ADJUSTMENT_DECREASE`: vendor → project; `SALE_ADJUSTMENT_DECREASE`: project → client; `EXPENSE_ADJUSTMENT_DECREASE`: world → project) — with type `*_ADJUSTMENT_DECREASE`, effectively recording a credit against the obligation. This flipped direction is what the reporting contract depends on: the decrease types sit in the payables/receivables **target-side decrease** bucket (financial_reports §3.2) and are summed on the **opposite side** of the increases in P&L and Basic Numbers (financial_reports §3.3/§3.9) — summing them on the increase side would invert their P&L effect or miss expense rebates entirely.
- An INCREASE adjustment keeps the operation's direction, with type `*_ADJUSTMENT_INCREASE`.
- The `effect` field (`INCREASE`/`DECREASE`) is auto-set from the type during `clean()`.

---

## Validation
- `operation` must be a Purchase, Sale, or Expense operation (other types raise ValidationError)
- Bad-debt write-offs are **not** adjustments — see [`settlement.md`](settlement.md)
- `type` must match the operation's operation_type (Purchase types on Purchase ops, etc.)
- General adjustment types (`*_GENERAL_INCREASE` / `*_GENERAL_REDUCTION`) require a non-empty `reason`
- `amount` must be positive
- `officer` must be a staff, active `User` (`OfficerMixin`: `officer.is_staff=True` and `officer.is_active=True`)

**Immutability:** `operation`, `type`, `amount`, `effect` cannot be changed after save

---

## Effective amount

`operation.effective_amount` is the transaction-backed active obligation sum
(issuance + adjustment increases − adjustment decreases; `as_of` uses the end of
that Cairo business day).

---

## Tasks

**Transactions**
- [x] Verify PURCHASE adjustment creates PURCHASE_ADJUSTMENT_INCREASE or PURCHASE_ADJUSTMENT_DECREASE transaction
- [x] Verify SALE adjustment creates SALE_ADJUSTMENT_INCREASE or SALE_ADJUSTMENT_DECREASE transaction
- [x] Verify EXPENSE adjustment creates EXPENSE_ADJUSTMENT_INCREASE or EXPENSE_ADJUSTMENT_DECREASE transaction
- [x] Verify adjustment transaction source and target match the operation's payment funds
- [x] Verify adjustment transaction amount matches the adjustment amount

**Type → Effect mapping**
- [x] Verify PURCHASE_RETURN sets DECREASE effect
- [x] Verify PURCHASE_DISCOUNT sets DECREASE effect
- [x] Verify PURCHASE_UNDERCHARGE sets INCREASE effect
- [x] Verify PURCHASE_FREIGHT sets INCREASE effect
- [x] Verify SALE_RETURN sets DECREASE effect
- [x] Verify SALE_WRITE_OFF sets DECREASE effect
- [x] Verify SALE_LATE_FEE sets INCREASE effect
- [x] Verify GENERAL_REDUCTION types set DECREASE effect
- [x] Verify GENERAL_INCREASE types set INCREASE effect

**Validation**
- [x] Verify non-adjustable operation type (e.g. LOAN) raises ValidationError
- [x] Verify Purchase and Sale operations are adjustable
- [x] Verify GENERAL type without reason raises ValidationError
- [x] Verify GENERAL type with reason saves OK
- [x] Verify non-general type without reason saves OK
- [x] Verify amount zero raises ValidationError
- [x] Verify amount negative raises ValidationError
- [x] Verify officer user must be staff
- [x] Verify officer must be active

**Immutability**
- [x] Verify `operation` is immutable after save
- [x] Verify `type` is immutable after save
- [x] Verify `amount` is immutable after save
- [x] Verify `effect` cannot be changed independently of type

**Effective amount**
- [x] No adjustments returns base operation amount
- [x] Single DECREASE adjustment reduces effective amount
- [x] Single INCREASE adjustment raises effective amount
- [x] Mixed adjustments combine correctly
- [x] Multiple DECREASE adjustments accumulate
- [x] Reversed adjustment excluded from effective amount

**Reversal**
- [x] `reverse()` returns a new Adjustment instance
- [x] Reversal is linked to the original (`reversal_of`)
- [x] Original is marked as reversed
- [x] Reversal is marked as `is_reversal`
- [x] Reversal inherits type, amount, operation from original
- [x] Reversal creates a counter-transaction
- [x] Counter-transaction flips source and target funds
- [x] Cannot reverse an already-reversed adjustment
- [x] Cannot reverse a reversal
- [x] Cannot reverse a non-latest item/line adjustment while a later active row exists for the same item/line

**Expense line adjustments**
- [x] Add a line to an existing expense (new `ExpenseLine` + increase adjustment)
- [x] Edit an expense line's effective amount (delta adjustment, base amount immutable)
- [x] Remove an expense line (decrease adjustment, row kept)
- [x] Multi-change batch is atomic and shares a `batch_number`
- [x] Reversing the linked accounting adjustment reverses the line-change row and restores effective amounts
- [x] Reports by category use effective line amounts

**UI**
- [ ] UI: add adjustment form on Purchase/Sale/Expense operation detail
- [ ] UI: list adjustments with type, amount, effect, and reversal button on operation detail
- [ ] UI: show effective amount on operation detail (base ± adjustments)
- [x] UI: add / edit amount / remove expense-line actions on the expense detail page
