# Worker Advance — Operation Contract

**Epic:** 12.2 — Repayable Operations
**Type:** One-shot, repayable (`has_repayment=True`, `max_payment_transaction_count=1`)
**Actions:** `create`, `repay`, `write off (bad debt)`, `reverse`
**Contract status:** v2 (widened) — all branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Worker Advance** operation.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> Other operations follow the same structure — see [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md).

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.WORKER_ADVANCE` (`"WORKER_ADVANCE"`) | |
| Proxy class | `WorkerAdvanceOperation` | |
| URL slug | `"worker-advance"` | |
| Label | `"Worker Advance Issuance"` | |
| Theme | `danger` / `bi-box-arrow-up-right` (defaults, not overridden) | |
| Source role | `url` (must be a Project) | |
| Destination role | `post` (must be an active Worker) | |
| Registered in | `PROXY_MAP` | |

**Configuration flags**:

| Flag | Value | Meaning |
|------|-------|---------|
| `_issuance_transaction_type` | `WORKER_ADVANCE_ISSUANCE` | issuance (memo) tx created on save |
| `_payment_transaction_type` | `WORKER_ADVANCE_PAYMENT` | payment (cash-out) tx created on save (one-shot) |
| `_repayment_transaction_type` | `WORKER_ADVANCE_REPAYMENT` | repayment tx created via **repay** |
| `is_repayable` | `True` | repayment action enabled |
| `_is_one_shot_operation` | `True` | payment fires at save; no standalone pay action |
| `can_pay` | `False` | `process_payment()` is a no-op |
| `is_partially_payable` | `False` | payment must equal amount (one-shot) |
| `max_payment_transaction_count` | `1` | exactly one payment tx ever |
| `check_balance_on_payment` | `False` | balance enforced in proxy `clean_on_create()` at create, not per payment (metadata/date edits do not re-check it) |
| `has_category` | `False` | no financial category |
| `has_repayment` / `repayment_label` | `True` / `"Advance Repayment"` | repay action present |
| Bad-debt write-off | `RepayableWrittenOffMixin` (shared with Loan) | the recoverable remainder = disbursed − repaid − written off; see [`settlement.md`](../features/settlement.md) |
| `has_invoice` | `False` | no invoice items / no inventory movements |
| `creates_assets` | `False` | no asset creation |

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
| One-shot payment tx creation + settlement (`amount_settled`) | `LinkedPaymentTransactionMixin` |
| Repayment (`amount_repayed`, cap by settled, over-repayment guard) | `LinkedRePaymentTransactionMixin` |
| Reversal mechanics (clone, `reversal_of`, implicit tx reversal, guards) | `ReversableModel` + `Operation.reverse()` |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| `Transaction` model + `create()` (entity-type + operation-type guards) + `reverse()` | |
| `WORKER_ADVANCE_ISSUANCE` (project → worker, non-cash) | |
| `WORKER_ADVANCE_PAYMENT` (project → worker, affects balance) | |
| `WORKER_ADVANCE_REPAYMENT` (worker → project, affects balance) | |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Balance derived from payment-type txs (`WORKER_ADVANCE_PAYMENT`, `WORKER_ADVANCE_REPAYMENT`) | `Entity.balance_at` |
| Payables / receivables derivation | `Entity.payables_at`, `Entity.receivables_at` |
| Real (non-virtual) funds balance-checked | `Entity.can_pay` |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (generic, URL source + secondary-entity destination picker) | `OperationCreateView` |
| POST parsing/validation | `OperationDataValidator` |
| Repay view | `record_transaction_repayment` |
| Reverse view (reason required) | `operation_reverse_view` |
| Detail view (aggregate amount + outstanding balance + repay/reverse buttons; per-transaction list hidden — one-shot) | `operation_detail_view` |
| URL: `/<pk>/worker-advance/create` | |
| URL: `repayment/<pk>/create` | |
| URL: `/<pk>/detail/` | |
| URL: `/<pk>/reverse/` | |
| Templates | |

### 2.6 Tests

| Concern | Test file |
|---------|-----------|
| Create branches (one-shot pair, validation, immutability) | |
| Repay branches | |
| Reverse branches | |
| Coverage manifest (executable branch registry) | |

---

## 3. Money flow & entities

- **Source (project / payer):** the **Project** entity in the URL (`_source_role="url"`). Its fund is the payment source fund — a **real, balance-checked** fund (VC11) against the balance on the **operation date**.
- **Destination (worker / receiver):** a **Person** (`is_person=True`) that is an **active `WORKER` stakeholder** of the source project, selected via the POST secondary-entity field (`_dest_role="post"`, `get_related_entities`). Its fund is the payment target fund.
- **Transaction flow:**

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `WORKER_ADVANCE_ISSUANCE` | `project.fund → worker.fund` | none (issuance, non-cash memo) |
| 2 | `WORKER_ADVANCE_PAYMENT` | `project.fund → worker.fund` | ▼ project fund, ▲ worker fund, ▲ project receivables, ▲ worker payables |
| 3 | `WORKER_ADVANCE_REPAYMENT` | `worker.fund → project.fund` | ▲ project fund, ▼ worker fund, ▼ project receivables, ▼ worker payables |

- **Payment source fund:** `self.source` (project)
- **Payment target fund:** `self.destination` (worker)
---

## 4. Settlement model

### 4.1 Payment settlement (one-shot at create)

Derived from `LinkedPaymentTransactionMixin` using `WORKER_ADVANCE_PAYMENT` only:

| Property | After create | After reverse |
|----------|--------------|---------------|
| `amount_settled` | `== amount` | `0.00` |
| `total_settlable_amount` (`effective_amount`) | `== amount` | unchanged |
| `amount_remaining_to_settle` | `0.00` | `== amount` |
| `is_fully_settled` | `True` | `False` |

Because the operation is **one-shot**, the payment fires on save — settlement is **immediate at create** (unlike the multi-stage Loan, there is no separate pay step).

### 4.2 Repayment model

Derived from `LinkedRePaymentTransactionMixin` using `WORKER_ADVANCE_REPAYMENT` only:

| Property | Formula / behavior | Defined in |
|----------|--------------------|-----------|
| `repayable_amount` | `min(total_repayable_amount, amount_settled)` — `== amount` from create (payment already fired) | |
| `amount_repayed` | net `WORKER_ADVANCE_REPAYMENT` flow toward the project fund (reversals netted out) | |
| `amount_remaining_to_repay` | `repayable_amount − amount_repayed` | |
| `is_fully_repayed` | `amount_repayed >= repayable_amount` | |

**Key rule:** unlike a Loan, the Worker Advance is **repayable immediately after create** — the one-shot payment fires on save, so `amount_settled == amount` and therefore `repayable_amount == amount` from the start. Repayments can never exceed the advance amount, and once fully repayed the operation is terminal.

---

## 5. Actions

### 5.1 `create`

Entry points: model `WorkerAdvanceOperation.save()` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx, then one-shot payment tx).

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source (project) is a Project | `source.is_project` | `ValidationError` | `"Worker advance source should be a project."` | `clean_source` | `WorkerAdvanceCreateTest.test_source_must_be_a_project_entity` |
| VC2 | Destination (worker) is a Person | `destination.is_person` | `ValidationError` | `"Worker Advance destination must be a person entity."` | `clean_destination` | `WorkerAdvanceCreateTest.test_destination_must_be_a_person_entity` |
| VC3 | Destination is an active `WORKER` stakeholder of the source project | active `Stakeholder(parent=source, target=dest, role=WORKER)` exists | `ValidationError` | `"Worker Advance destination must be an active worker in the selected project."` | `clean_destination` | `WorkerAdvanceCreateTest.test_destination_must_be_worker_role_stakeholder` · `test_destination_without_stakeholder_relationship_raises_validation_error` · `test_destination_with_inactive_stakeholder_raises_validation_error` |
| VC4 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `WorkerAdvanceCreateTest.test_source_must_be_active` |
| VC5 | Destination entity active | `destination.active` | `ValidationError` | same as VC4 | `Operation.clean()` | `WorkerAdvanceCreateTest.test_destination_must_be_active` |
| VC6 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | merged with VC4 |
| VC7 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | merged with VC5 |
| VC8 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `WorkerAdvanceCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| VC9 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `WorkerAdvanceCreateTest.test_officer_user_must_be_staff` |
| VC10 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `WorkerAdvanceCreateTest.test_officer_must_be_active` |
| VC11 | Project fund has sufficient balance | `payment_source_fund.can_pay(amount, as_of=operation_date)` | `ValidationError` | `"Insufficient funds: project fund balance (%(balance)s) as of %(date)s is less than the advance amount (%(amount)s)."` | `WorkerAdvanceOperation.clean_on_create()` | `WorkerAdvanceCreateTest.test_source_fund_insufficient_balance_raises_validation_error` · `test_metadata_edit_succeeds_after_source_fund_is_drained` |
| VC12 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC14 | Tx entity-type contract | `source.is_project` and `target.is_worker` | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by VC1–VC3 (model clean blocks first) |
| VC15 | Tx operation-type allowed | document is `WORKER_ADVANCE` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by VC1–VC3 |
| VC16 | Source ≠ destination | `source_id != destination_id` | `ValidationError` | `"Source and target funds must be different."` | `Transaction.clean()` | structural (project ≠ person) |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | Issuance tx created | 1 × `WORKER_ADVANCE_ISSUANCE`, amount `== op.amount`, `project → worker` (non-cash memo) | `LinkedIssuanceTransactionMixin.save()` | `WorkerAdvanceCreateTest.test_create_creates_issuance_tx_exact` |
| SC2 | Payment tx created | 1 × `WORKER_ADVANCE_PAYMENT`, amount `== op.amount`, `project → worker` | `LinkedPaymentTransactionMixin.save()` | `WorkerAdvanceCreateTest.test_create_creates_payment_tx_exact` |
| SC3 | Exactly two txs | one-shot pattern writes issuance + payment, nothing else | one-shot `post_save_tasks` | `WorkerAdvanceCreateTest.test_create_creates_exactly_two_transactions` |
| SC4 | Project fund ▼ amount | `project.balance` decreases by `amount` | `Entity.balance_at` | `WorkerAdvanceCreateTest.test_create_project_balance_decreases` |
| SC5 | Worker fund ▲ amount | `worker.balance` increases by `amount` | `Entity.balance_at` | `WorkerAdvanceCreateTest.test_create_worker_balance_increases` |
| SC6 | Project receivables ▲ amount | the advance is a receivable the project is owed | `Entity.receivables_at` | `WorkerAdvanceCreateTest.test_create_project_receivables_increase` |
| SC7 | Worker payables ▲ amount | the worker now owes the advance back | `Entity.payables_at` | `WorkerAdvanceCreateTest.test_create_worker_payables_increase` |
| SC8 | Project payables unchanged | no payable created for the project | `payables_at` | `WorkerAdvanceCreateTest.test_create_project_payables_unchanged` |
| SC9 | Worker receivables unchanged | no receivable created for the worker | `receivables_at` | `WorkerAdvanceCreateTest.test_create_worker_receivables_unchanged` |
| SC10 | Repayment-tracked from create | `amount_remaining_to_repay == op.amount` after create | `repayable_amount` / `amount_repayed` | `WorkerAdvanceCreateTest.test_create_remaining_to_repay_equals_amount` |
| SC11 | One-shot guard | a second payment tx is rejected | `create_payment_transaction()` | `WorkerAdvanceCreateTest.test_one_shot_prevents_additional_payment_transaction` |

