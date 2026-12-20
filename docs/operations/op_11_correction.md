# Correction (Credit & Debit) — Operation Contract

**Epic:** 10.x — Miscellaneous One-Shot Operations
**Type:** One-shot, auto-settled
**Actions:** `create`, `reverse`
**Contract status:** v2 (widened) — all branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Correction** operations — **Correction Credit** (CC) and **Correction Debit** (CD) — both served by a **single proxy class** `CorrectionOperation` that dispatches its per-type config on the row's `operation_type`.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> Both variants are **admin-only tools** for fixing wrong calculations: neither has a category, neither is balance-gated, and both settle immediately on save.
> The real-entity side may be a **Person or Project** fund; the System side is fixed (Credit: System → Person/Project; Debit: Person/Project → System).
> Other operations follow the same structure — see [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md).

---

## 1. Identity

| Field | Correction Credit | Correction Debit | Defined in |
|-------|-------------------|------------------|-----------|
| Operation type | `OperationType.CORRECTION_CREDIT` | `OperationType.CORRECTION_DEBIT` | / |
| Proxy class | `CorrectionOperation` | `CorrectionOperation` | / |
| URL slug | `"correction-credit"` | `"correction-debit"` | / |
| Label | `"Correction Credit"` | `"Correction Debit"` | / |
| Theme | `success` / `bi-patch-plus` | `danger` / `bi-patch-minus` | / |
| Source role | `system` | `url` (must be a Person or Project) | / |
| Destination role | `url` (must be a Person or Project) | `system` | / |
| Registered in | `PROXY_MAP` (both types → `CorrectionOperation`) | `PROXY_MAP` (both types → `CorrectionOperation`) | / |
| Config dispatch | per-type keys in `CorrectionOperation._VARIANT_CONFIG`, read on `operation_type` | same | / |

**Configuration flags:**

| Flag | Correction Credit | Correction Debit | Meaning |
|------|-------------------|------------------|---------|
| `_issuance_transaction_type` | `CORRECTION_CREDIT_ISSUANCE` | `CORRECTION_DEBIT_ISSUANCE` | issuance tx created on save |
| `_payment_transaction_type` | `CORRECTION_CREDIT_PAYMENT` | `CORRECTION_DEBIT_PAYMENT` | payment tx created on save (one-shot) |
| `_is_one_shot_operation` | `True` | `True` | payment fires at create; no standalone pay action |
| `can_pay` | `False` | `False` | `process_payment()` is a no-op |
| `is_partially_payable` | `False` | `False` | payment must equal amount (one-shot) |
| `max_payment_transaction_count` | `1` | `1` | exactly one payment tx ever |
| `check_balance_on_payment` | `False` (explicit) | `False` (explicit) | no balance gate — admin tool, may go into deficit |
| `has_category` | `False` | `False` | no financial category |
| `has_repayment` | `False` | `False` | no repayment action |
| `has_invoice` | `False` | `False` | no invoice items / no inventory movements |

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Single merged proxy `CorrectionOperation` + `_VARIANT_CONFIG` (per-type: transaction types, url_str, label, roles, theme, verbose_name) | |
| `clean_source`/`clean_destination` (dispatch on `operation_type`) | |
| Proxy registry / URL→class + slug→operation-type resolution | |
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
| One-shot payment tx creation + settlement (`amount_settled`, `is_fully_settled`) | `LinkedPaymentTransactionMixin` |
| Balance exemption (no per-payment gate — `check_balance_on_payment=False`) | `LinkedPaymentTransactionMixin.create_payment_transaction()` skips the gate |
| One-shot guard (single payment, amount == op.amount) | `LinkedPaymentTransactionMixin.create_payment_transaction()` |
| Reversal mechanics (clone, `reversal_of`, implicit tx reversal, guards) | `ReversableModel` + `Operation.reverse()` |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| `Transaction` model + `create()` (entity-type + operation-type guards) + `reverse()` | |
| `CORRECTION_CREDIT_ISSUANCE` / `_PAYMENT` (system → person/project) | /, /, / |
| `CORRECTION_DEBIT_ISSUANCE` / `_PAYMENT` (person/project → system) | /, /, / |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Real-entity fund balance = incoming payment txs − outgoing payment txs | `Entity.balance` → `balance_at` |
| `is_system` / `is_person` / `is_project` role flags (used by `clean_source`/`clean_destination`) | `is_system`, `is_person`, `is_project` |
| Virtual-entity payment exemption (system never balance-checked) | `Entity.can_pay` |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (generic, resolves system/url roles) | `OperationCreateView` |
| POST parsing/validation | `OperationDataValidator` |
| Reverse view (reason required) | `operation_reverse_view` |
| Detail view (aggregate amount + reversal action; per-transaction list hidden — one-shot) | `operation_detail_view` |
| URL: `/<pk>/<op_type>/create` | |
| URL: `/<pk>/reverse/` | |
| URL: `/<pk>/detail/` | |
| Templates | — no standard dropdown entry — admin-only routes |

