# Calculation-method audit & P&L decrease/reversal fix — plan & implementation record

**Context:** after the presentation audit (2.11.0), the user asked for an audit
of the *calculation methods* themselves, then: "Is the calculation we use
correct or not?" Audit method: verify foundation builders (R1–R4), verify the
source/target directions the system actually records (adjustments, reversals,
write-offs), then trace each report's buckets, reversal policy, and
reconciliation identities against those recorded directions. Read-only audit;
fixes applied in Build mode after the user said "apply".

## Audit findings

**Verified correct**
- R1 `balance_at`: payment types only, ≤ dt, originals + reversals plain by
  side (reversal swaps side, pairs net).
- R2/R3 `payables_at`/`receivables_at`: buckets match recorded directions
  including decreases (target/source respectively), bad-debt write-offs and
  stock-transfer issuance; as-of reversal rule (reversed-after still counts).
- R4 `inventory_value`: movement signs correct (incl. SALE buyer-receipt and
  STOCK_TRANSFER destination cases); active-lines filter excludes reversals
  both ways; capital valuations released proportionally to quantity on hand
  (SQL `_capital_subquery` mirrors Python `capital_delta`).
- R6 Balance Sheet: composed only of R1–R4; no `profit_loss` dependence.
- R7 Cash Flow: operating + financing buckets exactly partition
  `payment_types()`; opening→closing identity foots (edge: unbounded flow
  side vs closing ≤ today only matters with future-dated rows).
- R14 Basic Numbers: decrease buckets summed on the opposite side (correct);
  cash companions plain-net; balances via R1–R4.
- Cache invalidation: wide `LEDGER_MODEL_LABELS` (transactions, movement
  lines, products, capital valuations, adjustments, …) bump generation.

**Bug 1 — adjustment decreases in P&L (wrong bucket / missed).**
Reduction adjustments are recorded *against* the operation direction
(`Adjustment.payment_source_fund` swaps for reduction types;
`app_base/mixins.py` creates transactions from those funds): sale return =
source project → target client; purchase discount = vendor → project;
expense rebate = world → project. But `Entity.profit_loss` and
`income_statement` summed decreases on the *same* side as increases:
sale/purchase decreases landed in the wrong bucket (inverting their effect
on net — e.g. sale 1000 + return 200 reported net 1200 instead of 800) and
expense decreases were missed entirely. Tests missed it because they seeded
issuances only and pinned builder ≡ model (identical logic). Affected:
R5, R5b (realized component), R8 retained-earnings, lifetime result.
Same flaw in R13's `_expense_total` (source-side decrease sum): expense
rebates missed, pool overstated.

**Bug 2 — reversal matching on either side (dual-role double-negation).**
`_fund_transaction_sum` / `_signed_by_type` matched reversal rows on
*either* side and negated them in *both* buckets. For dual-role types
present in income and cost buckets (SALE/PURCHASE_ISSUANCE, adjustment
increases, decreases, STOCK_TRANSFER_ISSUANCE) a reversal was negated
twice, so reversing such a transaction did not cancel it in P&L
(e.g. reversing a 100 sale left net at +100). Single-role types (write-offs,
expenses) were unaffected, which is why real-flow settlement tests passed.

## Implemented (2.11.1)

- `Entity._profit_loss_compute`: income-decrease summed on source side,
  cost-decrease on target side (side disambiguates dual-role decrease types
  by fund role), with explanatory comment.
- `reporting._income_statement_compute`: split into four bucket maps with
  per-bucket sides (builder now runs 4 aggregates; `test_cache` query-count
  assertion updated 2 → 4).
- `reporting._expense_total`: decrease bucket summed on target side.
- `_fund_transaction_sum` + `_signed_by_type`: reversal rows matched on the
  **opposite** side from the requested direction (swapped-side), cancelling
  in the original's bucket only.
- Tests: seeding decreases with their real recorded directions
  (`test_decreases_recorded_against_operation_direction` asserting builder
  *and* model totals), reversed-decrease-pair cancellation, sale-reversal
  net==0 strengthening, R13 `test_expense_decrease_reduces_pool`. One R13
  fixture corrected: its hand-made "reversal" row had not swapped
  source/target like real reversals do.
- Spec §3.3 formula corrected (it encoded the same-side sum), §3.8 expense
  pool, §6 reversal table, §9 test matrix.

## Verification

- Affected suites: `app_report`, `app_settlement`, `app_entity`,
  `app_adjustment`, `app_operation`, `app_base.test_cache` → 1608 OK.
- Targeted coverage: no new line uncovered (remaining misses pre-existing).
- `manage.py test apps --parallel=10` → 2329 tests OK; `manage.py check` clean.
- Impact note: figures change only where decrease adjustments or reversals of
  dual-role issuances exist in the data; Basic Numbers/payables/receivables
  were already correct, so cross-report agreement improves.