### 5.2 `repay`

Entry point: model `op.create_repayment_transaction(amount, officer, date)` or view `record_transaction_repayment` (`POST repayment/<pk>/create`).

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VRp1 | Amount > 0 | `amount > 0` | `ValidationError` | `"The amount should be more than 0"` | `validate_repayement_amount` | `WorkerAdvanceRepaymentTest.test_zero_repayment_raises_validation_error` |
| VRp2 | Amount ≤ remaining | `amount <= amount_remaining_to_repay` | `ValidationError` | `"The paid amount %(amount)s exceeds the remaining: %(remaining)s"` | `validate_repayement_amount` | `WorkerAdvanceRepaymentTest.test_repayment_exceeding_advance_amount_raises_validation_error` · `test_partial_repayment_then_over_repayment_raises_validation_error` |
| VRp3 | Repayment date writable for both funds | `date` on/after both funds' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `create_repayment_transaction()` + `Transaction.clean` | `DownstreamEntryDateGuardTest.test_repayment_rejected_in_locked_zone` |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SRp1 | `WORKER_ADVANCE_REPAYMENT` created | `worker.fund → project.fund`, type `WORKER_ADVANCE_REPAYMENT`, amount exact | `create_repayment_transaction()` | `WorkerAdvanceRepaymentTest.test_repayment_creates_repayment_tx_exact` |
| SRp2 | Exactly one repayment per call | issuance + payment + exactly one repayment | `Transaction.create` | `WorkerAdvanceRepaymentTest.test_repayment_creates_exactly_one_repayment` |
| SRp3 | Worker fund ▼ amount | `worker.balance` decreases by `amount` | `Entity.balance_at` | `WorkerAdvanceRepaymentTest.test_worker_fund_decreases_after_repayment` |
| SRp4 | Project fund ▲ amount | `project.balance` increases by `amount` | `Entity.balance_at` | `WorkerAdvanceRepaymentTest.test_project_fund_increases_after_repayment` |
| SRp5 | Project receivables ▼ | `project.receivables` decreases by `amount` | `receivables_at` | `WorkerAdvanceRepaymentTest.test_repayment_decreases_project_receivables` |
| SRp6 | Worker payables ▼ | `worker.payables` decreases by `amount` | `payables_at` | `WorkerAdvanceRepaymentTest.test_repayment_decreases_worker_payables` |
| SRp7 | `amount_remaining_to_repay` ▼ | remaining decreases by `amount` | `amount_remaining_to_repay` | `WorkerAdvanceRepaymentTest.test_amount_remaining_to_repay_decreases_after_repayment` |
| SRp8 | Multiple partial repayments accumulate | remaining sums all active repayments | `amount_repayed` | `WorkerAdvanceRepaymentTest.test_multiple_partial_repayments_accumulate` |
| SRp9 | Full repayment → `is_fully_repayed` | `amount_repayed == repayable_amount`, remaining `0` | `is_fully_repayed` | `WorkerAdvanceRepaymentTest.test_full_repayment_marks_as_fully_repayed` |
| SRp10 | Full repayment zeroes project receivables | `project.receivables == 0` | `receivables_at` | `WorkerAdvanceRepaymentTest.test_full_repayment_zeroes_project_receivables` |
| SRp11 | Full repayment zeroes worker payables | `worker.payables == 0` | `payables_at` | `WorkerAdvanceRepaymentTest.test_full_repayment_zeroes_worker_payables` |
| SRp12 | Differential invariant (repay + reverse) | repay then reverse the repayment returns to the advance-only state | whole engine | `WorkerAdvanceRepaymentTest.test_repay_then_reverse_repayment_returns_to_advance_state` |