### 2.6 Tests

| Concern | Test file |
|---------|-----------|
| Credit create branches | |
| Credit reverse branches | |
| Debit create branches | |
| Debit reverse branches | |
| Coverage manifest (executable branch registry) | (CC) / (CD) |

---

## 3. Money flow & entities

### Correction Credit (CC)

- **Source (payer):** the **System** entity (`is_system=True`). Virtual — never balance-checked, exempt from period checks (system has no periods).
- **Destination (receiver):** the **Person or Project** entity in the URL (`is_person` or `is_project`). Its fund is the target fund.
- **Transaction flow** (both on create, system → person/project):

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `CORRECTION_CREDIT_ISSUANCE` | `system.fund → person/project.fund` | none (issuance, not a payment type) |
| 2 | `CORRECTION_CREDIT_PAYMENT` | `system.fund → person/project.fund` | ▲ destination fund by `amount` |

- **Payment source fund:** `self.source` (system)
- **Payment target fund:** `self.destination` (person or project)
### Correction Debit (CD)

- **Source (payer):** the **Person or Project** entity in the URL (`is_person` or `is_project`). Its fund is the source fund.
- **Destination (receiver):** the **System** entity (`is_system=True`). Virtual — never balance-checked.
- **Transaction flow** (both on create, person/project → system):

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `CORRECTION_DEBIT_ISSUANCE` | `person/project.fund → system.fund` | none (issuance, not a payment type) |
| 2 | `CORRECTION_DEBIT_PAYMENT` | `person/project.fund → system.fund` | ▼ source fund by `amount` |

- **Payment source fund:** `self.source` (person or project)
- **Payment target fund:** `self.destination` (system)
---

## 4. Settlement model

Derived from `LinkedPaymentTransactionMixin` using payment-type transactions only:

| Property | After create | After reverse |
|----------|--------------|---------------|
| `amount_settled` | `== amount` | `0.00` |
| `total_settlable_amount` (`effective_amount`) | `== amount` (no adjustments) | unchanged |
| `amount_remaining_to_settle` | `0.00` | `== amount` |
| `is_fully_settled` | `True` | `False` |

Because both operations are one-shot and never adjustable, settlement is **immediate and terminal** — there is no standalone `pay` action.

---

## 5. Actions

### 5.1 `create` — Correction Credit

Entry points: model `CorrectionOperation.save()` with `operation_type=CORRECTION_CREDIT` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx, then payment tx).

