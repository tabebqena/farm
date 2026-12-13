# Bad-Debt Write-Off (Obligation Settlement)
**App:** `app_settlement`
**Concept:** A **financial** receivable that will never be collected is
extinguished without any cash movement, **without touching the parent
operation's declared / effective amount**, and with the loss surfaced as its
own cost line in the income statement.

> Narrow scope by design: this covers an uncollectible **sale receivable**
> (client took the goods and will never pay) and an **unrecoverable worker
> advance**. It is *not* the inventory write-off (`DEATH` / `CONSUMPTION`),
> not the stock-transfer inter-project balance (deferred), and not loan
> forgiveness (deferred).

---

## 1. Why a separate document (not an Adjustment)

An `Adjustment` changes what the operation *declared*: `AdjustableMixin`
rewrites `effective_amount`, so a discount or return makes the invoice smaller.
A bad debt is different — the amount was declared correctly and the obligation
really arose; the debtor simply will not pay.

| Layer | Meaning | Changed by a write-off? |
|-------|---------|------------------------|
| **Declared amount** | `operation.amount` (immutable) | No |
| **Effective amount** | declared ± price adjustments (`effective_amount`) | **No** |
| **Collectible amount** | effective − collected/repaid − **written off** | Yes (the remainder shrinks) |

`ObligationSettlement` is therefore a **linked document** (FK to the parent
operation, like `Adjustment`) but it is **never registered with
`AdjustableMixin`**; it writes one non-cash transaction that is documented to
itself and only enters the obligation/P&L buckets listed below.

---

## 2. Identity

| Field | Value |
|-------|-------|
| Model | `ObligationSettlement` (`app_settlement/models.py`) |
| Kinds | `SALE_BAD_DEBT_WRITE_OFF` (`"SALE_BAD_DEBT"`), `WORKER_ADVANCE_BAD_DEBT_WRITE_OFF` (`"ADV_BAD_DEBT"`) |
| Allowed parents | `SALE` → sale kind; `WORKER_ADVANCE` → advance kind |
| Transaction types | `SALE_BAD_DEBT_WRITE_OFF`, `WORKER_ADVANCE_BAD_DEBT_WRITE_OFF` |
| Direction | creditor → debtor: sale = project → client; advance = project → worker |
| Cash effect | none (not a `payment_types()` entry) |
| Immutability | `operation`, `kind`, `amount` are immutable after save |
| Reversal | counter-transaction via `ReversableModel` (reason required by the view) |

---

## 3. Direction resolution

The direction is resolved explicitly from the parent operation's roles, not by
the adjustment flip rule:

| Kind | `payment_source_fund` | `payment_target_fund` |
|------|----------------------|----------------------|
| Sale write-off | `operation.destination` (the project / creditor) | `operation.source` (the client / debtor) |
| Advance write-off | `operation.source` (the project / creditor) | `operation.destination` (the worker / debtor) |

`Transaction.create` enforces the entity-type map
(`is_project` → `is_client` / `is_worker`) and the operation-type map as a
backstop.

---

## 4. Validation

| # | Branch | Pass condition | Enforced by |
|---|--------|----------------|-------------|
| V1 | Kind matches the operation type | `kind ↔ operation.operation_type` | `clean()` |
| V2 | Amount positive | `amount > 0` | `AmountCleanMixin` |
| V3 | Reason required | non-empty `reason` | model field (`blank=False`) |
| V4 | Officer staff + active | `officer.is_staff` and `is_active` | `OfficerMixin` |
| V5 | **Cap** | `amount ≤ remaining collectible` (after prior write-offs) | `clean()` |
| V6 | Closed period | write-off date not inside a closed period of `operation.period_entity` | `clean()` |
| V7 | Live parent | parent not reversed / not a reversal | `clean()` |
| V8 | Collection blocked | collection/recovery capped at `total − settled − written_off` | `SaleWrittenOffMixin` / `WorkerAdvanceWrittenOffMixin` |
| V9 | Parent reversal blocked | reverse the write-off first | `WrittenOffMixin.reverse()` |
| V10 | Hard delete blocked | operation with write-offs cannot be hard-deleted | `Operation.hard_delete()` |

The cap is computed by the parent proxy's `amount_remaining_to_settle` /
`amount_remaining_to_repay`, which already subtract the written-off amount —
so a partial write-off leaves the non-written-off remainder collectible, and a
full write-off blocks further collection until the write-off is reversed.

---

## 5. Derivations & reports

| Surface | Effect |
|---------|--------|
| `Entity.payables_at` | debtor's payables **decrease** (target-side decrease) |
| `Entity.receivables_at` | creditor's receivables **decrease** (source-side decrease) |
| `Entity.profit_loss` / `reporting.income_statement` | the bad-debt types join the **cost** bucket (`source = project`) → gross income stays gross and the loss is its own line |
| `FinancialPeriod.outstanding_worker_advance_paid` | subtracts write-offs (an unrecoverable advance is no longer an asset) |
| `FinancialPeriod.outstanding_worker_advance_received` | subtracts write-offs (the worker's obligation is gone) |
| `balance_sheet` | receivables fall, equity falls by the same amount, reconciliation holds |
| Cash flow / fund balances | **unchanged** |

Example (sale 1000, collected 400, written off 600): income statement shows
gross income 1000 and a 600 bad-debt cost → net 400; the balance sheet shows
receivables 0; the settlement summary shows paid 400 / written off 600 /
remaining 0.

**Reversal policy:** originals are counted on their side of the fund; a
reversal row cancels its original and swaps source/target, so it is matched on
**either** side and subtracted (same-later-period cancellation). Reversing the
write-off restores the collectible amount and the reported truth.

---

## 6. Operations that are *not* covered

| Case | Why not | Status |
|------|---------|--------|
| Inventory write-off (death / consumption) | physical stock event, not a receivable | already exists (`DEATH` / `CONSUMPTION`) |
| Stock-transfer inter-project payable | internal settlement, no P&L loss | deferred (`STOCK_TRANSFER_*` slot) |
| Loan forgiveness | needs its own P&L direction for both sides | deferred (`LOAN_*` slot) |
| Entity-level bulk write-off | convenience variant, same document with an entity-pair cap | deferred |

The `SettlementKind` catalog is closed; the deferred slots are added by adding
a catalog entry, a transaction type, and its bucket entries — never by
parameterising the model freely.

---

## 7. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `GET/POST /entities/operations/<pk>/write-off/create` → `RecordSettlementView` |
| Availability | Sale / Worker Advance only, live operation, `remaining > 0`, staff |
| Form | amount (prefilled with the remaining), **reason required**, date |
| Detail page | "Bad-debt write-offs" card with the write-off list, status, reverse link and a "Write off uncollectible" button |
| Settlement summary | a "Written off (uncollectible)" row next to paid / remaining |
| Reverse route | `GET/POST .../write-off/<settlement_id>/reverse/` → `ReverseSettlementView` (reason required) |
| Legacy | the `SALE_WRITE_OFF` adjustment type is hidden from the adjustment form; historical rows stay grandfathered |

---

## 8. Tests

| Area | Test |
|------|------|
| Creation, direction, cap, reason, kind match, unsupported parent, reversed parent | `apps/app_settlement/tests/test_settlement_creation.py` |
| Balances, receivables/payables, P&L cost line, balance sheet, collection cap, reversal | `apps/app_settlement/tests/test_settlement_derivations.py` |
| Form, create/reverse views, unsupported operation redirect, detail section | `apps/app_settlement/tests/test_settlement_views.py` |