### 5.3 Individual transaction reversal (repay)

The **operation-level** reverse is distinct from reversing an individual `WORKER_ADVANCE_REPAYMENT` transaction.

| # | Branch | Behavior | Enforced by | Pinned by test |
|---|--------|----------|-------------|----------------|
| TR1 | Repayment tx reversed | `amount_repayed` ↓, `is_fully_repayed` unset, `amount_remaining_to_repay` restored; worker ▲, project ▼; worker payables ▲, project receivables ▲ | `Transaction.reverse()` | `WorkerAdvanceRepaymentTest.test_full_repayment_reversed_restores_remaining_balance` · `test_partial_repayment_reversed_restores_remaining_balance` · `test_reversed_repayment_restores_project_receivables` · `test_reversed_repayment_restores_worker_payables` · `test_only_reversed_repayment_is_net_out` |
| TR2 | Reversed repayment must not leak into the opposite bucket | the reversal mirror must not create a payable for the project | obligation derivation | `WorkerAdvanceRepaymentTest.test_reversed_repayment_keeps_project_payables_zero` |

### 5.4 `reverse` (operation level)

Entry point: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.4.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `WorkerAdvanceReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `WorkerAdvanceReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No outstanding repayments | no active non-reversed `WORKER_ADVANCE_REPAYMENT` tx | `ValidationError` | `"You can't reverse this object as it has non-reversed transactions…"` | `WorkerAdvanceOperation._requires_transaction_reversal()` + `ReversableModel._requires_transaction_reversal` | `WorkerAdvanceReversalTest.test_reversal_blocked_when_repayment_exists` |
| VR4 | No explicit txs to reverse | all txs are implicit (one-shot issuance + payment) | `ValidationError` (would require manual reversal) | `"You can't reverse this object as it has non-reversed transactions…"` | `_implicit_reversable_transaction_types` | implied by successful reverse |
| VR5 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.4.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `WorkerAdvanceReversalTest.test_reverse_creates_reversal_operation` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `WorkerAdvanceReversalTest.test_reverse_marks_original_as_reversed` |
| SR3 | Reversal is a reversal, not reversed | `reversal.is_reversal`, `not reversal.is_reversed` | `ReversableModel` | `WorkerAdvanceReversalTest.test_reversal_is_marked_as_reversal` |
| SR4 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `WorkerAdvanceReversalTest.test_reverse_inherits_amount_source_destination` |
| SR5 | Counter-tx for issuance + payment | both implicit types get counter-txs, `worker → project`, same amounts, `reversal_of=original` | `_implicit_reversable_transaction_types` | `WorkerAdvanceReversalTest.test_reverse_creates_counter_transactions_for_issuance_and_payment` |
| SR6 | Counter-txs flip funds | `counter.source = original.target`, `counter.target = original.source`, same amount | `Transaction.reverse()` | `WorkerAdvanceReversalTest.test_reverse_counter_transactions_flip_funds` |
| SR7 | Project fund restored | `project.balance` back to pre-create baseline | `balance_at` | `WorkerAdvanceReversalTest.test_project_fund_restored_after_reversal` |
| SR8 | Worker fund restored | `worker.balance` back to the pre-create baseline (the reversal removes the operation's effect) | `balance_at` | `WorkerAdvanceReversalTest.test_worker_fund_restored_after_reversal` |
| SR9 | Project receivables restored | `project.receivables == 0` | `receivables_at` | `WorkerAdvanceReversalTest.test_reverse_project_receivables_restored` |
| SR10 | Worker payables restored | `worker.payables == 0` | `payables_at` | `WorkerAdvanceReversalTest.test_reverse_worker_payables_restored` |
| SR11 | Project payables unchanged | no payable leak | `payables_at` | `WorkerAdvanceReversalTest.test_reverse_project_payables_unchanged` |
| SR12 | Worker receivables unchanged | no receivable leak | `receivables_at` | `WorkerAdvanceReversalTest.test_reverse_worker_receivables_unchanged` |
| SR13 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger) | whole engine | `WorkerAdvanceReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.5 `pay` (one-shot guard)

There is **no standalone pay action** for Worker Advance — the payment is part of the one-shot create:

| Branch | Behavior | Enforced by | Pinned by test |
|--------|----------|-------------|----------------|
| `process_payment()` called | no-op (returns immediately — `can_pay=False`) | `process_payment` | n/a (covered by `can_pay=False`) |
| `create_payment_transaction()` called after create | `ValidationError` — one-shot allows a single payment only, amount must equal `op.amount` | `create_payment_transaction()` | `WorkerAdvanceCreateTest.test_one_shot_prevents_additional_payment_transaction` |

### 5.6 Immutability

`source`, `destination`, `amount` (and `period`) **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`.

