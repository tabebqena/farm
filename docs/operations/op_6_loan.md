# Loan — Operation Contract

**Epic:** 12.1 — Repayable Operations
**Type:** Multi-stage, repayable (`has_repayment=True`, `max_payment_transaction_count=-1`)
**Actions:** `create`, `pay`, `repay`, `write off (loan forgiveness)`, `reverse`
**Contract status:** v2 (widened) — all branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Loan** operation.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> Other operations follow the same structure — see [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md).

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.LOAN` (`"LOAN"`) | |
| Proxy class | `LoanOperation` | |
| URL slug | `"loan"` | |
| Label | `"Debt Issuance"` | |
| Theme | `danger` / `bi-box-arrow-up-right` (defaults, not overridden) | |
| Source role | `url` (must be a Person or Project) | |
| Destination role | `post` (must be a Person or Project) | |
| Registered in | `PROXY_MAP` | |

**Configuration flags**:

| Flag | Value | Meaning |
|------|-------|---------|
| `_issuance_transaction_type` | `LOAN_ISSUANCE` | issuance (memo) tx created on save |
| `_payment_transaction_type` | `LOAN_PAYMENT` | disbursement tx created via **pay** (not on save) |
| `_repayment_transaction_type` | `LOAN_REPAYMENT` | repayment tx created via **repay** |
| `is_repayable` | `True` | repayment action enabled |
| `_is_one_shot_operation` | `False` | multi-stage: no payment at save; standalone pay action |
| `can_pay` | `False` | `process_payment()` is a no-op; payments created standalone |
| `is_partially_payable` | `False` | settlement driven by remaining; not a one-shot equality |
| `max_payment_transaction_count` | `-1` | unlimited partial disbursements |
| `check_balance_on_payment` | `True` | each disbursement is balance-checked as of its payment date |
| `has_category` | `False` | no financial category |
| `has_repayment` / `repayment_label` | `True` / `"Loan Recovery"` | repay action present |
| Bad-debt write-off (forgiveness) | `RepayableWrittenOffMixin` | the recoverable remainder = disbursed − repaid − written off; see [`settlement.md`](../features/settlement.md) |
| `has_invoice` | `False` | no invoice items / no inventory movements |
| `is_adjustable` | `False` | no accounting adjustment action |

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy class + type-specific config + `clean_source`/`clean_destination`/`clean` | |
| Proxy registry / URL→class resolution | |
| Shared `Operation` engine (`clean`, `save`, `reverse`, `create`, `resolve_request`, period assignment, reversable tx types) | |
| Operation type enum | |

### 2.2 Core engine (mixins / base)

| Concern | Implementing code |
|---------|-------------------|
| Immutability of `source`/`destination`/`amount`/`period` | `ImmutableMixin` + `_immutable_fields` |
| Amount must be > 0 | `AmountCleanMixin` |
| Officer must be staff + active | `OfficerMixin` |
| Source fund exists + active | `SourceFundMixin` |
| Target fund exists + active | `TargetFundMixin` |
| Issuance tx creation on save | `LinkedIssuanceTransactionMixin` |
| Disbursement / settlement (`amount_settled`, balance check per payment) | `LinkedPaymentTransactionMixin` |
| Repayment (`amount_repayed`, cap by disbursed, over-repayment guard) | `LinkedRePaymentTransactionMixin` |
| Reversal mechanics (clone, `reversal_of`, implicit tx reversal, guards) | `ReversableModel` + `Operation.reverse()` |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| `Transaction` model + `create()` (entity-type + operation-type guards) + `reverse()` | |
| `LOAN_ISSUANCE` (creditor → debtor, non-cash) | |
| `LOAN_PAYMENT` (creditor → debtor, affects balance) | |
| `LOAN_REPAYMENT` (debtor → creditor, affects balance) | |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Balance derived from payment-type txs (`LOAN_PAYMENT`, `LOAN_REPAYMENT`) | `Entity.balance_at` |
| Real (non-virtual) funds balance-checked | `Entity.can_pay` |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (generic, URL source + secondary-entity destination picker) | `OperationCreateView` |
| POST parsing/validation | `OperationDataValidator` |
| Pay view (disbursement) | `record_transaction_payment` |
| Repay view | `record_transaction_repayment` |
| Reverse view (reason required) | `operation_reverse_view` |
| Detail view (transactions + outstanding balance + pay/repay/reverse buttons) | `operation_detail_view` |
| URL: `/<pk>/loan/create` | |
| URL: `payment/<pk>/create` | |
| URL: `repayment/<pk>/create` | |
| URL: `/<pk>/detail/` | |
| URL: `/<pk>/reverse/` | |
| Templates | |

### 2.6 Tests

| Concern | Test file |
|---------|-----------|
| Create branches (issuance, validation, immutability) | |
| Pay (disbursement) branches | |
| Repay branches | |
| Reverse branches | |
| Coverage manifest (executable branch registry) | |

---

## 3. Money flow & entities

- **Source (creditor / payer):** the **Person or Project** entity in the URL (`_source_role="url"`). Its fund is the payment source fund — the real payer for disbursements.
- **Destination (debtor / receiver):** a **Person or Project** entity (`_dest_role="post"` — secondary-entity picker, `get_related_entities`). Its fund is the payment target fund.
- **Transaction flow:**

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `LOAN_ISSUANCE` | `creditor.fund → debtor.fund` | none (issuance, non-cash memo) |
| 2 | `LOAN_PAYMENT` | `creditor.fund → debtor.fund` | ▼ creditor fund, ▲ debtor fund, ▲ creditor receivables, ▲ debtor payables |
| 3 | `LOAN_REPAYMENT` | `debtor.fund → creditor.fund` | ▲ creditor fund, ▼ debtor fund, ▼ creditor receivables, ▼ debtor payables |

- **Payment source fund:** `self.source` (creditor)
- **Payment target fund:** `self.destination` (debtor)
> **World / System exclusion.** The World and System entities can never be a side of a loan: both `clean_source()` and `clean_destination()` require Person or Project, and the transaction uses `not_virtual` for both sides.

---

## 4. Settlement model

### 4.1 Payment settlement (disbursements)

Derived from `LinkedPaymentTransactionMixin` using `LOAN_PAYMENT` only:

| Property | After create | After each pay | After full pay |
|----------|--------------|----------------|----------------|
| `amount_settled` | `0.00` | `∑ LOAN_PAYMENT` | `== amount` |
| `total_settlable_amount` | `== amount` | unchanged | unchanged |
| `amount_remaining_to_settle` | `== amount` | `amount − settled` | `0.00` |
| `is_fully_settled` | `False` | depends | `True` |

### 4.2 Repayment model

Derived from `LinkedRePaymentTransactionMixin` using `LOAN_REPAYMENT` only:

| Property | Formula / behavior | Defined in |
|----------|--------------------|-----------|
| `repayable_amount` | `min(total_repayable_amount, amount_settled)` — capped by the disbursed amount | |
| `amount_repayed` | net `LOAN_REPAYMENT` flow toward the creditor fund (reversals netted out) | |
| `amount_remaining_to_repay` | `repayable_amount − amount_repayed` | |
| `is_fully_repayed` | `amount_repayed >= repayable_amount` | |

**Key rule:** a loan with **no disbursement** is not repayable — `repayable_amount` is `0` because `amount_settled` is `0`. Repayments can never exceed the total disbursed (`∑ LOAN_PAYMENT`), even if the loan agreement (`amount`) is larger.

---

## 5. Actions

### 5.1 `create`

Entry points: model `LoanOperation.save()` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx only — no payment).

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source (creditor) is Person or Project | `source.is_person or source.is_project` | `ValidationError` | `"Loan source (creditor) must be a Person or Project entity."` | `clean_source` | `LoanCreateTest.test_source_can_be_person_or_project` · `test_source_vendor_person_is_still_a_valid_creditor` · `test_source_system_entity_raises_validation_error` · `test_source_world_entity_raises_validation_error` |
| VC2 | Destination (debtor) is Person or Project | `destination.is_person or destination.is_project` | `ValidationError` | `"Loan destination (debtor) must be a Person or Project entity."` | `clean_destination` | `LoanCreateTest.test_project_as_creditor_person_as_debtor` · `test_destination_world_entity_raises_validation_error` · `test_destination_system_entity_raises_validation_error` |
| VC3 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `LoanCreateTest.test_source_must_be_active` |
| VC4 | Destination entity active | `destination.active` | `ValidationError` | same as VC3 | `Operation.clean()` | `LoanCreateTest.test_destination_must_be_active` |
| VC5 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | `LoanCreateTest.test_source_fund_must_be_active` |
| VC6 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | merged with VC4 |
| VC7 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `LoanCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| VC8 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `LoanCreateTest.test_officer_user_must_be_staff` |
| VC9 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `LoanCreateTest.test_officer_must_be_active` |
| VC10 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC12 | Balance exempt at create | issuance is unguarded; balance check deferred to each disbursement | never fails at create | — | `check_balance_on_payment=True` (only at pay) | `LoanCreateTest.test_check_balance_on_payment_is_enabled` (guard deferred to pay) |
| VC13 | Tx entity-type contract | both sides non-virtual (Person or Project) | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by VC1/VC2 (model clean blocks first) |
| VC14 | Tx operation-type allowed | document is `LOAN` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by VC1/VC2 |
| VC15 | Source ≠ destination | `source_id != destination_id` | `ValidationError` | `"Loan source (creditor) and destination (debtor) must be different entities."` | `clean()` | `LoanCreateTest.test_source_and_destination_must_be_different` |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | Issuance tx created | 1 × `LOAN_ISSUANCE`, amount `== op.amount`, `creditor → debtor` (non-cash memo) | `LinkedIssuanceTransactionMixin.save()` | `LoanCreateTest.test_creates_issuance_transaction_on_save` |
| SC2 | Issuance direction | `source=creditor`, `target=debtor` | transaction creation | `LoanCreateTest.test_issuance_transaction_direction_is_creditor_to_debtor` |
| SC3 | Issuance amount equals op amount | `tx.amount == op.amount` | transaction creation | `LoanCreateTest.test_issuance_transaction_amount_matches_operation` |
| SC4 | No payment on save | multi-stage: only `LOAN_ISSUANCE` exists; disbursements happen later via **pay** | `_is_one_shot_operation=False` | `LoanCreateTest.test_creates_issuance_transaction_on_save` (asserts only `LOAN_ISSUANCE: 1`) |
| SC5 | No balance effect at create | issuance is a non-payment type; no fund/receivable/payable change | issuance_types (`LOAN_ISSUANCE`) | module contract |
| SC6 | Not repayable before disbursement | `amount_remaining_to_repay == 0` with no `LOAN_PAYMENT` | `repayable_amount` cap | `LoanCreateTest.test_amount_remaining_to_repay_is_zero_without_disbursement` |
| SC7 | `creditor`/`debtor` aliases | `creditor == source`, `debtor == destination` | | `LoanCreateTest.test_creditor_property` · `test_debtor_property` |
| SC8 | Person or Project allowed on either side | any combination of Person/Project accepted | `clean_source`/`clean_destination` | `LoanCreateTest.test_source_can_be_person_or_project` · `test_project_as_creditor_person_as_debtor` |