#### 5.1.1 Validation branches (CC)

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| CC1 | Source is System | `source.is_system` | `ValidationError` | `"Correction Credit source must be the System entity."` | `clean_source` | `CorrectionCreditCreateTest.test_source_must_be_system_entity` · `test_source_world_entity_raises_validation_error` |
| CC2 | Destination is Person or Project | `destination.is_person or destination.is_project` | `ValidationError` | `"Correction Credit destination must be a Person or Project entity."` | `clean_destination` | `CorrectionCreditCreateTest.test_destination_accepts_person_entity` · `test_destination_world_entity_raises_validation_error` |
| CC3 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `CorrectionCreditCreateTest.test_source_must_be_active` |
| CC4 | Destination entity active | `destination.active` | `ValidationError` | same as CC3 | `Operation.clean()` | `CorrectionCreditCreateTest.test_destination_must_be_active` |
| CC5 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | `CorrectionCreditCreateTest.test_source_fund_must_be_active` |
| CC6 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | merged with CC4 |
| CC7 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `CorrectionCreditCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| CC8 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `CorrectionCreditCreateTest.test_officer_user_must_be_staff` |
| CC9 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `CorrectionCreditCreateTest.test_officer_must_be_active` |
| CC10 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| CC12 | Balance exempt (system payer) | no balance check | never fails | — | `check_balance_on_payment=False` (explicit) + system is virtual | `CorrectionCreditCreateTest.test_check_balance_on_payment_is_disabled` |
| CC13 | Tx entity-type contract | `source.is_system` and (`target.is_person` or `target.is_project`) | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by CC1/CC2 (model clean blocks first) |
| CC14 | Tx operation-type allowed | document is `CORRECTION_CREDIT` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by CC1/CC2 |
| CC15 | No category required | `has_category=False` | never fails | — | `has_category=False` | `CorrectionCreditCreateTest.test_no_category_config` |

#### 5.1.2 Success effects (CC)

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| CC16 | Issuance tx created | 1 × `CORRECTION_CREDIT_ISSUANCE`, amount `== op.amount`, `system → person/project` | `LinkedIssuanceTransactionMixin.save()` | `CorrectionCreditCreateTest.test_creates_issuance_and_payment_transactions` |
| CC17 | Payment tx created | 1 × `CORRECTION_CREDIT_PAYMENT`, amount `== op.amount`, `system → person/project` | `LinkedPaymentTransactionMixin.save()` | same as CC16 |
| CC18 | Tx fund direction | both txs `source=system`, `target=person/project` | | `CorrectionCreditCreateTest.test_transaction_funds_are_correct` · `test_destination_accepts_person_entity` |
| CC19 | Fully settled immediately | `amount_settled == amount`, `remaining == 0`, `is_fully_settled` | `LinkedPaymentTransactionMixin` | `CorrectionCreditCreateTest.test_is_fully_settled_after_creation` |
| CC20 | Destination fund ▲ amount | `destination.balance` increases by `amount` | `Entity.balance_at` | `CorrectionCreditCreateTest.test_project_fund_increases_by_correction_amount` · `test_destination_accepts_person_entity` |
| CC21 | System (virtual) ▼ | system balance moves but is never enforced / never read for checks | `can_pay` virtual exemption | differential invariant |
| CC22 | No invoice / no movements | `has_invoice=False`; no invoice items; no movement lines | `has_invoice=False` | config flag |

### 5.2 `reverse` — Correction Credit

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.2.1 Validation branches (CC)

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| CC24 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `CorrectionCreditReversalTest.test_cannot_reverse_already_reversed_operation` |
| CC25 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `CorrectionCreditReversalTest.test_cannot_reverse_a_reversal` |
| CC26 | No explicit txs to reverse | all txs are implicit (one-shot issuance + payment) | `ValidationError` (would require manual reversal) | `"You can't reverse this object as it has non-reversed transactions…"` | `ReversableModel._requires_transaction_reversal` + `Operation._implicit_reversable_transaction_types` | implied by successful reverse |
| CC27 | No non-reversed adjustments | n/a — not adjustable | never fails | — | `is_adjustable=False` | n/a |
| CC28 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.2.2 Success effects (CC)

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| CC29 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `CorrectionCreditReversalTest.test_reverse_creates_reversal_operation` |
| CC30 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `CorrectionCreditReversalTest.test_reverse_marks_original_as_reversed` |
| CC31 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `CorrectionCreditReversalTest.test_reversal_inherits_amount_source_destination` · `test_reversal_is_reversal` |
| CC32 | Counter-tx for issuance | `person/project → system`, same amount, same type, `reversal_of=original` | `Transaction.reverse()` | `CorrectionCreditReversalTest.test_reverse_creates_counter_transactions` |
| CC33 | Counter-tx for payment | `person/project → system`, same amount, same type, `reversal_of=original` | same as CC32 | `CorrectionCreditReversalTest.test_reverse_creates_counter_transactions` |
| CC34 | Counter-txs preserve type | `counter.type == original.type` | same as CC32 | `CorrectionCreditReversalTest.test_reverse_counter_transactions_flip_funds` · `test_reverse_counter_transactions_preserve_type` |
| CC35 | Reversal op owns no txs | `reversal.get_all_transactions().count() == 0` (save skips tx creation for reversals) | `LinkedIssuanceTransactionMixin.save()` | `CorrectionCreditReversalTest.test_reversal_owns_no_transactions` |
| CC36 | Destination fund restored | `destination.balance` back to pre-create baseline | `balance_at` | `CorrectionCreditReversalTest.test_project_fund_restored_after_reversal` |
| CC37 | Settlement state cleared | `amount_settled == 0`, `is_fully_settled == False` | `amount_settled` | `CorrectionCreditReversalTest.test_reversal_clears_settlement_state` |
| CC38 | Reason flows to reversal | `reversal.description` contains the reason | `ReversableModel.reverse()` | `CorrectionCreditReversalTest.test_reason_flows_to_reversal_description` |
| CC39 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger) | whole engine | `CorrectionCreditReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.3 `create` — Correction Debit

