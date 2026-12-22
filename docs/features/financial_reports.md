# Financial Reports — Reporting Contract

**Epic:** 7 — Reporting & Dashboards (`docs/specs/README.md` → `epic_7_reporting`)
**Type:** Read-only aggregation — no writes
**Actions:** `view`, `scope-by-entity`, `scope-by-date-range` (no `create` / `reverse` / `pay`)
**Contract status:** v1 (mapped) — report formulas registered against implementing properties/views, per-entity-type applicability recorded, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Financial Reports** feature.
> Every clause below names its implementing code (model → derived property → stock → transaction type → view → template) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> This feature spec follows the shared structure of `_OPERATION_SPEC_TEMPLATE.md` where it applies, adapted from a mutating operation to a **read-only** reporting domain (the "actions" are queries, not writes).

---

## 1. Identity — report catalog

The reporting surface exposes **four accounting statements**, a **stock-inclusive current result**, a **sold-animal profitability allocation**, plus **operational summary views**. Every report is a *derived, read-only* calculation over `Transaction` and `InventoryMovementLine` data, scoped by a supplied date range — nothing here writes.

| # | Report | Type | Scope | As-of semantics | Primary implementation |
|---|--------|------|-------|-----------------|------------------------|
| R1 | Fund Balance | point-in-time | person + project | as of `dt` | `Entity.balance_at` |
| R2 | Payables | point-in-time | person + project | as of `dt` | `Entity.payables_at` |
| R3 | Receivables | point-in-time | person + project | as of `dt` | `Entity.receivables_at` |
| R4 | Inventory Value | point-in-time | project only | as of `dt` | `stock.inventory_value` |
| R5 | Income Statement (P&L) | date range | project only | `[start, end]` | `app_report.reporting.income_statement` (multi-step, matched COGS) |
| R5b | Current Profit & Loss (incl. unsold stock) | date range | project only | `[start, end]` + today | `app_report.reporting.current_result` / `lifetime_result` (= R5 net + R15 total) |
| R6 | Balance Sheet | range-end snapshot | project only | range end (else today) | `app_report.reporting.balance_sheet` |
| R7 | Cash Flow Statement | date range | person + project | `[start, end]` | `app_report.reporting.cash_flow` |
| R8 | Statement of Changes in Equity | date range | person + project | `[start, end]` | `app_report.reporting.equity` |
| R13 | Sold-Animal Profitability | date range or all time | project only | `[start, end]` / all time | `app_report.reporting.sold_animal_profitability` |
| R14 | Basic Numbers | date range flows + range-end balances | project only | `[start, end]` flows; balances as of `end` | `app_report.reporting.basic_numbers` |
| R15 | Biological & Valuation Changes | date range | project only | `[start, end]` | `app_report.reporting.biological_changes` |

**Configuration / currency:**
- Currency symbol: `settings.CURRENCY_SYMBOL` (default `"$"`) — every amount renders with this symbol.
- Amounts are `Decimal` at the four-decimal storage precision, rendered with the `money` filter (minimum two, maximum four decimals; see [Money & quantity precision](../guides/MONEY_PRECISION.md)).
- Virtual entities (world / system) have **no reports** — they are bookkeeping counters, not reportable subjects.

---

## 2. Registered business logic (contract map)

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Entity types (person / project / system / world) | `EntityType` + `Entity` in `apps/app_entity/models/__init__.py` |
| Derived balance / obligation / P&L properties | `Entity.balance_at`, `payables_at`, `receivables_at`, `profit_loss` — same file |
| Entry floor & books lock | `Entity.entry_floor` / `Entity.locked_through` + `Entity.validate_writable_date` in `apps/app_entity/models/__init__.py` |
| Transaction ledger row | `Transaction` in `apps/app_transaction/models.py` |
| Transaction-type classification | `TransactionType` in `apps/app_transaction/transaction_type.py` |
| Movement-based stock valuation | `stock.inventory_value` / `movement_state` / `valuation_unit_cost` in `apps/app_inventory/stock.py` |

### 2.2 Report metrics (derived properties)

| Report / metric | Implementing code |
|-----------------|-------------------|
| Fund balance at a date | `Entity.balance_at` → `Entity._tx_sum` (payment types only) |
| Payables / receivables | `Entity.payables_at` / `receivables_at` → `Entity._tx_sum_excluding_reversed` |
| P&L for a date range | `Entity.profit_loss(start, end)` → `_signed_sum` (reversal-negated) |
| Range cash in / out | `reporting.cash_flow` (date-range sums by activity) |
| Range opening / closing balance | `Entity.balance_at(start − 1 day)` / `balance_at(end or today)` |
| Range inventory flows | `reporting.current_result` (inventory change over the range) |
| Range payables / receivables flows | `Entity.payables_at` / `receivables_at` evaluated at the range bounds |
| Outstanding loans / advances | inside the `receivables_at` / `payables_at` buckets |
| Balance-sheet snapshot | `reporting.balance_sheet(entity, as_of)` (equity = residual, §3.4) |
| Range profit / loss | `Entity.profit_loss(start, end)` |
| Entry-floor / lock flags | `Entity.entry_floor`, `Entity.earliest_writable_date`, `Entity.locked_through` |

### 2.3 Transaction-type classification layer

| Concern | Implementing code |
|---------|-------------------|
| Types that move cash (affect balance) | `TransactionType.payment_types()` |
| Types that record obligations/receivables (no cash) | `TransactionType.issuance_types()` |
| Adjustment increase / decrease pairs | `PURCHASE/SALE/EXPENSE_ADJUSTMENT_INCREASE/DECREASE` |
| Reversal linkage | `Transaction.reversal_of` / `reversed_by` |