### 5.2 `pay` (disbursement)

Entry point: model `op.create_payment_transaction(amount, officer, date)` or view `record_transaction_payment` (`POST payment/<pk>/create`).

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VP1 | Balance enforced per disbursement | `payment_source_fund.can_pay(amount, as_of=payment_date)` | `ValidationError` | `"Insufficient funds: fund balance (%(balance)s) is less than the payment amount (%(amount)s) as of %(date)s."` | `create_payment_transaction()` | config `LoanCreateTest.test_check_balance_on_payment_is_enabled`; guard shared with payable ops (`ExpensePaymentTest.test_payment_blocked_when_project_fund_has_insufficient_balance`) · `test_balance_check_dates.BackdatedPaymentBalanceCheckTest.test_manual_payment_guard_uses_payment_date` |
| VP2 | Amount > 0 | `amount > 0` | `ValidationError` | `"The amount should be more than 0"` | `validate_settlement_amount` | shared engine (`LoanDisbursementTest` positive-path) |
| VP3 | Amount ≤ remaining | `amount <= amount_remaining_to_settle` | `ValidationError` | `"The paid amount %(amount)s exceeds the remaining: %(remaining)s"` | `validate_settlement_amount` | over-payment guard (shared engine — `ExpensePaymentTest.test_payment_exceeding_operation_amount_raises_validation_error`) |
| VP4 | Partial disbursements allowed | unlimited (`max_payment_transaction_count=-1`) | never fails | — | | `LoanDisbursementTest.test_multiple_payment_disbursements_allowed` |
| VP5 | Payment date writable for both funds | `date` on/after both funds' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `create_payment_transaction()` + `Transaction.clean` | `DownstreamEntryDateGuardTest.test_payment_rejected_in_locked_zone` |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SP1 | `LOAN_PAYMENT` created | `creditor.fund → debtor.fund`, type `LOAN_PAYMENT` | `create_payment_transaction()` | `LoanDisbursementTest.test_payment_creates_loan_payment_transaction` |
| SP2 | Payment direction | `source=creditor`, `target=debtor` | payment source/target funds | `LoanDisbursementTest.test_payment_transaction_direction_is_creditor_to_debtor` |
| SP3 | Creditor fund ▼ amount | `creditor.balance` decreases by `amount` | `Entity.balance_at` | `LoanDisbursementTest.test_creditor_fund_decreases_after_payment` |
| SP4 | Debtor fund ▲ amount | `debtor.balance` increases by `amount` | `Entity.balance_at` | `LoanDisbursementTest.test_debtor_fund_increases_after_payment` |
| SP5 | Debtor payables ▲ | `debtor.payables` increases by `amount` | payables derivation | `LoanDisbursementTest.test_payment_increases_debtor_payables` |
| SP6 | Creditor receivables ▲ | `creditor.receivables` increases by `amount` | receivables derivation | `LoanDisbursementTest.test_payment_increases_creditor_receivables` |
| SP7 | Other obligation buckets zero | creditor payables & debtor receivables stay `0` | obligation derivation | `LoanDisbursementTest.test_payment_leaves_other_obligation_buckets_zero` |
| SP8 | `amount_settled` ↑ | settlement grows by the disbursed amount | `amount_settled` | implied by SP3/SP4 |