Entry points: model `CorrectionOperation.save()` with `operation_type=CORRECTION_DEBIT` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx, then payment tx).

#### 5.3.1 Validation branches (CD)

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| CD1 | Source is Person or Project | `source.is_person or source.is_project` | `ValidationError` | `"Correction Debit source must be a Person or Project entity."` | `clean_source` | `CorrectionDebitCreateTest.test_source_accepts_person_entity` · `test_source_world_entity_raises_validation_error` · `test_source_system_entity_raises_validation_error` |
| CD2 | Destination is System | `destination.is_system` | `ValidationError` | `"Correction Debit destination must be the System entity."` | `clean_destination` | `CorrectionDebitCreateTest.test_destination_must_be_system_entity` · `test_destination_world_entity_raises_validation_error` |
| CD3 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `CorrectionDebitCreateTest.test_source_must_be_active` |
| CD4 | Destination entity active | `destination.active` | `ValidationError` | same as CD3 | `Operation.clean()` | `CorrectionDebitCreateTest.test_destination_must_be_active` |
| CD5 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | `CorrectionDebitCreateTest.test_source_fund_must_be_active` |
| CD6 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | merged with CD4 (system always active) |
| CD7 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `CorrectionDebitCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| CD8 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `CorrectionDebitCreateTest.test_officer_user_must_be_staff` |
| CD9 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `CorrectionDebitCreateTest.test_officer_must_be_active` |
| CD10 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| CD12 | Balance exempt (admin tool) | no balance check — debit may drive the fund into deficit | never fails | — | `check_balance_on_payment=False` (explicit) | `CorrectionDebitCreateTest.test_check_balance_on_payment_is_disabled` · `test_debit_succeeds_even_with_insufficient_balance` |
| CD13 | Tx entity-type contract | (`source.is_person` or `source.is_project`) and `target.is_system` | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by CD1/CD2 (model clean blocks first) |
| CD14 | Tx operation-type allowed | document is `CORRECTION_DEBIT` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by CD1/CD2 |
| CD15 | No category required | `has_category=False` | never fails | — | `has_category=False` | `CorrectionDebitCreateTest.test_no_category_config` |

#### 5.3.2 Success effects (CD)

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| CD16 | Issuance tx created | 1 × `CORRECTION_DEBIT_ISSUANCE`, amount `== op.amount`, `person/project → system` | `LinkedIssuanceTransactionMixin.save()` | `CorrectionDebitCreateTest.test_creates_issuance_and_payment_transactions` |
| CD17 | Payment tx created | 1 × `CORRECTION_DEBIT_PAYMENT`, amount `== op.amount`, `person/project → system` | `LinkedPaymentTransactionMixin.save()` | same as CD16 |
| CD18 | Tx fund direction | both txs `source=person/project`, `target=system` | | `CorrectionDebitCreateTest.test_transaction_funds_are_correct` · `test_source_accepts_person_entity` |
| CD19 | Fully settled immediately | `amount_settled == amount`, `remaining == 0`, `is_fully_settled` | `LinkedPaymentTransactionMixin` | `CorrectionDebitCreateTest.test_is_fully_settled_after_creation` |
| CD20 | Source fund ▼ amount | `source.balance` decreases by `amount` | `Entity.balance_at` | `CorrectionDebitCreateTest.test_project_fund_decreases_by_correction_amount` · `test_source_accepts_person_entity` |
| CD21 | System (virtual) ▲ | system balance moves but is never enforced / never read for checks | `can_pay` virtual exemption | differential invariant |
| CD22 | No invoice / no movements | `has_invoice=False`; no invoice items; no movement lines | `has_invoice=False` | config flag |

### 5.4 `reverse` — Correction Debit

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.4.1 Validation branches (CD)

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| CD24 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `CorrectionDebitReversalTest.test_cannot_reverse_already_reversed_operation` |
| CD25 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `CorrectionDebitReversalTest.test_cannot_reverse_a_reversal` |
| CD26 | No explicit txs to reverse | all txs are implicit (one-shot issuance + payment) | `ValidationError` (would require manual reversal) | `"You can't reverse this object as it has non-reversed transactions…"` | `ReversableModel._requires_transaction_reversal` + `Operation._implicit_reversable_transaction_types` | implied by successful reverse |
| CD27 | No non-reversed adjustments | n/a — not adjustable | never fails | — | `is_adjustable=False` | n/a |
| CD28 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.4.2 Success effects (CD)

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| CD29 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `CorrectionDebitReversalTest.test_reverse_creates_reversal_operation` |
| CD30 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `CorrectionDebitReversalTest.test_reverse_marks_original_as_reversed` |
| CD31 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `CorrectionDebitReversalTest.test_reversal_inherits_amount_source_destination` · `test_reversal_is_reversal` |
| CD32 | Counter-tx for issuance | `system → person/project`, same amount, same type, `reversal_of=original` | `Transaction.reverse()` | `CorrectionDebitReversalTest.test_reverse_creates_counter_transactions` |
| CD33 | Counter-tx for payment | `system → person/project`, same amount, same type, `reversal_of=original` | same as CD32 | `CorrectionDebitReversalTest.test_reverse_creates_counter_transactions` |
| CD34 | Counter-txs preserve type | `counter.type == original.type` | same as CD32 | `CorrectionDebitReversalTest.test_reverse_counter_transactions_flip_funds` · `test_reverse_counter_transactions_preserve_type` |
| CD35 | Reversal op owns no txs | `reversal.get_all_transactions().count() == 0` (save skips tx creation for reversals) | `LinkedIssuanceTransactionMixin.save()` | `CorrectionDebitReversalTest.test_reversal_owns_no_transactions` |
| CD36 | Source fund restored | `source.balance` back to pre-create baseline | `balance_at` | `CorrectionDebitReversalTest.test_project_fund_restored_after_reversal` |
| CD37 | Settlement state cleared | `amount_settled == 0`, `is_fully_settled == False` | `amount_settled` | `CorrectionDebitReversalTest.test_reversal_clears_settlement_state` |
| CD38 | Reason flows to reversal | `reversal.description` contains the reason | `ReversableModel.reverse()` | `CorrectionDebitReversalTest.test_reason_flows_to_reversal_description` |
| CD39 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger) | whole engine | `CorrectionDebitReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.5 `pay` (one-shot guard) — both