### 2.4 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Entity detail — balance + financial summary card | `entity_detail_view` + `app_entity/entity_detail.html` |
| Payment-transactions page (running balance) | `entity_payment_transactions_view` + `app_transaction/entity_payment_transactions.html` |
| Payables page (running obligation) | `entity_payables_view` + `app_transaction/entity_payables.html` |
| Receivables page (running obligation) | `entity_receivables_view` + `app_transaction/entity_receivables.html` |
| Report hub | `reports_hub_view` + `app_report/report_hub.html` |
| Basic Numbers page | `basic_numbers_view` + `app_report/basic_numbers.html` |
| Income Statement page | `income_statement_view` + `app_report/income_statement.html` |
| Biological & Valuation Changes page | `biological_changes_view` + `app_report/biological_changes.html` |
| Current Profit & Loss page | `current_result_view` + `app_report/current_result.html` |
| Sold-Animal Profitability page | `sold_animal_profitability_view` + `app_report/sold_animal_profitability.html` |
| Balance Sheet page | `balance_sheet_view` + `app_report/balance_sheet.html` |
| Cash Flow page | `cash_flow_view` + `app_report/cash_flow.html` |
| Equity page | `equity_statement_view` + `app_report/equity_statement.html` |
| Report computation helpers | `apps/app_report/reporting.py` |
| Stock detail (project only) | `stock_detail` view + template |
| URL wiring | `apps/app_transaction/urls.py`, `apps/app_operation/urls.py`, `apps/app_inventory/urls.py` |
| Navigation entries | `apps/app_base/navigation.py` |

### 2.5 Tests

| Concern | Test file |
|---------|-----------|
| Entity detail financial-summary context | `apps/app_entity/tests/test_views_get_entity_detail_view.py` |
| Payment transactions / payables / receivables pages | `apps/app_transaction/tests.py` (`EntityTransactionsViewTests`, `EntityPayablesViewTests`, `EntityReceivablesViewTests`) |
| Stock valuation | `apps/app_inventory/tests/test_stock.py` |
| Report pages (hub + four statements + Current Profit & Loss) and computation helpers | `apps/app_report/tests.py` |
| Sold-animal profitability equal-share allocation, scope, reversals, empty population | `apps/app_report/tests.py` (`SoldAnimalProfitabilityReportingTest`, `SoldAnimalProfitabilityViewTest`) |

---

## 3. Report definitions & formulas

### 3.0 Common building blocks (how every amount is derived from the models)

Every cash amount is an **aggregation over `Transaction` rows**; every stock amount is an **aggregation over `InventoryMovementLine` / `Product` / `ProductCapitalValuation` rows**. The shared rules:

- **Cash rows** = `Transaction` with `type` in the report's type set. The ledger has no balance column — balance is always `SUM(amount)` grouped by direction.
- **Direction** is decided by which foreign key points at the reporting entity: `source = entity` means the entity gives the amount (outgoing), `target = entity` means the entity receives it (incoming).
- **`Transaction.type`** is the only discriminator between cash movement, obligations, and value bookkeeping. The sets come from `TransactionType.payment_types()` (cash) and `TransactionType.issuance_types()` (obligations).
- **Reversal linkage:** a reversal row carries `reversal_of → original`; the original exposes `reversed_by → reversal`. Each report decides whether to include or exclude these (see §6).
- **Stock rows:** `InventoryMovementLine` carries `product`, `quantity`, `date`, and an implicit sign from `operation.operation_type` (PURCHASE / BIRTH = inbound `+`; SALE / DEATH / CONSUMPTION = outbound `−`). Value per unit is `Product.unit_price` (the carried cost). Value-only adjustments come from `ProductCapitalValuation.amount` (signed: gain `+`, loss `−`), linked to `product` and to an `operation` that may be reversed.

---

### 3.1 R1 — Fund Balance

- **Purpose:** net cash position of an entity's fund at a point in time.
- **Scope:** person + project (world/system excluded — virtual).
- **Calculation (models):** over `Transaction` where
  - `type IN TransactionType.payment_types()`,
  - `date ≤ as_of`:
  - `incoming = SUM(amount)` where `target = entity`
  - `outgoing = SUM(amount)` where `source = entity`
  - **balance = incoming − outgoing**
- **Reversal handling:** original **and** reversal transactions are both counted (with their own sign), so a cross-period reversal lands in the correct period with the correct sign.
- **Status:** implemented — `Entity.balance_at` / `Entity.balance` (today).

---

### 3.2 R2 / R3 — Payables & Receivables