### 5.3 `repay`

Entry point: model `op.create_repayment_transaction(amount, officer, date)` or view `record_transaction_repayment` (`POST repayment/<pk>/create`).

#### 5.3.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VRp1 | Amount > 0 | `amount > 0` | `ValidationError` | `"The amount should be more than 0"` | `validate_repayement_amount` | `LoanRepaymentTest.test_zero_repayment_raises_validation_error` |
| VRp2 | Amount ≤ remaining | `amount <= amount_remaining_to_repay` | `ValidationError` | `"The paid amount %(amount)s exceeds the remaining: %(remaining)s"` | `validate_repayement_amount` | `LoanRepaymentTest.test_repayment_exceeding_remaining_balance_raises_validation_error` · `test_partial_repayment_then_over_repayment_raises_validation_error` |
| VRp3 | Capped by disbursed amount | `amount <= repayable_amount == min(total, amount_settled)` | `ValidationError` | same as VRp2 | `repayable_amount` | `LoanRepaymentTest.test_repayment_blocked_when_no_disbursement` · `test_amount_remaining_to_repay_reflects_disbursed_cap` · `test_repayment_cannot_exceed_total_disbursed` |
| VRp4 | Repayment date writable for both funds | `date` on/after both funds' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `create_repayment_transaction()` + `Transaction.clean` | `DownstreamEntryDateGuardTest.test_repayment_rejected_in_locked_zone` |