There is **no standalone pay action** for either Correction variant:

| Branch | Behavior | Enforced by | Pinned by test |
|--------|----------|-------------|----------------|
| `process_payment()` called | no-op (returns immediately — `can_pay=False`) | `process_payment` | n/a (covered by `can_pay=False`) |
| `create_payment_transaction()` called after create | `ValidationError` — one-shot allows a single payment only, amount must equal `op.amount` | `create_payment_transaction` | `CorrectionCreditCreateTest.test_one_shot_prevents_second_payment` · `CorrectionDebitCreateTest.test_one_shot_prevents_second_payment` |
| `can_pay` flag | `False` on both proxies | class config | `CorrectionCreditCreateTest.test_can_pay_is_false` · `CorrectionDebitCreateTest.test_can_pay_is_false` |

### 5.6 Immutability — both

`source`, `destination`, `amount` (and `period`) **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`.

| Branch | Enforced by | Credit pinned by | Debit pinned by |
|--------|-------------|------------------|-----------------|
| `source` changed after save | `ImmutableMixin.save()` | `CorrectionCreditCreateTest.test_source_is_immutable` | `CorrectionDebitCreateTest.test_source_is_immutable` |
| `destination` changed after save | `ImmutableMixin.save()` | `CorrectionCreditCreateTest.test_destination_is_immutable` | `CorrectionDebitCreateTest.test_destination_is_immutable` |
| `amount` changed after save | `ImmutableMixin.save()` | `CorrectionCreditCreateTest.test_amount_is_immutable` | `CorrectionDebitCreateTest.test_amount_is_immutable` |

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **Person or Project** in the URL (Credit: `_dest_role = "url"`; Debit: `_source_role = "url"`) — `Operation.url_entity`.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- **Credit:** system is the only allowed source; a **Person or Project** is the only allowed destination — enforced at model (CC1/CC2) and transaction (CC13) layers.
- **Debit:** a **Person or Project** is the only allowed source; system is the only allowed destination — enforced at model (CD1/CD2) and transaction (CD13) layers.
- The real-entity fund's `balance` is derived exclusively from **payment-type** transactions (`balance_at`); the issuance tx never moves a balance.
- System is **virtual**: `can_pay` always returns `True`, so neither variant is ever blocked by fund balance (CC12/CD12). In particular, a **Correction Debit may drive a person's or project's fund into deficit** — this is intentional (admin tool for fixing ledger errors).
- Corrections carry **no category** and **no invoice/movements** — they touch only balances (CC15/CD15).

---

## 8. View / UI contract

| Concern | Correction Credit | Correction Debit |
|---------|-------------------|------------------|
| Create route | `POST/GET /<entity_pk>/correction-credit/create` → `OperationCreateView` | `POST/GET /<entity_pk>/correction-debit/create` → `OperationCreateView` |
| Source selection | locked to the **System** entity (`_source_role="system"`, resolved by `resolve_request`); no picker | the **Person or Project** from the URL (`_source_role="url"`); no picker |
| Destination selection | the **Person or Project** from the URL (`_dest_role="url"`); no secondary-entity field | locked to the **System** entity (`_dest_role="system"`); no picker |
| Category | hidden (no category) | hidden (no category) |
| Amount | raw `amount` POST field (`_compute_amount`); validated > 0 at model; never balance-gated | raw `amount` POST field (`_compute_amount`); validated > 0 at model; never balance-gated |
| POST parsing | `OperationDataValidator` — date format, description, category (n/a), `amount_paid` (n/a, forced 0) | same |
| List entry | **no standard dropdown entry** — admin-only routes | same |
| Detail | `operation_detail_view` — shows the operation total + settlement status + reversal action; the individual issuance/payment transactions are hidden (one-shot — two identical amounts would confuse users) | same |
| Reverse | `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (CC24/CC25) | `operation_reverse_view` — same guards (CD24/CD25) |

