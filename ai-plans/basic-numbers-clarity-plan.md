# Basic Numbers clarity revision — plan & implementation record

**Context:** audit of the Basic Numbers page (R14) found the formulas reconcile
(tests pin gross+inc−dec=nets, components sum to model totals), but several
presentation/drill-down paths invited misinterpretation:

1. Balance drill-downs (inventory, payables, receivables, cash balance)
   silently switched to *today* for a historical range end.
2. Purchases-by-nature / expenses-by-category breakdowns are different
   populations from the headline nets and were presented as if they summed
   to them, with the only caveat buried under the Cash card.
3. Accrual-vs-cash-vs-as-of basis was explained only in a `no-print` alert;
   "sales − purchases − expenses" reads as profit while purchases still in
   stock are counted as purchases and consumed stock appears nowhere.
4. "Received/Paid in cash" labels hid that the figures are *net* of
   paid-back/reversal rows.

**User decisions:** (1) add an informational consumption line; (2) historical
inventory drill-down → read-only as-of snapshot on the stock page; (3) cash
companions stay net-only, relabelled.

## Implemented (2.10.0)

Phase 1 — `apps/app_report`:
- `reporting.basic_numbers` gains `consumption` (reuses `_consumption_total`,
  R13 basis) and `by_nature_total` / `by_category_total` subtotals. Net
  expenses unchanged — consumption is never added to it.
- New "Stock Consumed" card (always shown, even at $0) linking to Stock
  History `direction=out&op_type=CONSUMPTION` in range.
- Guidance block now prints, gains the not-profit paragraph + Current
  Profit & Loss link (same range) and the moved drill-down-may-differ note.
- Balance cards label the concrete `statement.as_of`; flow cards show the
  selected period (`_report_period.html` snippet).
- Breakdowns relabelled with basis + subtotal + may-differ note, moved below
  the cash lines. Cash labels → "Net cash received/paid during the period".
- Drill-down links: cash balance carries the range; balance links pass
  `?as_of=<end>` when end is in the past.

Phase 2 — drill-down parity:
- `app_transaction`: `_build_obligation_transactions(as_of=...)` bounds rows
  to `date ≤ as_of`, reversed-after-as_of still counted (matches
  `payables_at`/`receivables_at`); payables/receivables views accept
  `?as_of=` (invalid/future → today), label cards "… as of <date>", tabs
  preserve it. Payment page balance card shows balance as of `end`.
- `app_inventory`: `StockDetailView` accepts `?as_of=` → read-only snapshot
  (banner, header "Stock as of …", footer write actions gated off, search
  form + template dropdowns preserve `as_of`; pagination already did via
  `{% querystring %}`).

Docs/i18n: `financial_reports.md` §3.9/§7/§8 + test matrix updated; Arabic
catalog gained the new strings plus four still-unpaid strings missed in
2.9.0 (`i18n_audit --strict` green). `.mo` recompiled (no local gettext
binaries — compiled with a throwaway Python msgfmt under `tmp/`, verified by
loading lookups).

## Verification

- New tests: consumption separation/range/reversal, breakdown subtotals,
  as-of drill-down links + labels, payment balance-as-of, obligation
  as-of incl. reversed-after, stock snapshot read-only + fallback.
- `manage.py test apps --parallel=10` → 2316 tests OK; `manage.py check`
  clean; `i18n_audit --strict` clean.