#### 5.3.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SRp1 | `LOAN_REPAYMENT` created | `debtor.fund → creditor.fund`, type `LOAN_REPAYMENT` | `create_repayment_transaction()` | `LoanRepaymentTest.test_repayment_creates_loan_repayment_transaction` |
| SRp2 | Repayment direction | `source=debtor`, `target=creditor` | repayment source/target funds | `LoanRepaymentTest.test_repayment_transaction_direction_is_debtor_to_creditor` |
| SRp3 | Debtor fund ▼ amount | `debtor.balance` decreases by `amount` | `Entity.balance_at` | `LoanRepaymentTest.test_debtor_fund_decreases_after_repayment` |
| SRp4 | Creditor fund ▲ amount | `creditor.balance` increases by `amount` | `Entity.balance_at` | `LoanRepaymentTest.test_creditor_fund_increases_after_repayment` |
| SRp5 | Debtor payables ▼ | `debtor.payables` decreases by `amount` | payables derivation | `LoanRepaymentTest.test_repayment_decreases_debtor_payables` |
| SRp6 | Creditor receivables ▼ | `creditor.receivables` decreases by `amount` | receivables derivation | `LoanRepaymentTest.test_repayment_decreases_creditor_receivables` |
| SRp7 | `amount_remaining_to_repay` ▼ | remaining decreases by `amount` | `amount_remaining_to_repay` | `LoanRepaymentTest.test_amount_remaining_to_repay_decreases_after_repayment` |
| SRp8 | Multiple repayments accumulate | remaining sums all active repayments | `amount_repayed` | `LoanRepaymentTest.test_multiple_repayments_accumulate` |
| SRp9 | Full repayment → `is_fully_repayed` | `amount_repayed == repayable_amount`, remaining `0` | `is_fully_repayed` | `LoanRepaymentTest.test_full_repayment_marks_as_fully_repayed` |
| SRp10 | Differential invariant (repay + reverse) | repay then reverse the repayment returns to the advance-only state | whole engine | `LoanRepaymentTest.test_repay_then_reverse_repayment_returns_to_advance_state` |