---

## 9. Branch catalog (all possible branches)

**Correction Credit — create validation:** CC1 source=system · CC2 dest=person/project · CC3 source active · CC4 dest active · CC5 source fund active · CC6 target fund active · CC7 amount>0 · CC8 officer staff · CC9 officer active · CC12 balance exempt · CC13 tx entity-type · CC14 tx op-type · CC15 no category

**Correction Credit — create effects:** CC16 issuance tx · CC17 payment tx · CC18 direction system→person/project · CC19 settled immediately · CC20 destination ▲ · CC21 system (virtual) ▼ · CC22 no invoice/movements

**Correction Credit — reverse validation:** CC24 not reversed · CC25 not a reversal · CC26 no explicit txs · CC27 no adjustments (n/a) · CC28 reason required (view)

**Correction Credit — reverse effects:** CC29 reversal record · CC30 original reversed · CC31 identity copied · CC32 issuance counter-tx · CC33 payment counter-tx · CC34 type preserved · CC35 reversal owns no txs · CC36 destination fund restored · CC37 settlement cleared · CC38 reason in description · CC39 differential invariant

**Correction Debit — create validation:** CD1 source=person/project · CD2 dest=system · CD3 source active · CD4 dest active · CD5 source fund active · CD6 target fund active · CD7 amount>0 · CD8 officer staff · CD9 officer active · CD12 balance exempt (may go into deficit) · CD13 tx entity-type · CD14 tx op-type · CD15 no category