- **Purpose:** outstanding obligations owed **by** the entity (payables) and amounts owed **to** the entity (receivables), at a point in time.
- **Scope:** person + project. A person can hold both sides across roles (vendor ⇒ receivable, client ⇒ payable, lender ⇒ receivable, worker ⇒ payable).
- **Calculation (models):** over `Transaction` where
  - `date ≤ as_of`,
  - `reversal_of IS NULL` (reversal rows are not obligations),
  - and (`reversed_by IS NULL` OR `reversed_by.date > as_of`) — an original reversed after `as_of` still counts today:
  - **payables = [Σ source-side increase − Σ source-side decrease] + [Σ target-side increase − Σ target-side decrease]** with the buckets:
    - source increase: `PURCHASE_ISSUANCE`, `PURCHASE_ADJUSTMENT_INCREASE`, `SALE_ISSUANCE`, `SALE_ADJUSTMENT_INCREASE`, `EXPENSE_ISSUANCE`, `EXPENSE_ADJUSTMENT_INCREASE`, `PROJECT_REFUND_ISSUANCE`, `STOCK_TRANSFER_ISSUANCE`
    - source decrease: `PURCHASE_PAYMENT`, `SALE_COLLECTION`, `EXPENSE_PAYMENT`, `WORKER_ADVANCE_REPAYMENT`, `LOAN_REPAYMENT`, `PROJECT_REFUND_PAYMENT`
    - target increase: `WORKER_ADVANCE_PAYMENT`, `LOAN_PAYMENT`
    - target decrease: `PURCHASE_ADJUSTMENT_DECREASE`, `SALE_ADJUSTMENT_DECREASE`, `EXPENSE_ADJUSTMENT_DECREASE`, `SALE_BAD_DEBT_WRITE_OFF`, `WORKER_ADVANCE_BAD_DEBT_WRITE_OFF`, `LOAN_BAD_DEBT_WRITE_OFF`
  - **receivables = the mirror buckets** (the same transaction sets, with source/target and increase/decrease swapped — a receivable for one side is the counterpart of the other's payable).
- **Reversal handling:** `_tx_sum_excluding_reversed` — reversal rows excluded; originals reversed before `as_of` excluded, reversed after `as_of` still counted.
- **Status:** implemented — `Entity.payables_at` / `receivables_at` (+ drill-down pages R10/R11, §3.7).

---

### 3.3 R5 — Income Statement / P&L

- **Purpose:** summarize **revenues**, matched **cost of goods sold**, **operating expenses** and other adjustments over a period → **net profit or loss** (multi-step statement, historical cost).
- **Scope:** project **only**. Correction Credit/Debit may also target a **Person** fund, but persons have no P&L: those transactions are outside the income statement.
- **Calculation (models):** over `Transaction` and `InventoryMovementLine` in `date ∈ [start, end]` (both bounds inclusive; either may be absent = unbounded), reversal-aware (`signed`: originals `+`, reversals `−`; reversal rows swap source/target and are matched on the opposite side):
  - **Revenue** = `Σ signed(target = fund ∧ type ∈ {SALE_ISSUANCE, PURCHASE_ISSUANCE (project as vendor), SALE_ADJUSTMENT_INCREASE, PURCHASE_ADJUSTMENT_INCREASE})` **−** `Σ signed(source = fund ∧ type ∈ {SALE_ADJUSTMENT_DECREASE, PURCHASE_ADJUSTMENT_DECREASE})`.
  - **Cost of goods sold (COGS)** = `Σ signed ± quantity × Product.unit_price` over `InventoryMovementLine` rows of `SALE` operations where `product.entity = fund` and `operation.destination = fund` (the seller's dispatch lines; all stock natures — animals, feed, medicine — share the rule; internal-client buyer receipts belong to the buyer and are excluded). Stock purchases are **not** an expense when bought: they stay in inventory and become COGS when sold.
  - **Gross profit** = Revenue − COGS.
  - **Operating expenses** = `Σ signed(source = fund ∧ type ∈ {EXPENSE_ISSUANCE, EXPENSE_ADJUSTMENT_INCREASE, SALE_BAD_DEBT_WRITE_OFF, WORKER_ADVANCE_BAD_DEBT_WRITE_OFF, LOAN_BAD_DEBT_WRITE_OFF})` **−** `Σ signed(target = fund ∧ type ∈ {EXPENSE_ADJUSTMENT_DECREASE})` **+ stock consumed** = `Σ signed quantity × Product.unit_price` over `CONSUMPTION` movement lines owned by the project (`operation.source = fund`). Consumption is an operating expense at the consumed date (feed/medicine), valued at carried cost; it never appears as a ledger transaction.
  - **Operating profit** = Gross profit − Operating expenses.
  - **Other adjustments** = `Σ signed(target = fund ∧ CORRECTION_CREDIT_ISSUANCE)` − `Σ signed(source = fund ∧ CORRECTION_DEBIT_ISSUANCE)`.
  - **Net profit / (loss)** = Operating profit + Other adjustments.
  - Decrease adjustments are recorded **against the operation direction** (the operation's target pays its source — sale return: source=project, target=client; purchase discount: source=vendor, target=project; expense rebate: source=world, target=project); summing decreases on the increase side would invert their P&L effect.
  - **Internal stock transfers** (`STOCK_TRANSFER_ISSUANCE` and `STOCK_TRANSFER` movement lines) are **memo only**: they are excluded from revenue, COGS, expenses and net profit. Each project shows what it received and sent (quantity + carried value) in a memo section.
- **Deliberately excluded from net profit:** Births, Deaths, Capital Gain/Loss (and the release of a capital valuation as valued stock leaves) are **not** accounting transactions — their value effect flows through inventory value (`stock.inventory_value`) and is reported separately in R15, linked from the Income Statement.
- **Reversal handling:** originals **and** reversals are included with the correct sign on both transactions and movement-line buckets, so cross-period reversals land in the right period.
- **Presentation:** sectioned multi-step layout (Revenue → Cost of Goods Sold → Gross Profit → Operating Expenses incl. Stock consumed → Operating Profit → Other Adjustments → Net Profit / (Loss)), human-readable transaction-type labels linking to the entity operations list (mapped operation types + same range), memo stock-transfer section, printed accrual/COGS/consumption footnote, and links to R15 (biological & valuation changes) and R5b (current result) with the same range.
- **Status:** implemented — `app_report.reporting.income_statement`; surfaced by the Income Statement report. `Entity.profit_loss` remains the legacy single-step accrual property (not used by R5).
- **Stock-inclusive current result (R5b):** `app_report.reporting.current_result(entity, start, end)` composes
  **Income Statement net (R5) + Biological & Valuation Changes total (R15)**;
  `lifetime_result(entity)` is the since-entity-start variant. It has its **own report page** (`reports/<entity_pk>/current-result/`, a report-hub card and navigation entry) rather than being mixed into the Income Statement. Inventory is valued at purchase cost plus capital revaluations (§3.4), so the result is at cost unless the herd is marked to market. Invoiced-but-not-yet-received/dispatched items can temporarily skew the stock change; the stock page flags them as pending. The page shows the opening (`start − 1 day`) and closing stock values with `?as_of=` snapshot links (stock change is informational and not added to the total), and the lifetime card shows its opening stock at the entry floor and always runs to today regardless of the selected range (stated in the printed footnote).

---

### 3.4 R6 — Balance Sheet

- **Purpose:** financial position **at a moment in time**: Assets (what the entity owns), Liabilities (what the entity owes), Equity (ownership residual).
- **Scope:** project only (for a person the sheet collapses to: Assets = balance, Liabilities = 0, Equity = balance — see §4).
- **As-of:** the range end date when given, else today.
- **Calculation (models)** — intended full sheet, all as-of `as_of`:
  - **Cash & fund balance** = `balance_at(as_of)` (R1).
  - **Receivables** = `receivables_at(as_of)` (R3) — this already includes trade receivables **and** loans given (`LOAN_PAYMENT` as source) **and** advances paid (`WORKER_ADVANCE_PAYMENT` as source).
  - **Inventory value** = `stock.inventory_value(entity, as_of)` = per product: net active movement quantity × `Product.unit_price` + Σ `ProductCapitalValuation.amount` (rows whose `operation.reversed_by` is null).
  - **Assets** = cash + receivables + inventory. *(Equivalently: cash + inventory + `outstanding_loan_credited` + `outstanding_worker_advance_paid` + trade receivables — do **not** add loans/advances twice.)*
  - **Payables** = `payables_at(as_of)` (R2) — already includes trade payables, loans received, and advances received.
  - **Liabilities** = payables.
  - **Equity** = Assets − Liabilities (residual) = contributed capital + cumulative retained earnings (P&L).
- **Current implementation:** the full reconciled sheet — cash + receivables (incl. loans/advances given) + inventory vs payables (incl. loans/advances received) — is rendered by `app_report.reporting.balance_sheet` on the Balance Sheet page (R6), so Assets − Liabilities reconciles exactly to contributed capital + cumulative P&L.
- **Presentation:** the sheet states its concrete as-of date and that the selected start date does not affect it; drill-downs pass `?as_of=<end>` for a past end (payables/receivables/stock snapshots) and `?end=<end>` for the payment page (balance card as of that date); the printed footnote states inventory is at cost plus capital revaluations (not market value) and that receivables/payables include loans/advances.
- **Status:** implemented — `app_report.reporting.balance_sheet` on the Balance Sheet page (R6).

---

### 3.5 R7 — Cash Flow Statement

- **Purpose:** track cash moving in and out over a period → why the balance changed.
- **Scope:** person + project.
- **Calculation (models):** over `Transaction` where `type IN TransactionType.payment_types()`, `date ∈ [start, end]`:
  - **Opening cash** = `balance_at(start − 1 day)` (0 when no start is given).
  - **cash_in** = `Σ amount` where `target = entity`; **cash_out** = `Σ amount` where `source = entity`.
  - **Closing cash** = opening + cash_in − cash_out = `balance_at(end or today)`.
  - **Activity split (intended):**
    - *Operating* — `PURCHASE_PAYMENT`, `SALE_COLLECTION`, `EXPENSE_PAYMENT`.
    - *Financing* — `CASH_INJECTION_PAYMENT`, `CAPITAL_WITHDRAWAL_PAYMENT`, `PROJECT_FUNDING_PAYMENT`, `PROJECT_REFUND_PAYMENT`, `LOAN_PAYMENT`, `LOAN_REPAYMENT`, `WORKER_ADVANCE_PAYMENT`, `WORKER_ADVANCE_REPAYMENT`, `INTERNAL_TRANSFER_PAYMENT`, `CORRECTION_CREDIT_PAYMENT`, `CORRECTION_DEBIT_PAYMENT`.
    - *Investing* — none today (Birth / Death / Capital Gain / Capital Loss are non-cash; value flows via inventory).
- **Presentation:** the printed footnote states the cash basis (payment transactions only; unpaid issuances excluded, see R5 for accrual) and that Investing has no recorded transaction types yet ($0). Beginning cash links to the payment page with `?end=<start − 1 day>` (its balance card then shows the opening balance), ending cash with `?end=<end>`, and the activity section headings link to the payment page with the same range.
- **Current implementation:** the activity-split statement is rendered by `app_report.reporting.cash_flow` on the Cash Flow page (R7).
- **Status:** implemented — `app_report.reporting.cash_flow` (R7).

---

### 3.6 R8 — Statement of Changes in Equity

- **Purpose:** explain how equity moved across a period: opening equity → capital contributed → net profit/loss → withdrawals/distributions → closing equity.
- **Scope:** person + project (different drivers, §4).
- **Calculation (models):**
  - **Person** (equity = fund balance):
    - opening equity = `balance_at(start − 1 day)` (0 when no start is given)
    - contributions (incoming payment txs) = `CASH_INJECTION_PAYMENT` + `PROJECT_FUNDING_PAYMENT` (as `target`)
    - withdrawals (outgoing payment txs) = `CAPITAL_WITHDRAWAL_PAYMENT` + `PROJECT_REFUND_PAYMENT` (as `source`)
    - correction payments (`CORRECTION_CREDIT_PAYMENT` / `CORRECTION_DEBIT_PAYMENT`) are neither contributions nor withdrawals; they land in the `other_changes` residual (closing − opening − contributions + withdrawals)
    - net change = contributions − withdrawals; closing equity = `balance_at(end or today)`.
  - **Project** (equity = contributed capital + retained earnings):
    - contributed capital = Σ incoming financing payment types (funding, injections) − Σ outgoing financing payment types (refunds, withdrawals)
    - retained earnings = `profit_loss(start, end)` over the selected range
    - distributions via `DistributionPlan` / `ShareholderAllocation` (models not yet present — future)
    - closing equity = Assets − Liabilities (R6).
- **Presentation:** the statement labels the residual honestly — *Other changes (balancing difference)* — with a printed footnote per entity type: for projects, contributed capital is **net financing cash, not share capital**, retained earnings is the **realized** accrual result (excludes unsold-stock change, linked to R5 with the same range), and the balancing difference is mainly the inventory change plus capital revaluations; for persons, only injections/funding/withdrawals/refunds are shown as such and loan/advance/correction movements fall into Other changes. Contributed/withdrawal rows link to the payment page with the same range; the closing row links to the Balance Sheet (same range) for projects only.
- **Status:** implemented — `app_report.reporting.equity` renders the statement on the Equity page (R8). Distributions via `DistributionPlan` / `ShareholderAllocation` remain a future Epic 7 deliverable.

---

### 3.7 Operational summary views (R9–R12)

| # | View | Calculation (models) | Implementing code |
|---|------|----------------------|-------------------|
| R9 | Payment Transactions | all `Transaction` where `(source = entity OR target = entity)`, `type IN payment_types()`, ordered by `date, pk`; each row annotated `direction` (incoming if `target = entity` else outgoing) and a running balance (`+amount` incoming, `−amount` outgoing); totals = Σ incoming / Σ outgoing; current balance = `entity.balance` | `entity_payment_transactions_view` |
| R10 | Payables detail | the `Transaction` rows behind R2 (same filters), annotated `direction` = increase/decrease and a running obligation balance; totals = Σ increase / Σ decrease; current obligation = `entity.payables` | `entity_payables_view` |
| R11 | Receivables detail | mirror of R10 using the R3 buckets; current obligation = `entity.receivables` | `entity_receivables_view` |
| R12 | Stock value | `stock.inventory_value(entity, today)` — per `Product` owned by the entity: net active `InventoryMovementLine.quantity` × `Product.unit_price` + Σ active `ProductCapitalValuation.amount` | `stock_detail` + `stock.inventory_value` |

### 3.8 R13 — Sold-Animal Profitability (equal-share allocation)

Answers: *what did the animals we sold actually earn after their share of the products
they consumed and the period's expenses?*

- **Scope:** the selected date range `[start, end]` (either bound optional) or
  **all time** (no bounds). Selected by the `?start=`/`?end=` query parameters;
  default is all time
- **Sold animals:** active `InventoryMovementLine` rows whose operation is a `SALE`
  with the project as seller (`operation.destination = entity`), product owned by
  the project and of `ANIMAL` nature, dated in scope. Sale revenue per line =
  `InvoiceItem.adjusted_unit_price × movement quantity`; purchase cost per line =
  `Product.unit_price × movement quantity`; `primary profit = revenue − cost`.
- **Consumed pool:** active `CONSUMPTION` movement lines sourced by the project in
  scope, valued at `quantity × Product.unit_price` (consumption is a stock event,
  so it has no `Transaction` rows).
- **Expense pool:** reversal-aware `EXPENSE_ISSUANCE + EXPENSE_ADJUSTMENT_INCREASE`
  (source side) `− EXPENSE_ADJUSTMENT_DECREASE` (target side — decreases are
  recorded reversed, §3.3) transactions booked by the project in scope.
- **Population:** animal heads present in scope. An animal is present when its
  first active inbound movement (`PURCHASE` / `BIRTH`, or a `SALE` buyer receipt)
  is inside the scope or before it, and it was not disposed of (`SALE` seller
  dispatch / `DEATH` / `CONSUMPTION`) before the scope started. Grouped products
  contribute their `quantity`.
- **Formula (equal per animal, no weight/age data):**

  ```
  pool        = consumption + expenses
  rate        = pool / population            (0 when population is 0)
  sold share  = rate × heads sold
  adjusted    = primary profit − sold share
  retained    = pool − sold share
  ```

  The sold share and retained share reconcile to the pool; the report shows summary
  cards, a per-sale table and a per-animal table.
- **Not a ledger restatement:** purchases and expenses are already recognized in
  `profit_loss`; this report allocates those existing costs and must not be added
  to or subtracted from the income statement.
- **Presentation:** the rate card is labelled *per animal present in scope* (the pool divisor, not per animal sold); *Purchase cost* is the carried unit cost and **excludes capital revaluations** on the animal (stated in a printed note). The consumed-products card links to Stock History (outbound `CONSUMPTION` in scope) and the expenses card to the operations list (`types=EXPENSE` in scope), mirroring R14.
- **Status:** implemented — `app_report.reporting.sold_animal_profitability`
  renders the page (R13).

### 3.9 R14 — Basic Numbers (plain-language building blocks)

Answers, for one project and without accounting vocabulary: *how much did we
sell, buy and spend in this date range, what stock do we hold, what do we owe,
what are we owed, and what cash do we have?*

- **Scope:** project only, one entity. Inputs are the free date range
  `[start, end]` (either bound may be absent = all time) from the shared
  report header; balances are as of `end` (else today) and ignore `start`.
- **Sales (accrual):** `SALE_ISSUANCE` with `target = entity` (project as
  seller) **+** `SALE_ADJUSTMENT_INCREASE` (target side) **−**
  `SALE_ADJUSTMENT_DECREASE` (recorded against the operation direction, so
  summed on the `source = entity` side) — reversal-aware signed sums in
  range, displayed as gross / increases / decreases / net. Companion cash
  line: net `SALE_COLLECTION` cash in range (plain received − paid, so
  reversal rows net out).
- **Purchases (accrual):** mirror image on the `source = entity` side with
  `PURCHASE_ISSUANCE` / `PURCHASE_ADJUSTMENT_INCREASE` /
  `PURCHASE_ADJUSTMENT_DECREASE` (decrease summed on the target side), plus
  a supplementary by-product-nature breakdown from purchase invoice items'
  adjusted totals and a net `PURCHASE_PAYMENT` cash line.
- **Expenses (accrual):** `EXPENSE_ISSUANCE` / `EXPENSE_ADJUSTMENT_INCREASE`
  (source side) **−** `EXPENSE_ADJUSTMENT_DECREASE` (target side), with a
  by-category breakdown from `ExpenseLine` rows (labelled as from expense
  lines, with its own subtotal — it is before adjustments and may differ
  from net expenses) and a net `EXPENSE_PAYMENT` cash line.
- **Stock consumed (informational):** the value of stock consumed in
  `[start, end]` at carried cost (`CONSUMPTION` active movement lines ×
  `Product.unit_price`, the same helper as the R13 pool component). Shown
  on its own card, explicitly **not included in expenses** — consumption is
  a stock event with no ledger rows (see R5b for the stock-inclusive
  result). Capital valuations are not allocated to the consumed portion.
- **Inventory / payables / receivables / cash (balances):** `inventory_value`
  as of `end`; `Entity.payables_at` / `receivables_at` as of `end`, each
  partitioned into economic components (suppliers, expenses due, purchases
  from clients, loans received/given, worker advances received/given,
  project refunds due, stock transfers received/delivered, other) using the
  same as-of buckets so components always sum to the model totals; cash is
  `balance_at(end)`.
- **Guidance & drill-downs:** an explanation block heads the page (accrual
  headline vs **net** cash companion; balances as of the concrete date shown
  on each card — the block prints with the page) and states that
  sales − purchases − expenses is **not profit** (purchases still in stock
  are counted in purchases; consumed stock is shown separately), linking to
  Current Profit & Loss with the same range. Sales / purchases / expenses
  headings link to the entity operations list preset with
  `types=SALE|PURCHASE|EXPENSE` and the same `date_from`/`date_to`; cash
  lines link to the payment-transactions page preset with `type=` and the
  same `start`/`end` (that page accepts the optional range, and its balance
  card then shows the balance as of `end`). The Cash Balance link carries
  the same range. Balance links (inventory / payables / receivables) pass
  `?as_of=<end>` when the range end is in the past, so the destination shows
  the same date's snapshot: payables/receivables lists bound rows to
  `date ≤ as_of` exactly like `payables_at`/`receivables_at`, and the stock
  page renders a read-only as‑of snapshot (write actions hidden). The
  consumption card links to Stock History filtered to outbound
  `CONSUMPTION` lines in range. A note in the guidance block warns that
  drill-down operation sums can differ slightly from the net card amount
  when adjustments/reversals dated in range belong to earlier operations.
- **Status:** implemented — `app_report.reporting.basic_numbers` +
  `BasicNumbersView` (`reports/<entity_pk>/basic-numbers/`), first card on
  the report hub for projects.

### 3.10 R15 — Biological & Valuation Changes

Answers: *what changed the value of the herd/stock outside the income statement
this period?*

- **Scope:** project only, date range `[start, end]` (either bound optional; no
  bounds = all time).
- **Births:** active-in-range signed `BIRTH` movement lines owned by the project
  (`operation.destination = entity`, `product.entity = entity`): quantity and
  value `sign × quantity × Product.unit_price` (`sign = +` original, `−`
  reversal). Adds to inventory value.
- **Deaths:** signed `DEATH` movement lines owned by the project
  (`operation.source = entity`, `product.entity = entity`), same quantity/value
  rule. Shown as a negative effect (inventory write-off).
- **Capital valuation change:** the capital-valuation component of inventory
  (`Σ stock_capital` over the project's products via `portfolio_queryset`) at
  range end (else today) minus that component at `start − 1 day` (0 when no
  start). This captures both new valuations in range and the proportional
  release of prior valuations as valued stock leaves (sale, death, transfer).
  Signed: positive = gain, negative = loss.
- **Total** = Births − Deaths + Capital valuation change.
- **Reconciliation:** `current result (R5b) = Income Statement net (R5) + R15 total`.
- **Not covered here:** stock consumption (feed/medicine) is an operating
  expense in R5; purchases are inventory until sold (COGS) or consumed; internal
  stock transfers are memo-only in R5.
- **Presentation:** row per category with operations-list drill-down links
  (`types=BIRTH|DEATH|CAPITAL_GAIN|CAPITAL_LOSS`, same range), printed note
  that these are not in the Income Statement and the reconciliation links to R5
  and R5b with the same range.
- **Status:** implemented — `app_report.reporting.biological_changes` +
  `BiologicalChangesView` (`reports/<entity_pk>/biological-changes/`).

---

## 4. Entity-type applicability — what matters for persons vs projects

| Metric / report | Person | Project |
|-----------------|--------|---------|
| Fund balance | ✓ — the person's wallet | ✓ — project cash position |
| Cash in / out | ✓ — injections, withdrawals, funding, refunds, repayments | ✓ — full cash-flow statement (R7) |
| Payables | ✓ — as client / borrower / debtor / worker (advance received) | ✓ — purchases, expenses, loans received, advances received |
| Receivables | ✓ — as vendor / lender / shareholder | ✓ — sales, loans given, advances paid |
| Inventory value | ✗ — persons hold no stock | ✓ — movement-based stock value (R4/R12) |
| Income Statement / P&L | ✗ — `profit_loss` raises for non-projects | ✓ — R5, the primary project profitability report |
| Balance Sheet | reduced — Assets = balance, Liabilities = 0, Equity = balance | ✓ — R6 full sheet (assets / liabilities / equity) |
| Statement of Changes in Equity | equity = balance (injections − withdrawals) | equity = contributed capital + retained earnings (− distributions) |
| Sold-Animal Profitability | ✗ — persons hold no animal stock | ✓ — equal-share allocation of consumed products + expenses to sold animals (R13) |
| Basic Numbers | ✗ — person funds have no sales/purchases/stock cards | ✓ — plain accrual totals + cash companions + range-end balances (R14) |
| Biological & Valuation Changes | ✗ — persons hold no stock | ✓ — births, deaths and capital valuation changes (R15) |
| Entry floor / books lock | ✓ — floor from `start_date`; optional staff-set `locked_through` | ✓ — same; reports use free date ranges (R5–R8) |
| Loans / worker advances | ✓ — tracked via receivables/payables buckets | ✓ — inside `payables_at`/`receivables_at` buckets |

**Key asymmetry (spec contract):** P&L and full balance sheet are **project-only**. A person's "financial statements" reduce to balance, cash flows, and the payables/receivables positions — the system therefore never offers R5/R6 for a person.

---

## 5. Date-range & as-of contract

- **Interval semantics:** `[start, end]` — both bounds inclusive dates; either
  bound may be absent (`None` = unbounded, i.e. all time on that side).
- **As-of reference:** the range end date when given, else today. Balance-sheet
  and current-result snapshots evaluate at this date.
- **Opening balances:** `balance_at(start − 1 day)` — the beginning-of-range
  cash position (0 when no start is given); the same day-before rule applies
  to opening inventory/receivables/payables in R5b/R8.
- **No persisted periods:** reports take `?start=`/`?end=` query parameters
  (plus All time / This year / Last 12 months presets); default is all time.
  There is no period chaining, named-period registry, or stored snapshot —
  every figure is computed live from `Transaction`/`InventoryMovementLine`
  rows in the range.
- **Entry floor & books lock (writes, not reads):** entries cannot be dated
  before an entity's `entry_floor` (`start_date`, else creation date) or
  on/before its staff-set `locked_through`; a date change touching the locked
  zone is rejected. Enforced by `Entity.validate_writable_date` at the model
  layer (`Operation`, `Transaction`, `Adjustment`, `InvoiceItemAdjustment`,
  `InventoryMovementLine`, `ObligationSettlement`). Reversals are checked on
  their own (current) date — no blanket exemption.
- The stock-inclusive result is always computed on demand by the separate
  Current Profit & Loss report.

---
## 6. Reversal & transaction-type handling

| Report | Reversal policy |
|--------|-----------------|
| Fund balance (R1) | count originals + reversals (signed) — cross-period reversals land in the correct period |
| Payables / receivables (R2/R3) | `_tx_sum_excluding_reversed`: exclude reversal (mirror) rows; exclude originals reversed before `as_of`; include those reversed after `as_of` |
| P&L (R5) | transactions and movement lines include originals + reversals, negating reversal amounts; decrease adjustments are summed on the opposite side from increases (they are recorded reversed), and a reversal row is matched on the opposite side from its original (it swaps source/target), so a reversed write-off / sale / expense / decrease cancels its original in the same bucket; COGS and stock-consumed movement lines are signed originals +, reversals − |
| Biological & valuation changes (R15) | signed `BIRTH` / `DEATH` movement lines (originals +, reversals −, by line date); capital component from active (`operation.reversed_by IS NULL`) `ProductCapitalValuation` rows |
| Cash flow (R7) | payment types only; reversal rows count as cash movement with the original's type/amount |
| Balance sheet (R6) | built from the above per-component rules (as-of range end) |
| Inventory (R4/R12) | `active_movements`: exclude reversal lines and reversed originals; `ProductCapitalValuation` rows exclude those whose `operation.reversed_by` is set |
| Sold-animal profitability (R13) | active movement lines only (sale + consumption; reversal lines and reversed originals excluded); expenses are reversal-negated signed sums |

**Non-accounting types:** `BIRTH` / `DEATH` / `CAPITAL_GAIN` / `CAPITAL_LOSS` / `CONSUMPTION` have no ledger transaction rows — their value is carried by movement-based inventory (`stock.inventory_value`). Consumption movement lines feed R5 operating expenses at carried cost; birth/death/capital valuation movement and valuation rows feed R15; all of them feed `stock.inventory_value` and the R5b/R6 stock balances.

---

## 7. View / UI contract

| Concern | Behavior |
|---------|----------|
| Entity detail | `Current Fund Balance` card (balance + "View Payment Transactions") + `Financial Summary` card (balance → R9, payables → R10, receivables → R11, stock value → R12, projects only) |
| Payment transactions page | summary cards (current balance, total incoming, total outgoing, count) + paginated table with direction and running balance |
| Payables / receivables pages | summary (total increase, total decrease, current obligation) + paginated running-balance table |
| Currency | `settings.CURRENCY_SYMBOL` on every page |
| Navigation | entries for payment transactions, payables, receivables, stock (project), and Reports (hub + four statements) |
| Report hub | `reports/<int:entity_pk>/` — cards for the available statements (project: all four + Current Profit & Loss; person: Cash Flow + Equity) plus the operational pages |
| Basic Numbers page | `reports/<int:entity_pk>/basic-numbers/` — guidance block (prints; incl. "not profit" note + Current Profit & Loss link), then Total Sales / Total Purchases / Total Expenses (accrual net + **net** cash companion, preset-filtered operation/payment drill-down links; by-nature/by-category breakdowns below the cash line with subtotals and may-differ notes), Stock Consumed (informational, not in expenses), Inventory Value, Total Liabilities, Total Receivables, Cash Balance (balances labelled with the concrete as‑of date; balance drill‑downs pass `?as_of=` for a past range end) |
| Income Statement page | `reports/<int:entity_pk>/income-statement/` — multi-step Revenue → Cost of Goods Sold → Gross Profit → Operating Expenses (incl. Stock consumed) → Operating Profit → Other Adjustments → **Net Profit / (Loss) (accrual)**, memo stock-transfer section, human-readable type labels linking to the operations list (mapped operation types + same range), printed accrual/COGS/consumption footnote, and links to Biological & Valuation Changes and Current Profit & Loss (same range) |
| Biological & Valuation Changes page | `reports/<int:entity_pk>/biological-changes/` — Births, Deaths and Capital valuation change with operations-list drill-downs (same range), **Total biological & valuation changes**, printed note that these are not covered by the income statement and reconciliation links to Income Statement / Current Profit & Loss |
| Current Profit & Loss page | `reports/<int:entity_pk>/current-result/` — Net profit/(loss) (income statement), Biological & valuation changes (linked), stock value at range start/end (as-of snapshot links), informational stock change, **Current profit incl. unsold stock** = net income + biological changes, then the since-project-start result (opening stock shown; always to today), with `?start=`/`?end=` inputs (plus presets) |
| Sold-Animal Profitability page | `reports/<int:entity_pk>/sold-animal-profitability/` — consumed/expense pool (both cards linked in-scope), cost per animal present in scope, sold vs retained share, per-sale and per-animal primary and adjusted profit, printed allocation + revaluation-exclusion notes, with `?start=`/`?end=` inputs (plus presets) |
| Balance Sheet page | `reports/<int:entity_pk>/balance-sheet/` — concrete as-of note (start date ignored), Assets / Liabilities / Equity with as-of drill-downs, reconciliation footer, printed valuation footnote |
| Cash Flow page | `reports/<int:entity_pk>/cash-flow/` — beginning (linked `?end=<start−1>`), operating / financing / investing (section links carry the range), ending cash (linked `?end=<end>`), printed cash-basis footnote |
| Equity page | `reports/<int:entity_pk>/equity/` — opening, contributed/withdrawals or net-financing contributed capital + realized retained earnings (linked), **Other changes (balancing difference)** explained in a printed per-type footnote, closing (linked to Balance Sheet for projects) |
| Entity detail | "Financial Reports" button links to the hub |
| Drill-downs | line items link to payables / receivables / payment transactions / stock / operations (see §3.4–§3.7) |
| Print | statements hide navigation and controls under `@media print`; the report-header identification block (title, entity, period/as-of, lock date) **prints** with the statement |
| Future (Epic 7) | profit-distribution equity line items; dashboard; export (PDF/CSV) |

---

## 8. Branch catalog (all possible report branches)

**Common data rules:** payment vs issuance types · reversal-aware sums · non-accounting ops excluded · virtual entities excluded · project-only guards (P&L, balance sheet, inventory) · unbounded range bounds mean all time · entry-date floor/lock gates writes

**R1 Fund balance:** incoming payment txs minus outgoing payment txs · original + reversal counted · `payment_types()` only

**R2/R3 Payables/receivables:** four increase/decrease buckets (source/target) · reversal rows excluded · reversed-before-`as_of` excluded, reversed-after counted

**R5 P&L:** multi-step — revenue = sales/vendor revenue (target side) + increase adjustments − decrease adjustments · COGS = signed carried cost (`quantity × Product.unit_price`) of `SALE` seller dispatch movement lines in range (all stock natures) · gross profit = revenue − COGS · operating expenses = expense issuances/increases + bad-debt write-offs − expense decreases + consumed stock (signed `CONSUMPTION` movement value) · operating profit = gross profit − operating expenses · other adjustments = correction credit − correction debit · net = operating profit + other · stock transfers excluded (memo received/sent qty + value) · reversal-aware on transactions and movement lines · `[start, end]` date filter · project only · births/deaths/capital valuations excluded (flow via R15)

**R5b current result:** Income Statement net (R5) + Biological & Valuation Changes total (R15) · reflects unsold stock · `as_of` = range end or today · since-start variant uses all-time R5 + R15 · project only · stock start/end values shown as context and informational change

**R15 biological & valuation changes:** births = signed `BIRTH` movement qty × carried cost · deaths = signed `DEATH` movement qty × carried cost (negative effect) · capital valuation change = Σ `stock_capital` at end − at `start − 1 day` (new marks + proportional release on disposal) · total = births − deaths + capital change · reversal-aware on movement lines · project only

**R6 Balance sheet:** assets = cash + inventory + receivables (incl. loans/advances given) · liabilities = payables (incl. loans/advances received) · equity = assets − liabilities · full sheet implemented in `app_report.reporting.balance_sheet`; the earlier period-detail subset was removed with the period pages

**R7 Cash flow:** opening = `balance_at(start − 1 day)` · in/out = payment types · closing = `balance_at(end or today)` · operating/investing/financing split implemented in `app_report.reporting.cash_flow`

**R8 Equity:** person = balance (injections − withdrawals) · project = contributed capital + retained earnings (− distributions, future) · implemented in `app_report.reporting.equity`

**R9–R12 operational views:** running balance/obligation over all rows (correct across pages) · totals · 25-per-page pagination · 404 for missing entity · auth required

**R13 sold-animal profitability:** scope all-time or `[start, end]` · sold animal sale lines (active, project as seller) · revenue = adjusted sale unit price × heads · cost = carried unit price × heads · consumption pool = active consumption lines × carried cost · expense pool = reversal-aware expense transactions · population = heads present in scope · equal rate = pool ÷ population · sold share = rate × sold heads · adjusted = primary − sold share · retained share = pool − sold share · project only · zero population yields rate 0

**R14 basic numbers:** accrual flows (sales/purchases/expenses) = gross issuance + adjustment increases − adjustment decreases, reversal-aware signed sums in `[start, end]`, decreases summed on the reversed side · companion cash lines = **net** plain payment-type cash in range · informational stock-consumed line = active `CONSUMPTION` lines × carried cost in range (never added to expenses) · balances as of `end` = `inventory_value`, `payables_at`/`receivables_at` partitioned into components summing to the totals, `balance_at` · project only · drill-down links preset operation/payment filters to the same range · balance drill-downs pass `?as_of=<end>` for a past end (payables/receivables lists and the read-only stock snapshot bound to that date) · guidance states sales − purchases − expenses is not profit

---

## 9. Test coverage matrix

| Area | Test method / class | Branch(es) |
|------|---------------------|------------|
| Entity detail financial summary context | `test_views_get_entity_detail_view.py` (context exposes payables/receivables/stock_value/currency; payables from expense issuance; stock value from a ledger/movement) | R2, R3, R4, R12 |
| Payment-transactions page | `EntityTransactionsViewTests` (payment-only filter, directions, running balance/totals, entity scoping, 404, auth redirect, pagination) | R1, R9 |
| Payables page | `EntityPayablesViewTests` (issuance ↑ / payment ↓ running balance + totals; non-payable types excluded; 404; auth; pagination) | R2, R10 |
| Receivables page | `EntityReceivablesViewTests` (advance ↑ / repayment ↓; non-receivable excluded; 404; auth; pagination) | R3, R11 |
| Balance & inventory at a date | `apps/app_report/tests.py` (`BalanceSheetReportingTest`, `CashFlowReportingTest`) | R1, R4, R6 |
| Inventory value basis | `test_stock.py` (`inventory_value`, `movement_state`, capital gain/loss in value) | R4, R12 |
| P&L reversal invariance | consumption create/reverse tests (`test_consumption_*` — consumption does not change `profit_loss`) | R5 |
| P&L date-range scope | `apps/app_report/tests.py` (`test_date_range_bounds_are_inclusive`) | R5 |
| Sold-animal profitability | `SoldAnimalProfitabilityReportingTest` (equal-share pool incl. expenses, date-range scope, reversed sale/consumption/expense, zero population), `SoldAnimalProfitabilityViewTest` (render, default all-time, range scope, invalid range fallback, person 403, hub link, auth) | R13 |
| Basic numbers | `BasicNumbersReportingTest` (accrual gross/increase/decrease/net + cash companions incl. reversal netting, range-vs-balance dates, obligation components reconciling to model totals, inventory/purchases by nature, expenses by category, breakdown subtotals, consumption line separate from expenses incl. range/reversal scope), `BasicNumbersViewTest` (render + guidance incl. not-profit/consumption/as‑of labels, `?as_of=` balance drill-down links, consumption stock-history link, preset operation-filter link applied by the list view, payment-page date range, person 403, hub link, auth), `EntityPayablesViewTests`/`EntityReceivablesViewTests` (`?as_of=` snapshot incl. reversed-after-as‑of), `EntityTransactionsViewTests` (balance card as of `end`), stock-detail tests (`?as_of=` read-only snapshot, invalid/future fallback) | R14 |
| Six-report clarity audit (presentation) | `IncomeStatementViewTest::test_human_labels_and_drill_downs_apply_type_and_range` (human labels, mapped operation-type + range links, accrual labelling, biological link), `test_print_header_keeps_title_outside_no_print`, `BiologicalChangesViewTest` (render, drill-downs + range, person 403), `CurrentResultViewTest::test_range_shows_stock_bounds_with_as_of_links` (+ `CurrentResultReportingTest::test_inventory_bound_dates_are_reported`), `BalanceSheetViewTest::test_past_end_drill_downs_carry_as_of_date` (+ `test_balance_sheet_reports_its_as_of_date`), `CashFlowViewTest::test_beginning_and_ending_links_respect_range`, `EquityStatementViewTest::test_project_equity_explains_other_changes_and_links` / `test_person_equity_explains_other_changes_without_balance_sheet`, `SoldAnimalProfitabilityViewTest::test_cards_link_to_consumption_and_expenses_in_range` | R5, R5b, R6, R7, R8, R13, R15 |
| P&L decrease & reversal calculation | `IncomeStatementReportingTest::test_decreases_recorded_against_operation_direction` (decreases seeded with their recorded reversed directions; builder and `Entity.profit_loss` both assert the economic totals), `test_reversed_decrease_cancels_in_its_bucket`, `test_reversal_keeps_consistency_with_model` (also asserts net 0 after reversing a sale), `SoldAnimalProfitabilityReportingTest::test_expense_decrease_reduces_pool` | R5, R5b, R8, R13 |
