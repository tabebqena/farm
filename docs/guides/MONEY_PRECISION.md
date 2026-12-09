# Money & quantity precision

Every monetary amount and every decimal quantity is stored with **four decimal
places**. The single source of truth is
[`apps/app_base/money.py`](../../apps/app_base/money.py):

| Constant | Value | Used by |
|---|---|---|
| `MONEY_PLACES` | `4` | every `amount` / `unit_price` column and form field |
| `QUANTITY_PLACES` | `4` | every decimal quantity column and form field |
| `MONEY_QUANTUM` | `0.0001` | `line_total()`, aggregate boundaries, display rounding |
| `QUANTITY_QUANTUM` | `0.0001` | quantity rounding |
| `DEFAULT_INVOICE_TOLERANCE` | `0.05` | invoice total gate (overridable, see below) |

`Product.quantity` stays an **integer** because it counts individually tracked
heads; only decimal quantities carry four places.

## Why uniform precision

The same value is copied between tables:

| Value | Duplicated in |
|---|---|
| Ledger amount | `Operation.amount` → `Transaction.amount` |
| Adjustment amount | `Adjustment.amount` → `Transaction.amount` |
| Price | `InvoiceItem.unit_price` → `Product.unit_price` |
| Price correction | `InvoiceItemAdjustmentLine.new_unit_price` → `InvoiceItem.unit_price` |
| Quantity | `InvoiceItem.quantity` → `InventoryMovementLine.quantity` |
| Carried value | `ProductCapitalValuation.amount` ↔ `StockLot.amount` |

A column with fewer decimals than its twin silently rounds the copied value.
When adding a new money or quantity field, **import the constants** rather than
writing `decimal_places=2` or `4` by hand, and add two to `max_digits` whenever
you add two decimals so the integer range is preserved.

## Rounding and invoices

- `line_total(quantity, unit_price)` = `quantity × unit_price`, rounded half-up
  to `MONEY_QUANTUM` (`apps/app_operation/amounts.py`). Line amounts are summed
  **after** rounding, so a long invoice cannot accumulate drift.
- The declared invoice total the operator types may differ from the summed line
  totals: the lines carry four decimals, a paper total is usually two. The gap
  is accepted up to `settings.INVOICE_ROUNDING_TOLERANCE` (default `0.05`,
  roughly ten lines of half-up drift). The invoice page shows the residual, so
  it is never hidden; anything larger is a data-entry error.
- `amount_paid <= total` and the World rule (`amount_paid == total` at
  creation) are unchanged and stay exact.

## Where rounding must happen

Storage is exact per column, but SQLite hands **aggregates** back as floats
(`Sum`, `Case`, `F()*F()`) with residue. Pass every aggregate through
`quantize_money()` / `quantize_quantity()` before comparing, saving or
displaying it, and give every SQL aggregate an explicit
`output_field=DecimalField(..., decimal_places=MONEY_PLACES)`:

```python
total = quantize_money(Transaction.objects.filter(...).aggregate(Sum("amount"))["total"])
```

## Display

`|money` (and `window.FarmMoney`) render **minimum 2, maximum 4** decimals with
trailing zeros trimmed: `1,234.50`, `16.385`, `0.0001`. The displayed lines
therefore still add up to the displayed total.

CSV exports use four fixed decimals (`1234.5000`) so an export never rounds a
stored amount.

## Database backend

PostgreSQL stores these columns as exact `numeric(…,4)`.

SQLite has no decimal type: the column is declared `decimal` (NUMERIC affinity)
and values are stored as IEEE-754 doubles (Django binds `Decimal` as text and
the adapter lets SQLite convert it). Django's reader re-quantizes each column to
its declared scale, so single reads are exact for values under ~10^11, and
`max_digits` is not enforced by the storage engine (only by `full_clean()`).
Prefer PostgreSQL for the ledger when the deployment is next migrated; the
application is written to round at every aggregate boundary so it behaves the
same on either backend.

## Migrating

Widening precision is a plain `AlterField` migration: existing two-decimal
values are preserved exactly (SQLite rebuilds the table; PostgreSQL issues
`ALTER COLUMN … TYPE numeric(…,4)`). No data migration is needed.

Because the schema changes, drop the cached test database once:

```bash
.venv/bin/python manage.py test --parallel=10
```

After that run, `--keepdb` works again.
