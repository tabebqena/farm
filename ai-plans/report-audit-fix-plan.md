# Six-report clarity audit & fixes — plan & implementation record

**Context:** the Basic Numbers revision (2.10.0) fixed presentation/date-parity
risks on that page only. The user then asked for the same audit over the other
six reports (basis labels, as-of dates, drill-down dates, print guidance).

## Audit findings (2026-12-18)

Builders' arithmetic was already spec-pinned and test-covered; the findings
were presentation-level:

- **Shared:** the whole report header was `no-print`, so printed statements
  had no title/entity/period on any of the seven pages.
- **Income Statement (High):** every line linked to the *bare* operations
  list (all types, all time); labels were raw enum keys (`sale_issuance`);
  "Net Profit/(Loss)" carried no realized/accrual qualifier.
- **Current P&L (High):** stock-change link opened *live* stock for past
  ranges; opening/closing stock values were computed but never displayed;
  the lifetime card ignored the selected range without saying so (and its
  opening stock was hidden).
- **Balance Sheet (High):** all four drill-downs bare (destinations silently
  switched to today for a past end — the pre-fix Basic Numbers bug); no
  as-of date on the sheet; the start date was silently ignored; no footnote.
- **Equity (High, labelling):** "Other changes" was an unexplained plug
  (projects: mainly inventory change; persons: loans/corrections); retained
  earnings was realized-only but unlabelled; project "capital contributed"
  is net financing cash (incl. loan repayments), not share capital; no links.
- **Cash Flow (Medium):** beginning-cash link bare; category rows unlinked;
  always-$0 Investing section unexplained; no cash-basis note.
- **Sold-Animal Profitability (Low):** "Cost per animal" is per animal
  *present*, not per sold; purchase cost excludes capital revaluations
  unlabelled; pool cards unlinked. (Cleanest of the six; footnotes printed.)

## Implemented (2.11.0) — "fix all"

- **Shared print header** (`_report_header.html`): identification block
  prints; only controls keep `no-print`. Affects all seven report pages.
- **Income Statement:** view builds display rows with human type labels and
  per-line operation-list URLs (tx→operation map `_TX_OPERATION_MAP` +
  same range); builder shape unchanged (pinned by other apps' tests).
  Total relabelled "(realized, accrual)"; footnote expanded.
- **Current P&L:** `current_result`/`lifetime_result` builders now also
  return `inventory_start_date`/`inventory_end_date`/`opening_date`;
  template shows opening/closing stock rows with `?as_of=` snapshot links
  and a lifetime opening row; footnote states lifetime always runs to today.
- **Balance Sheet:** builder returns `as_of`; sheet states "Position as of
  … — start date does not change this sheet"; view `_drill_down_links`
  passes `?as_of=` (payables/receivables/stock) and `?end=` (payments) for
  a past end; printed valuation footnote added.
- **Cash Flow:** `beginning_url` (`?end=<start−1>`), `ending_url`
  (`?end=<end>`) in view; section headings link with `range_query`;
  cash-basis/$0-Investing footnote added.
- **Equity:** "Other changes (balancing difference)"; project retained
  relabelled realized/income-statement and linked; contributed/withdrawal
  rows link to payments in range; closing links to Balance Sheet for
  projects only (persons get no link — the sheet is project-only);
  printed project/person footnotes explain the plug.
- **Sold-Animal:** "Cost per animal present in scope"; revaluation-exclusion
  note; consumption card → Stock History (outbound CONSUMPTION in scope),
  expenses card → operations `types=EXPENSE` in scope.
- **Docs/i18n:** spec §3.3–§3.8/§7/§9 updated; 15 new Arabic strings
  (`i18n_audit --strict` green; `.mo` recompiled with a throwaway Python
  msgfmt — no gettext binaries on this box — verified by loading lookups).

## Verification

- 10 new tests (income labels/links + print header, current-result stock
  bounds/as-of links + builder dates, balance-sheet as-of links + builder
  `as_of`, cash-flow beginning/ending links, equity explanations/links,
  sold-animal card links). Targeted coverage run: every new line in
  `reporting.py`/`views.py` executed (remaining misses are pre-existing
  branches covered elsewhere in the full suite).
- `manage.py test apps --parallel=10` → 2326 tests OK; `manage.py check`
  clean; `i18n_audit --strict` clean.
