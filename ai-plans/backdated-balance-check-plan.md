# Backdated Balance Checks — Plan & Implementation

## Problem

Operations that validate the payer fund used `Entity.can_pay()`, which always
reads `Entity.balance` — the balance as of **today**. A backdated operation
was therefore validated against money that arrived later, and could be
wrongly blocked by outflows recorded after its own date.

Affected guards:

- `LinkedPaymentTransactionMixin.create_payment_transaction()` — cash
  withdrawal, purchase, sale, expense, loan (per-payment check).
- `InternalTransferOperation.clean_on_create()`.
- `WorkerAdvanceOperation.clean_on_create()`.
- `ProjectFundingOperation.clean_on_create()`.
- `ProjectRefundOperation.clean_on_create()`.

## Approach

1. `Entity.can_pay(amount, as_of=None)` — optional reference date; real
   internal funds are checked with `balance_at(as_of)`, defaulting to today
   when omitted. Inactive / virtual / external rules unchanged.
2. The shared payment guard passes the payment date (`as_of=date`) and reports
   `balance_at(date)` in the error. At creation that date is the operation
   date; later manual payments use the date entered on the payment form.
3. The four `clean_on_create()` proxies pass `as_of=self.date` and report the
   balance date in their error messages.
4. Metadata/date edits keep the existing policy of not re-running the
   create-time check.

## Implemented

- `apps/app_entity/models/__init__.py`: `can_pay()` gained `as_of`.
- `apps/app_base/mixins.py`: payment guard checks and reports the payment
  date.
- `apps/app_operation/models/proxies/op_internal_transfer.py`,
  `op_worker_advance.py`, `op_project_funding.py`, `op_project_refund.py`:
  create-time guards use the operation date.
- `apps/app_operation/tests/test_balance_check_dates.py`: new regression suite
  covering `can_pay` as-of semantics, backdated create-time guards (Internal
  Transfer, Cash Withdrawal) and a backdated manual Loan payment.
- Specs updated: `docs/entities/entity_1_lifecycle.md` and
  `docs/operations/op_2`–`op_10`.
- `CHANGES.md` entry; `VERSION` bumped to `1.25.2`.

## Verification

- `apps.app_operation.tests.operations.*` + `test_balance_check_dates` →
  575 tests OK.
- `apps.app_entity.tests` → 147 tests OK.
- `manage.py check` clean.