**Correction Debit — create effects:** CD16 issuance tx · CD17 payment tx · CD18 direction person/project→system · CD19 settled immediately · CD20 source ▼ · CD21 system (virtual) ▲ · CD22 no invoice/movements

**Correction Debit — reverse validation:** CD24 not reversed · CD25 not a reversal · CD26 no explicit txs · CD27 no adjustments (n/a) · CD28 reason required (view)

**Correction Debit — reverse effects:** CD29 reversal record · CD30 original reversed · CD31 identity copied · CD32 issuance counter-tx · CD33 payment counter-tx · CD34 type preserved · CD35 reversal owns no txs · CD36 source fund restored · CD37 settlement cleared · CD38 reason in description · CD39 differential invariant

**pay / immutability (both):** BP1 `process_payment` no-op · BP2 `create_payment_transaction` blocked after create · IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| CC Tx creation + counts | `CorrectionCreditCreateTest.test_creates_issuance_and_payment_transactions` | CC16, CC17 |
| CC Tx direction | `CorrectionCreditCreateTest.test_transaction_funds_are_correct` | CC18 |
| CC Settlement | `CorrectionCreditCreateTest.test_is_fully_settled_after_creation` | CC19 |
| CC Fund ▲ (project/person) | `CorrectionCreditCreateTest.test_project_fund_increases_by_correction_amount` · `test_destination_accepts_person_entity` | CC20 |
| CC No category | `CorrectionCreditCreateTest.test_no_category_config` | CC15 |
| CC Source/dest validation | `CorrectionCreditCreateTest.test_source_must_be_system_entity` · `test_source_world_entity_raises_validation_error` · `test_destination_accepts_person_entity` · `test_destination_world_entity_raises_validation_error` | CC1, CC2 |
| CC Active entities | `CorrectionCreditCreateTest.test_source_must_be_active` · `test_source_fund_must_be_active` · `test_destination_must_be_active` | CC3–CC6 |
| CC Amount/officer | `CorrectionCreditCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` · `test_officer_user_must_be_staff` · `test_officer_must_be_active` | CC7–CC9 |
| CC Immutability | `CorrectionCreditCreateTest.test_source_is_immutable` · `test_destination_is_immutable` · `test_amount_is_immutable` | IM1–IM3 |
| CC One-shot / balance | `CorrectionCreditCreateTest.test_one_shot_prevents_second_payment` · `test_can_pay_is_false` · `test_check_balance_on_payment_is_disabled` | BP1, BP2, CC12 |
| CC Reverse happy path | `CorrectionCreditReversalTest.test_reverse_creates_reversal_operation` · `test_reverse_marks_original_as_reversed` · `test_reversal_is_reversal` · `test_reversal_inherits_amount_source_destination` | CC29–CC31 |
| CC Counter txs | `CorrectionCreditReversalTest.test_reverse_creates_counter_transactions` · `test_reverse_counter_transactions_flip_funds` · `test_reverse_counter_transactions_preserve_type` · `test_reversal_owns_no_transactions` | CC32–CC35 |
| CC Fund restored | `CorrectionCreditReversalTest.test_project_fund_restored_after_reversal` | CC36 |
| CC Settlement cleared | `CorrectionCreditReversalTest.test_reversal_clears_settlement_state` | CC37 |
| CC Reason in description | `CorrectionCreditReversalTest.test_reason_flows_to_reversal_description` | CC38 |
| CC Differential invariant | `CorrectionCreditReversalTest.test_create_then_reverse_leaves_world_unchanged` | CC39, CC37, CC21 |
| CC Reverse constraints | `CorrectionCreditReversalTest.test_cannot_reverse_already_reversed_operation` · `test_cannot_reverse_a_reversal` | CC24, CC25 |
| CD Tx creation + counts | `CorrectionDebitCreateTest.test_creates_issuance_and_payment_transactions` | CD16, CD17 |
| CD Tx direction | `CorrectionDebitCreateTest.test_transaction_funds_are_correct` | CD18 |
| CD Settlement | `CorrectionDebitCreateTest.test_is_fully_settled_after_creation` | CD19 |
| CD Fund ▼ (project/person) | `CorrectionDebitCreateTest.test_project_fund_decreases_by_correction_amount` · `test_source_accepts_person_entity` | CD20 |
| CD No category | `CorrectionDebitCreateTest.test_no_category_config` | CD15 |
| CD Source/dest validation | `CorrectionDebitCreateTest.test_source_accepts_person_entity` · `test_source_world_entity_raises_validation_error` · `test_source_system_entity_raises_validation_error` · `test_destination_must_be_system_entity` · `test_destination_world_entity_raises_validation_error` | CD1, CD2 |
| CD Active entities | `CorrectionDebitCreateTest.test_source_must_be_active` · `test_source_fund_must_be_active` · `test_destination_must_be_active` | CD3–CD6 |
| CD Amount/officer | `CorrectionDebitCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` · `test_officer_user_must_be_staff` · `test_officer_must_be_active` | CD7–CD9 |
| CD Immutability | `CorrectionDebitCreateTest.test_source_is_immutable` · `test_destination_is_immutable` · `test_amount_is_immutable` | IM1–IM3 |
| CD Balance exempt | `CorrectionDebitCreateTest.test_check_balance_on_payment_is_disabled` · `test_debit_succeeds_even_with_insufficient_balance` | CD12 |
| CD One-shot / can_pay | `CorrectionDebitCreateTest.test_one_shot_prevents_second_payment` · `test_can_pay_is_false` | BP1, BP2 |
| CD Reverse happy path | `CorrectionDebitReversalTest.test_reverse_creates_reversal_operation` · `test_reverse_marks_original_as_reversed` · `test_reversal_is_reversal` · `test_reversal_inherits_amount_source_destination` | CD29–CD31 |
| CD Counter txs | `CorrectionDebitReversalTest.test_reverse_creates_counter_transactions` · `test_reverse_counter_transactions_flip_funds` · `test_reverse_counter_transactions_preserve_type` · `test_reversal_owns_no_transactions` | CD32–CD35 |
| CD Fund restored | `CorrectionDebitReversalTest.test_project_fund_restored_after_reversal` | CD36 |
| CD Settlement cleared | `CorrectionDebitReversalTest.test_reversal_clears_settlement_state` | CD37 |
| CD Reason in description | `CorrectionDebitReversalTest.test_reason_flows_to_reversal_description` | CD38 |
| CD Differential invariant | `CorrectionDebitReversalTest.test_create_then_reverse_leaves_world_unchanged` | CD39, CD37, CD21 |
| CD Reverse constraints | `CorrectionDebitReversalTest.test_cannot_reverse_already_reversed_operation` · `test_cannot_reverse_a_reversal` | CD24, CD25 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** target **Person or Project** for Correction Credit (CC), source **Person or Project** for Correction Debit (CD); the System counterparty is excluded.

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` — Correction Credit (CC) | Target Person/Project | ▲ amount | — | — | — | `CORRECTION_CREDIT_ISSUANCE` (non-cash), `CORRECTION_CREDIT_PAYMENT` (cash, system → target) |
| `reverse` — Correction Credit (CC) | Target Person/Project | restored | — | — | — | counter-txs of both issuance and payment |
| `create` — Correction Debit (CD) | Source Person/Project | ▼ amount | — | — | — | `CORRECTION_DEBIT_ISSUANCE` (non-cash), `CORRECTION_DEBIT_PAYMENT` (cash, source → system) |
| `reverse` — Correction Debit (CD) | Source Person/Project | restored | — | — | — | counter-txs of both issuance and payment |

No standalone `pay`, adjustments, write-offs, or movements exist (one-shot).