### 5.4 Individual transaction reversal (pay / repay)

The **operation-level** reverse is distinct from reversing an individual `LOAN_PAYMENT` or `LOAN_REPAYMENT` transaction.

| # | Branch | Behavior | Enforced by | Pinned by test |
|---|--------|----------|-------------|----------------|
| TR1 | Repayment tx reversed | `amount_repayed` ↓, `is_fully_repayed` unset, `amount_remaining_to_repay` restored; debtor ▲, creditor ▼; debtor payables ▲, creditor receivables ▲ | `Transaction.reverse()` | `LoanRepaymentTest.test_full_repayment_reversed_restores_remaining_balance` · `test_partial_repayment_reversed_restores_remaining_balance` · `test_only_reversed_repayment_is_net_out` |
| TR2 | Payment tx reversed | returns balance to creditor, decreases debtor; debtor payables ▼, creditor receivables ▼ | `Transaction.reverse()` | engine-level (shared) |
| TR3 | Asymmetric reversal allowed | reversing more payment txs than repayments is allowed — can introduce inconsistency (negative receivables/payables are permitted) | engine-level | documented behavior · **known modeling anomaly** — a negative payable is really the counterparty's receivable; tracked for the obligation-bucket cleanup |

### 5.5 `reverse` (operation level)

Entry point: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.5.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `LoanReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `LoanReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No non-reversed disbursements | no active `LOAN_PAYMENT` tx | `ValidationError` | `"You can't reverse this object as it has non-reversed transactions…"` | `ReversableModel._requires_transaction_reversal` + `_reversable_transaction_types` | `LoanReversalTest.test_reversal_blocked_when_payment_disbursement_exists` · `test_reversal_still_blocked_after_repayment_reversed` (repayment reversed, disbursement still active → VR3) |
| VR4 | No outstanding repayments | no active `LOAN_REPAYMENT` tx | `ValidationError` | same as VR3 | `_requires_transaction_reversal()` | `LoanReversalTest.test_reversal_blocked_when_repayment_exists` |
| VR5 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.5.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `LoanReversalTest.test_reverse_creates_reversal_operation` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `LoanReversalTest.test_reverse_marks_original_as_reversed` |
| SR3 | Reversal is a reversal, not reversed | `reversal.is_reversal`, `not reversal.is_reversed` | `ReversableModel` | `LoanReversalTest.test_reversal_is_reversal` |
| SR4 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `LoanReversalTest.test_reverse_inherits_amount_source_destination` |
| SR5 | Counter-tx for issuance only | 1 × reversed `LOAN_ISSUANCE`; payments/repayments must be cleared manually | `_implicit_reversable_transaction_types` | `LoanReversalTest.test_reverse_creates_counter_issuance_transaction` |
| SR6 | Counter-tx flips funds | `counter.source = original.target`, `counter.target = original.source`, same amount | `Transaction.reverse()` | `LoanReversalTest.test_reverse_counter_transaction_flips_funds` |
| SR7 | Obligations remain zero | issuance reversal creates no payables/receivables | obligation derivation | `LoanReversalTest.test_reverse_issuance_leaves_obligations_zero` |
| SR8 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger) | whole engine | `LoanReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.6 Immutability

`source`, `destination`, `amount` (and `period`) **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`.

