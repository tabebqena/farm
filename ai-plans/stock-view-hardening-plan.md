# Stock view hardening — analysis + implementation

**Status:** implemented (2026-12-07). Scope: `StockDetailView`,
`StockHistoryView`, `QuickConsumeView` and the `app_inventory/stock.py` query
layer behind them.

## Findings (review)

### Correctness
1. `pending_items` was not owner-aware. An internal-client SALE records the
   seller dispatch (−) and buyer receipt (+) on the **same** invoice item; the
   two cancelled to `moved = 0` against `issued = -qty`, so a fully delivered
   sale reported a phantom outbound obligation on both sides. Every other
   owner-aware path (`build_movement_json`, `_validate_over_delivery`) already
   filtered by the inventory owner.
2. The live-stock table showed the nominal `Product.quantity` (never updated by
   movements) while the card showed the movement-derived quantity.
3. The `net_qty > 0` annotation had no `as_of` cutoff, so a future-dated
   outbound movement hid stock that is present today.
4. `capital_delta` ignored `as_of`, so `movement_state` / `inventory_value`
   included capital valuations recorded later — closed-period inventory values
   changed retroactively.

### Performance
- The page computed stock twice and both were N+1: `stock.portfolio()` cost
  ~3 queries per product (extra "reversed originals" list + lines + capital),
  and the template called `Product.status` / `current_value` /
  `is_physically_moved` per row (~7 queries/row).
- `pending_items` cost `1 + 3·items + lines` queries (per-item traversal,
  per-line product fetch).
- Cards were unpaginated (spec says paginated) and duplicated the table; the
  unused `prefetch_related("invoice_items__operation", "movement_lines")`
  fetched the whole history into memory.
- Stock history materialised every movement line and paginated in Python.

## Decisions
- **Single per-product display**: the card grid is the only representation and
  it is paginated server-side (the duplicate table + mobile list were removed).
- **One stock source of truth**: `stock.portfolio_queryset(entity, as_of)` is
  used for the page, cards, `portfolio()` and `inventory_value()`.
- **Inventory-side obligations**: `pending_items(entity)` reports only the side
  that physically owes/receives the goods; counterparties are excluded.
- **No new relationship fields**, so no schema/migration changes.

## Implemented
- `stock.py`
  - `_active_lines_filter()` / `active_lines_queryset()` — reversal exclusion
    as one join (`reversal_of__isnull` + `reversed_by__isnull`) instead of a
    second "reversed originals" query.
  - `_movement_sign_case()` — SQL twin of `movement_delta`
    (`operation.source == product.entity` for the SALE direction).
  - `_movement_qty_subquery` / `_capital_subquery` / `_annotated_products` /
    `portfolio_queryset` / `stock_value` — batched quantity + value, with no
    join fan-out (correlated subqueries).
  - `capital_delta(product, as_of)` filters valuations by date;
    `movement_state` passes `as_of` through.
  - `pending_items` — single annotated query, inventory-side `Q`, owner-aware
    moved quantity; `obligated_outbound_qty` wrapper for the warning.
  - Removed `portfolio_direction_q` and `_item_moved_qty` (dead after the
    rewrite).
- `views.py`
  - `StockDetailView` rebuilt on `portfolio_queryset` + server-side pagination;
    cards built from the page only.
  - `StockHistoryView` paginates the queryset, then classifies the page.
  - `QuickConsumeView` rejects NaN/Infinity and non-positive unit prices.
- `stock_detail.html` — single paginated card grid; actions moved into each
  card; distinct search/no-stock empty states.
- Docs/spec updated (`docs/features/stock.md` §2.1, §4, §5.4, §5.6, §6, §8,
  §9, §10), `CHANGES.md`, `VERSION` (1.35.0).

## Verification
- `apps.app_inventory`: 202 tests pass.
- Related suites (`apps.app_operation.tests.operations.inventory`,
  `apps.app_entity.tests`, `apps.app_operation.tests.period`): 300 pass.
- Full suite (`manage.py test apps farm --parallel=10`): 1969 pass.
- New tests pin: internal-sale and vendor-side obligations, capital as-of,
  movement-based page quantity, future-dated movements, search empty state,
  card/history pagination, non-finite/non-positive quick consume, and query
  ceilings (`CaptureQueriesContext` ≤ 20) for both stock pages.