| Branch | Enforced by | Pinned by test |
|--------|-------------|----------------|
| `source` changed after save | `ImmutableMixin.save()` | `WorkerAdvanceCreateTest.test_source_is_immutable_after_save` |
| `destination` changed after save | `ImmutableMixin.save()` | `WorkerAdvanceCreateTest.test_destination_is_immutable_after_save` |
| `amount` changed after save | `ImmutableMixin.save()` | `WorkerAdvanceCreateTest.test_amount_is_immutable_after_save` |

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **source project** (`_source_role = "url"`) — `Operation.url_entity`.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- **Repay** transactions are also rejected if dated before either fund's start date or inside its books-lock zone (VRp3).
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- The source must be a **Project**; the destination must be a **Person** that is an **active `WORKER` stakeholder** of the source project — enforced at model (VC1–VC3) and transaction (VC14/VC15) layers.
- `project.balance` / `worker.balance` are derived exclusively from **payment-type** transactions (`WORKER_ADVANCE_PAYMENT`, `WORKER_ADVANCE_REPAYMENT`); the issuance tx (`WORKER_ADVANCE_ISSUANCE`) never moves a balance.
- **Payment (`WORKER_ADVANCE_PAYMENT`)** increases project receivables and worker payables (the obligation); **repayment (`WORKER_ADVANCE_REPAYMENT`)** decreases them. Reversals restore them without leaking into the opposite bucket (SR9–SR12, TR2).
- The project is a **real internal payer**, so its fund is **balance-checked at create** (VC11) via the proxy `clean_on_create()`, against the balance on the **operation date**; `check_balance_on_payment=False` because there is no standalone pay step. A later metadata/date edit does not re-run the balance check — the advance already moved the money.

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `POST/GET /<project_pk>/worker-advance/create` → `OperationCreateView` |
| Source selection | locked to the URL entity — the **Project** (`_source_role="url"`) |
| Destination selection | secondary-entity picker (`_dest_role="post"`) — active `WORKER` stakeholders of the URL project, via `get_related_entities` |
| Category | hidden (no category) |
| Amount | raw `amount` POST field (`_compute_amount`); validated > 0 at model; project balance checked as of the operation date at create (VC11) |
| POST parsing | `OperationDataValidator` — date format, description, category (n/a), `amount_paid` (n/a, forced 0) |
| List entry | "Worker Advance" link |
| Detail | `operation_detail_view` — shows the advance amount, total repaid so far, outstanding balance to repay, Record Repayment / Reverse buttons; the individual issuance/payment transactions are hidden (one-shot — two identical amounts would confuse users) |
| Repay | `repayment/<pk>/create` → `record_transaction_repayment` — `PaymentForm`, `can_repay` guard, shows `amount_remaining_to_repay`, blocks over-repayment (VRp2) |
| Reverse | `/<pk>/reverse/` → `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source=project · VC2 dest=person · VC3 dest=active worker stakeholder · VC4 source active · VC5 dest active · VC6 source fund active · VC7 target fund active · VC8 amount>0 · VC9 officer staff · VC10 officer active · VC11 project balance at create · VC14 tx entity-type (project→worker) · VC15 tx op-type (WorkerAdvance) · VC16 source≠dest

**create — effects:** SC1 issuance tx · SC2 payment tx · SC3 exactly two txs · SC4 project ▼ · SC5 worker ▲ · SC6 project receivables ▲ · SC7 worker payables ▲ · SC8 project payables unchanged · SC9 worker receivables unchanged · SC10 repayment-tracked from create · SC11 one-shot guard

**repay — validation:** VRp1 amount>0 · VRp2 amount≤remaining · VRp3 writable entry date

**repay — effects:** SRp1 `WORKER_ADVANCE_REPAYMENT` created · SRp2 exactly one · SRp3 worker ▼ · SRp4 project ▲ · SRp5 project receivables ▼ · SRp6 worker payables ▼ · SRp7 remaining ▼ · SRp8 multiple accumulate · SRp9 fully repayed · SRp10 receivables zeroed · SRp11 payables zeroed · SRp12 differential invariant

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no outstanding repayments · VR4 no explicit txs · VR5 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 is reversal · SR4 identity copied · SR5 issuance+payment counter-txs · SR6 funds flipped · SR7 project restored · SR8 worker restored · SR9 receivables restored · SR10 payables restored · SR11 project payables unchanged · SR12 worker receivables unchanged · SR13 differential invariant

**tx reversal / immutability:** TR1 repayment reversed → repaid state restored · TR2 reversed repayment no bucket leak · BP1 `process_payment` no-op · BP2 `create_payment_transaction` blocked after create · IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| Issuance tx | `WorkerAdvanceCreateTest.test_create_creates_issuance_tx_exact` | SC1 |
| Payment tx | `WorkerAdvanceCreateTest.test_create_creates_payment_tx_exact` | SC2 |
| Exactly two txs | `WorkerAdvanceCreateTest.test_create_creates_exactly_two_transactions` | SC3 |
| Fund balances | `WorkerAdvanceCreateTest.test_create_project_balance_decreases` · `test_create_worker_balance_increases` | SC4, SC5 |
| Obligation buckets | `WorkerAdvanceCreateTest.test_create_project_receivables_increase` · `test_create_worker_payables_increase` · `test_create_project_payables_unchanged` · `test_create_worker_receivables_unchanged` | SC6–SC9 |
| Repayment-tracked | `WorkerAdvanceCreateTest.test_create_remaining_to_repay_equals_amount` | SC10 |
| One-shot guard | `WorkerAdvanceCreateTest.test_one_shot_prevents_additional_payment_transaction` | SC11, BP2 |
| Source validation | `WorkerAdvanceCreateTest.test_source_must_be_a_project_entity` · `test_source_must_be_active` · `test_source_fund_insufficient_balance_raises_validation_error` | VC1, VC4, VC11 |
| Destination validation | `WorkerAdvanceCreateTest.test_destination_must_be_a_person_entity` · `test_destination_must_be_worker_role_stakeholder` · `test_destination_must_be_active` | VC2, VC3, VC5 |
| Amount | `WorkerAdvanceCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` | VC8 |
| Officer | `WorkerAdvanceCreateTest.test_officer_user_must_be_staff` · `test_officer_must_be_active` | VC9, VC10 |
| Immutability | `WorkerAdvanceCreateTest.test_source_is_immutable_after_save` · `test_destination_is_immutable_after_save` · `test_amount_is_immutable_after_save` | IM1–IM3 |
| Balance check flag | `WorkerAdvanceCreateTest.test_check_balance_on_payment_is_disabled` · `test_source_fund_insufficient_balance_raises_validation_error` · `test_metadata_edit_succeeds_after_source_fund_is_drained` | VC11 (via `clean_on_create`) |
| Repayment tx | `WorkerAdvanceRepaymentTest.test_repayment_creates_repayment_tx_exact` · `test_repayment_creates_exactly_one_repayment` | SRp1, SRp2 |
| Repay balances | `WorkerAdvanceRepaymentTest.test_worker_fund_decreases_after_repayment` · `test_project_fund_increases_after_repayment` | SRp3, SRp4 |
| Repay buckets | `WorkerAdvanceRepaymentTest.test_repayment_decreases_project_receivables` · `test_repayment_decreases_worker_payables` · `test_full_repayment_zeroes_project_receivables` · `test_full_repayment_zeroes_worker_payables` | SRp5, SRp6, SRp10, SRp11 |
| Derived amounts | `WorkerAdvanceRepaymentTest.test_amount_remaining_to_repay_decreases_after_repayment` · `test_multiple_partial_repayments_accumulate` · `test_full_repayment_marks_as_fully_repayed` | SRp7–SRp9 |
| Over-repayment guard | `WorkerAdvanceRepaymentTest.test_repayment_exceeding_advance_amount_raises_validation_error` · `test_partial_repayment_then_over_repayment_raises_validation_error` · `test_zero_repayment_raises_validation_error` | VRp2, VRp1 |
| Repayment reversal restores state | `WorkerAdvanceRepaymentTest.test_full_repayment_reversed_restores_remaining_balance` · `test_partial_repayment_reversed_restores_remaining_balance` · `test_reversed_repayment_restores_project_receivables` · `test_reversed_repayment_restores_worker_payables` · `test_only_reversed_repayment_is_net_out` | TR1 |
| Reversed repayment buckets | `WorkerAdvanceRepaymentTest.test_reversed_repayment_keeps_project_payables_zero` | TR2 |
| Repay differential | `WorkerAdvanceRepaymentTest.test_repay_then_reverse_repayment_returns_to_advance_state` | SRp12, TR1 |
| Reverse happy path | `WorkerAdvanceReversalTest.test_reverse_creates_reversal_operation` · `test_reverse_marks_original_as_reversed` · `test_reversal_is_marked_as_reversal` · `test_reverse_inherits_amount_source_destination` | SR1–SR4 |
| Counter-txs | `WorkerAdvanceReversalTest.test_reverse_creates_counter_transactions_for_issuance_and_payment` · `test_reverse_counter_transactions_flip_funds` | SR5, SR6 |
| Reverse balances | `WorkerAdvanceReversalTest.test_project_fund_restored_after_reversal` · `test_worker_fund_restored_after_reversal` | SR7, SR8 |
| Reverse buckets | `WorkerAdvanceReversalTest.test_reverse_project_receivables_restored` · `test_reverse_worker_payables_restored` · `test_reverse_project_payables_unchanged` · `test_reverse_worker_receivables_unchanged` | SR9–SR12 |
| Reverse differential | `WorkerAdvanceReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR13 |
| Reverse blocked by repayment | `WorkerAdvanceReversalTest.test_reversal_blocked_when_repayment_exists` | VR3 |
| Reverse constraints | `WorkerAdvanceReversalTest.test_cannot_reverse_already_reversed_operation` · `test_cannot_reverse_a_reversal` | VR1, VR2 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** source **Project** (creditor) and destination **Worker** Person (debtor).

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Project (source) | ▼ amount | — | ▲ amount | — | `WORKER_ADVANCE_ISSUANCE` (non-cash), `WORKER_ADVANCE_PAYMENT` (one-shot cash, project → worker) |
| `create` | Worker (destination) | ▲ amount | ▲ amount | — | — | same issuance and payment txs |
| `repay` | Worker | ▼ repaid amount | ▼ repaid amount | — | — | `WORKER_ADVANCE_REPAYMENT` (cash, worker → project) |
| `repay` | Project | ▲ repaid amount | — | ▼ repaid amount | — | same repayment |
| `repayment-reverse` (individual `WORKER_ADVANCE_REPAYMENT`) | Worker | restored | restored | — | — | counter-`WORKER_ADVANCE_REPAYMENT` |
| `repayment-reverse` (individual `WORKER_ADVANCE_REPAYMENT`) | Project | restored | — | restored | — | same counter-tx |
| `write-off` (bad debt) | Project | — | — | ▼ write-off amount | — | `WORKER_ADVANCE_BAD_DEBT_WRITE_OFF` (non-cash, project → worker) via `ObligationSettlement` |
| `write-off` (bad debt) | Worker | — | ▼ write-off amount | — | — | same write-off tx |
| `write-off-reverse` | Project | — | — | restored | — | counter-`WORKER_ADVANCE_BAD_DEBT_WRITE_OFF` |
| `write-off-reverse` | Worker | — | restored | — | — | same counter-tx |
| `reverse` (operation level) | Project | restored | — | restored | — | counter-txs of issuance + payment; blocked while active repayments or write-offs exist |
| `reverse` (operation level) | Worker | restored | restored | — | — | same counter-txs |

No standalone `pay` action exists (the create payment is one-shot).

---

## 11. Repayment operations (2.28.0)

- Each repayment creates a linked `WorkerAdvanceRepaymentOperation` (`OperationType.WORKER_ADVANCE_REPAYMENT`, `parent_operation` = the advance) with worker → project direction.
- The repayment operation writes a non-cash `WORKER_ADVANCE_REPAYMENT_ISSUANCE` and the cash `WORKER_ADVANCE_REPAYMENT` payment on its own date, so the repayment shows in the operation list and end-of-day balance timeline.
- `WorkerAdvanceOperation.amount_repayed`, `amount_remaining_to_repay`, `is_fully_repayed`, write-off remainder and reversal guards derive from active child repayment operations.
- Reversing the repayment operation reverses both rows on the repayment date and restores the parent remaining amount; reversing the parent stays blocked while active repayments exist.
- Reversals always use the original date; no user-selected reversal date, and locked periods block reversal.
- Legacy direct repayment transactions are migrated with `manage.py migrate_repayment_operations` (dry-run default).