| Branch | Enforced by | Pinned by test |
|--------|-------------|----------------|
| `source` changed after save | `ImmutableMixin.save()` | `LoanCreateTest.test_source_is_immutable` |
| `destination` changed after save | `ImmutableMixin.save()` | `LoanCreateTest.test_destination_is_immutable` |
| `amount` changed after save | `ImmutableMixin.save()` | `LoanCreateTest.test_amount_is_immutable` |

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **source creditor** (`_source_role = "url"`) — `Operation.url_entity`.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- **Pay and repay** transactions are also rejected if dated before either fund's start date or inside its books-lock zone (VP5, VRp4).
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- Both sides must be **non-virtual** Person or Project entities — enforced at model (VC1/VC2/VC15) and transaction (VC13 `not_virtual` on both sides) layers. **World and System can never participate** in a loan.
- `creditor.balance` / `debtor.balance` are derived exclusively from **payment-type** transactions (`LOAN_PAYMENT`, `LOAN_REPAYMENT`); the issuance tx (`LOAN_ISSUANCE`) never moves a balance.
- **Disbursement (`LOAN_PAYMENT`)** increases debtor payables and creditor receivables; **repayment (`LOAN_REPAYMENT`)** decreases them. The issuance itself creates no obligations.
- The creditor is a real payer, so each disbursement is **balance-checked** at its payment date (VP1); the loan issuance itself is deliberately unguarded (VC12).

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `POST/GET /<entity_pk>/loan/create` → `OperationCreateView` |
| Source selection | locked to the URL entity — the **creditor** (`_source_role="url"`) |
| Destination selection | secondary-entity picker (`_dest_role="post"`) — Person/Project list excluding the URL entity, via `get_related_entities` |
| Category | hidden (no category) |
| Amount | raw `amount` POST field (`_compute_amount`); validated > 0 at model |
| POST parsing | `OperationDataValidator` — date format, description, category (n/a) |
| List entry | "Debt Issuance" link |
| Detail | `operation_detail_view` — shows issuance + disbursements + repayments, outstanding balance to pay and to repay, over-repayment indicator, Record Payment / Record Repayment / Reverse buttons |
| Pay | `payment/<pk>/create` → `record_transaction_payment` — `PaymentForm`, balance enforced (VP1), shows `amount_remaining_to_settle` |
| Repay | `repayment/<pk>/create` → `record_transaction_repayment` — `PaymentForm`, `can_repay` guard, shows `amount_remaining_to_repay`, blocks over-repayment |
| Reverse | `/<pk>/reverse/` → `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source person| project · VC2 dest person |project · VC3 source active · VC4 dest active · VC5 source fund active · VC6 target fund active · VC7 amount>0 · VC8 officer staff · VC9 officer active · VC12 balance exempt at create · VC13 tx entity-type (non-virtual both) · VC14 tx op-type (Loan) · VC15 source≠dest

**create — effects:** SC1 issuance tx · SC2 direction creditor→debtor · SC3 amount matches · SC4 no payment at save · SC5 no balance effect · SC6 not repayable pre-disbursement · SC7 creditor/debtor aliases · SC8 person|project either side

**pay — validation:** VP1 balance per disbursement · VP2 amount>0 · VP3 amount≤remaining · VP4 partial allowed · VP5 writable entry date

**pay — effects:** SP1 `LOAN_PAYMENT` created · SP2 direction creditor→debtor · SP3 creditor ▼ · SP4 debtor ▲ · SP5 debtor payables ▲ · SP6 creditor receivables ▲ · SP7 other buckets zero · SP8 amount_settled ↑

**repay — validation:** VRp1 amount>0 · VRp2 amount≤remaining · VRp3 capped by disbursed · VRp4 writable entry date

**repay — effects:** SRp1 `LOAN_REPAYMENT` created · SRp2 direction debtor→creditor · SRp3 debtor ▼ · SRp4 creditor ▲ · SRp5 debtor payables ▼ · SRp6 creditor receivables ▼ · SRp7 remaining ▼ · SRp8 multiple accumulate · SRp9 full → fully repayed · SRp10 differential invariant

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no disbursements · VR4 no outstanding repayments · VR5 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 is reversal · SR4 identity copied · SR5 issuance counter-tx only · SR6 funds flipped · SR7 obligations zero · SR8 differential invariant

**tx reversal / immutability:** TR1 repayment reversed → repaid state restored · TR2 payment reversed · TR3 asymmetric reversal allowed · IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| Issuance tx | `LoanCreateTest.test_creates_issuance_transaction_on_save` | SC1, SC4 |
| Issuance direction | `LoanCreateTest.test_issuance_transaction_direction_is_creditor_to_debtor` | SC2 |
| Issuance amount | `LoanCreateTest.test_issuance_transaction_amount_matches_operation` | SC3 |
| Repay cap pre-disbursement | `LoanCreateTest.test_amount_remaining_to_repay_is_zero_without_disbursement` | SC6, VC12 |
| Aliases | `LoanCreateTest.test_creditor_property` · `test_debtor_property` | SC7 |
| Side combinations | `LoanCreateTest.test_source_can_be_person_or_project` · `test_project_as_creditor_person_as_debtor` | SC8 |
| Active entities | `LoanCreateTest.test_source_must_be_active` · `test_source_fund_must_be_active` · `test_destination_must_be_active` | VC3–VC6 |
| Side type exclusion | `LoanCreateTest.test_source_system_entity_raises_validation_error` · `test_source_world_entity_raises_validation_error` · `test_destination_world_entity_raises_validation_error` · `test_destination_system_entity_raises_validation_error` | VC1, VC2 |
| Distinctness | `LoanCreateTest.test_source_and_destination_must_be_different` | VC15 |
| Amount | `LoanCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` | VC7 |
| Officer | `LoanCreateTest.test_officer_user_must_be_staff` · `test_officer_must_be_active` | VC8, VC9 |
| Immutability | `LoanCreateTest.test_source_is_immutable` · `test_destination_is_immutable` · `test_amount_is_immutable` | IM1–IM3 |
| Balance check flag | `LoanCreateTest.test_check_balance_on_payment_is_enabled` | VC12, VP1 |
| Payment tx | `LoanDisbursementTest.test_payment_creates_loan_payment_transaction` | SP1 |
| Payment direction | `LoanDisbursementTest.test_payment_transaction_direction_is_creditor_to_debtor` | SP2 |
| Creditor ▼ | `LoanDisbursementTest.test_creditor_fund_decreases_after_payment` | SP3 |
| Debtor ▲ | `LoanDisbursementTest.test_debtor_fund_increases_after_payment` | SP4 |
| Multiple disbursements | `LoanDisbursementTest.test_multiple_payment_disbursements_allowed` | VP4 |
| Payables ▲ | `LoanDisbursementTest.test_payment_increases_debtor_payables` | SP5 |
| Receivables ▲ | `LoanDisbursementTest.test_payment_increases_creditor_receivables` | SP6 |
| Other buckets zero | `LoanDisbursementTest.test_payment_leaves_other_obligation_buckets_zero` | SP7 |
| Repayment tx | `LoanRepaymentTest.test_repayment_creates_loan_repayment_transaction` | SRp1 |
| Repayment direction | `LoanRepaymentTest.test_repayment_transaction_direction_is_debtor_to_creditor` | SRp2 |
| Remaining ▼ | `LoanRepaymentTest.test_amount_remaining_to_repay_decreases_after_repayment` | SRp7 |
| Multiple repayments | `LoanRepaymentTest.test_multiple_repayments_accumulate` | SRp8 |
| Full repayment | `LoanRepaymentTest.test_full_repayment_marks_as_fully_repayed` | SRp9 |
| Debtor ▼ | `LoanRepaymentTest.test_debtor_fund_decreases_after_repayment` | SRp3 |
| Creditor ▲ | `LoanRepaymentTest.test_creditor_fund_increases_after_repayment` | SRp4 |
| Payables ▼ | `LoanRepaymentTest.test_repayment_decreases_debtor_payables` | SRp5 |
| Receivables ▼ | `LoanRepaymentTest.test_repayment_decreases_creditor_receivables` | SRp6 |
| No-disbursement block | `LoanRepaymentTest.test_repayment_blocked_when_no_disbursement` | VRp3, SC6 |
| Disbursed cap | `LoanRepaymentTest.test_amount_remaining_to_repay_reflects_disbursed_cap` · `test_repayment_cannot_exceed_total_disbursed` | VRp3 |
| Over-repayment | `LoanRepaymentTest.test_repayment_exceeding_remaining_balance_raises_validation_error` · `test_partial_repayment_then_over_repayment_raises_validation_error` · `test_zero_repayment_raises_validation_error` | VRp2, VRp1 |
| Repay differential | `LoanRepaymentTest.test_repay_then_reverse_repayment_returns_to_advance_state` | SRp10, TR1 |
| Repayment reversal restores state | `LoanRepaymentTest.test_full_repayment_reversed_restores_remaining_balance` · `test_partial_repayment_reversed_restores_remaining_balance` · `test_only_reversed_repayment_is_net_out` | TR1 |
| Reverse happy path | `LoanReversalTest.test_reverse_creates_reversal_operation` · `test_reverse_marks_original_as_reversed` · `test_reversal_is_reversal` · `test_reverse_inherits_amount_source_destination` | SR1–SR4 |
| Counter-tx | `LoanReversalTest.test_reverse_creates_counter_issuance_transaction` · `test_reverse_counter_transaction_flips_funds` | SR5, SR6 |
| Obligations zero | `LoanReversalTest.test_reverse_issuance_leaves_obligations_zero` | SR7 |
| Reverse differential | `LoanReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR8 |
| Reverse blocked by disbursement | `LoanReversalTest.test_reversal_blocked_when_payment_disbursement_exists` | VR3 |
| Reverse blocked by repayment | `LoanReversalTest.test_reversal_blocked_when_repayment_exists` · `test_reversal_still_blocked_after_repayment_reversed` | VR4 |
| Reverse constraints | `LoanReversalTest.test_cannot_reverse_already_reversed_operation` · `test_cannot_reverse_a_reversal` | VR1, VR2 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** source **Creditor** and destination **Debtor** (both must be Person or Project; World/System are rejected by validation).

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Creditor (source) | — | — | — | — | `LOAN_ISSUANCE` (non-cash memo, creditor → debtor) |
| `create` | Debtor (destination) | — | — | — | — | same issuance |
| `pay` (disbursement) | Creditor | ▼ paid amount | — | ▲ paid amount | — | `LOAN_PAYMENT` (cash, creditor → debtor) |
| `pay` (disbursement) | Debtor | ▲ paid amount | ▲ paid amount | — | — | same payment |
| `repay` | Debtor | ▼ repaid amount | ▼ repaid amount | — | — | `LOAN_REPAYMENT` (cash, debtor → creditor) |
| `repay` | Creditor | ▲ repaid amount | — | ▼ repaid amount | — | same repayment |
| `payment-reverse` (individual `LOAN_PAYMENT`) | Creditor | restored | — | restored | — | counter-`LOAN_PAYMENT` |
| `payment-reverse` (individual `LOAN_PAYMENT`) | Debtor | restored | restored | — | — | same counter-tx |
| `repayment-reverse` (individual `LOAN_REPAYMENT`) | Debtor | restored | restored | — | — | counter-`LOAN_REPAYMENT` |
| `repayment-reverse` (individual `LOAN_REPAYMENT`) | Creditor | restored | — | restored | — | same counter-tx |
| `write-off` (loan forgiveness) | Creditor | — | — | ▼ write-off amount | — | `LOAN_BAD_DEBT_WRITE_OFF` (non-cash, creditor → debtor) via `ObligationSettlement` |
| `write-off` (loan forgiveness) | Debtor | — | ▼ write-off amount | — | — | same write-off tx |
| `write-off-reverse` | Creditor | — | — | restored | — | counter-`LOAN_BAD_DEBT_WRITE_OFF` |
| `write-off-reverse` | Debtor | — | restored | — | — | same counter-tx |
| `reverse` (operation level) | Creditor | — | — | — | — | counter-`LOAN_ISSUANCE` only; blocked while any active payment, repayment, or write-off exists |
| `reverse` (operation level) | Debtor | — | — | — | — | same counter-tx |

Individual `LOAN_PAYMENT` / `LOAN_REPAYMENT` reversals are allowed; operation-level reversal only reverses the non-cash issuance, so it has no cash, obligation, or stock effect.

---

## 11. Repayment operations (2.28.0)

- Each repayment creates a linked `LoanRepaymentOperation` (`OperationType.LOAN_REPAYMENT`, `parent_operation` = the loan) with debtor → creditor direction.
- The repayment operation writes a non-cash `LOAN_REPAYMENT_ISSUANCE` and the cash `LOAN_REPAYMENT` payment on its own date, so the repayment shows in the operation list and end-of-day balance timeline.
- `LoanOperation.amount_repayed`, `amount_remaining_to_repay`, `is_fully_repayed`, write-off remainder and reversal guards derive from active child repayment operations.
- Reversing the repayment operation reverses both rows on the repayment date and restores the parent remaining amount; reversing the parent stays blocked while active repayments exist.
- Reversals always use the original date; no user-selected reversal date, and locked periods block reversal.
- Legacy direct repayment transactions are migrated with `manage.py migrate_repayment_operations` (dry-run default).
