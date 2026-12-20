# Internal Transfer — Operation Contract

**Epic:** 10.1 — Miscellaneous One-Shot Operations
**Type:** One-shot, auto-settled
**Actions:** `create`, `reverse`
**Contract status:** v2 (widened) — all branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Internal Transfer** operation.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> Other operations follow the same structure — see [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md).

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.INTERNAL_TRANSFER` (`"INTERNAL_TRANSFER"`) | |
| Proxy class | `InternalTransferOperation` | |
| URL slug | `"internal-transfer"` | |
| Label | `"Internal Transfer"` | |
| Theme | `danger` / `bi-box-arrow-up-right` (inherited default — not overridden) | |
| Source role | `url` (must be an internal Person) | |
| Destination role | `post` (must be an internal Person, picked from secondary field) | |
| Registered in | `PROXY_MAP` | |

**Configuration flags**:

| Flag | Value | Meaning |
|------|-------|---------|
| `_issuance_transaction_type` | `INTERNAL_TRANSFER_ISSUANCE` | issuance tx created on save |
| `_payment_transaction_type` | `INTERNAL_TRANSFER_PAYMENT` | payment tx created on save (one-shot) |
| `_is_one_shot_operation` | `True` | payment fires at create; no standalone pay action |
| `can_pay` | `False` | `process_payment()` is a no-op |
| `is_partially_payable` | `False` | payment must equal amount (one-shot) |
| `max_payment_transaction_count` | `1` | exactly one payment tx ever |
| `check_balance_on_payment` | `False` (inherited default) | balance enforced by `clean_on_create()` at create, not per-payment (metadata/date edits do not re-check it) |
| `has_category` | `False` | no financial category |
| `has_repayment` | `False` | no repayment action |
| `has_invoice` | `False` | no invoice items / no inventory movements |

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy class + type-specific config + `clean()` (internal/source/dest/system-world guards) + `clean_on_create()` (balance) | |
| Destination picker (`get_related_entities` — all Persons except the URL person) | |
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
| One-shot payment tx creation + settlement (`amount_settled`, `is_fully_settled`) | `LinkedPaymentTransactionMixin` |
| Payer balance check at create, as of the operation date (via `fund.can_pay`) | |
| One-shot guard (single payment, amount == op.amount) | `LinkedPaymentTransactionMixin.create_payment_transaction()` |
| Reversal mechanics (clone, `reversal_of`, implicit tx reversal, guards) | `ReversableModel` + `Operation.reverse()` |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| `Transaction` model + `create()` (entity-type + operation-type guards) + `reverse()` | |
| `INTERNAL_TRANSFER_ISSUANCE` (non-virtual → non-virtual) | |
| `INTERNAL_TRANSFER_PAYMENT` (non-virtual → non-virtual, affects balance) | |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Person balance = incoming payment txs − outgoing payment txs | `Entity.balance` → `balance_at` |
| `is_internal` flag (both sides must be internal — VC1/VC2) | `Entity.is_internal` |
| `is_virtual` flag (system/world excluded — VC3/VC4) | `Entity.is_virtual` |
| Balance enforcement: `can_pay` only balance-checks real (non-virtual) internal funds | `Entity.can_pay` |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (generic, resolves URL person source + `post` person destination) | `OperationCreateView` |
| POST parsing/validation | `OperationDataValidator` |
| Reverse view (reason required) | `operation_reverse_view` |
| Detail view (aggregate amount + reversal action; per-transaction list hidden — one-shot) | `operation_detail_view` |
| URL: `/<pk>/<op_type>/create` | |
| URL: `/<pk>/reverse/` | |
| URL: `/<pk>/detail/` | |
| Templates | |

### 2.6 Tests

| Concern | Test file |
|---------|-----------|
| Create branches | |
| Reverse branches | |
| Coverage manifest (executable branch registry) | |

---

## 3. Money flow & entities

- **Source (payer):** the **internal Person** entity in the URL (`is_internal=True`). Its fund is the source fund and is **balance-checked at create** (VC12) against the balance on the **operation date**.
- **Destination (receiver):** an **internal Person** entity picked via the secondary field (`is_internal=True`). System and World are excluded on both sides (VC3/VC4).
- **Transaction flow** (both on create, source → destination):

> **Requirement — no virtual funds.** Neither the source nor the destination of an Internal Transfer may be a **virtual** entity (**System** or **World**) — virtual funds have no transferable internal balance, so transfers are strictly between **real internal funds**. Enforced at the model (VC3/VC4) and again at the transaction layer (VC15 — requires `not_virtual` on both sides).

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `INTERNAL_TRANSFER_ISSUANCE` | `source.fund → destination.fund` | none (issuance, not a payment type) |
| 2 | `INTERNAL_TRANSFER_PAYMENT` | `source.fund → destination.fund` | ▼ source by `amount`; ▲ destination by `amount` |

- **Payment source fund:** `self.source` (internal person)
- **Payment target fund:** `self.destination` (internal person)
---

## 4. Settlement model

Derived from `LinkedPaymentTransactionMixin` using payment-type transactions only:

| Property | After create | After reverse |
|----------|--------------|---------------|
| `amount_settled` | `== amount` | `0.00` |
| `total_settlable_amount` (`effective_amount`) | `== amount` (no adjustments) | unchanged |
| `amount_remaining_to_settle` | `0.00` | `== amount` |
| `is_fully_settled` | `True` | `False` |

Because the operation is one-shot and never adjustable, settlement is **immediate and terminal** — there is no standalone `pay` action.

---

## 5. Actions

### 5.1 `create`

Entry points: model `InternalTransferOperation.save()` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx, then payment tx).

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source is internal | `source.is_internal` | `ValidationError` | `"Internal Transfer source must be an internal entity."` | `clean()` | `InternalTransferCreateTest.test_non_internal_source_raises_validation_error` |
| VC2 | Destination is internal | `destination.is_internal` | `ValidationError` | `"Internal Transfer destination must be an internal entity."` | `clean()` | `InternalTransferCreateTest.test_non_internal_destination_raises_validation_error` |
| VC3 | Source not system/world | `not (source.is_system or source.is_world)` | `ValidationError` | `"Internal Transfer source cannot be a system or world entity."` | `clean()` | `InternalTransferCreateTest.test_system_entity_as_source_raises_validation_error` · `test_world_entity_as_source_raises_validation_error` |
| VC4 | Destination not system/world | `not (destination.is_system or destination.is_world)` | `ValidationError` | `"Internal Transfer destination cannot be a system or world entity."` | `clean()` | `InternalTransferCreateTest.test_system_entity_as_destination_raises_validation_error` · `test_world_entity_as_destination_raises_validation_error` |
| VC5 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `InternalTransferCreateTest.test_source_must_be_active` |
| VC6 | Destination entity active | `destination.active` | `ValidationError` | same as VC5 | `Operation.clean()` | `InternalTransferCreateTest.test_destination_must_be_active` |
| VC7 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | `InternalTransferCreateTest.test_source_fund_must_be_active` |
| VC8 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | merged with VC6 |
| VC9 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `InternalTransferCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| VC10 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `InternalTransferCreateTest.test_officer_user_must_be_staff` |
| VC11 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `InternalTransferCreateTest.test_officer_must_be_active` |
| VC12 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC14 | Balance checked at create (source pays) | `payment_source_fund.can_pay(amount, as_of=operation_date)` | `ValidationError` | `"Insufficient funds: source fund balance (%(balance)s) as of %(date)s is less than transfer amount (%(amount)s)."` | `Entity.can_pay` via `clean_on_create()` | `InternalTransferCreateTest.test_source_insufficient_balance_raises_validation_error` · `test_metadata_edit_succeeds_after_source_fund_is_drained` · `test_balance_check_dates.BackdatedCreationBalanceCheckTest.test_create_time_guard_uses_operation_date` |
| VC15 | Tx entity-type contract | `source.is_virtual == False` and `target.is_virtual == False` | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by VC1–VC4 (model clean blocks first) |
| VC16 | Tx operation-type allowed | document is `INTERNAL_TRANSFER` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by VC1–VC4 |
| VC17 | Source ≠ destination | distinct internal persons | `ValidationError` | `"Source and target funds must be different."` | `Transaction.clean()` + picker excludes URL person | structural (picker excludes the URL person — `InternalTransferGetRelatedEntitiesTest.test_excludes_url_entity_itself`) |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | Issuance tx created | 1 × `INTERNAL_TRANSFER_ISSUANCE`, amount `== op.amount`, `source → destination` | `LinkedIssuanceTransactionMixin.save()` | `InternalTransferCreateTest.test_creates_issuance_and_payment_transactions` |
| SC2 | Payment tx created | 1 × `INTERNAL_TRANSFER_PAYMENT`, amount `== op.amount`, `source → destination` | `LinkedPaymentTransactionMixin.save()` | same as SC1 |
| SC3 | Tx amounts equal op amount | both txs `amount == op.amount` | transaction creation | `InternalTransferCreateTest.test_transaction_amounts_equal_operation_amount` |
| SC4 | Tx fund direction | both txs `source=source`, `target=destination` | | `InternalTransferCreateTest.test_transaction_funds_are_correct` |
| SC5 | Fully settled immediately | `amount_settled == amount`, `remaining == 0`, `is_fully_settled` | `LinkedPaymentTransactionMixin` | `InternalTransferCreateTest.test_is_fully_settled_immediately` |
| SC6 | Source fund ▼ amount | `source.balance` decreases by `amount` | `Entity.balance_at` | `InternalTransferCreateTest.test_source_balance_decreases_after_transfer` |
| SC7 | Destination fund ▲ amount | `destination.balance` increases by `amount` | `Entity.balance_at` | `InternalTransferCreateTest.test_destination_balance_increases_after_transfer` |
| SC8 | No invoice / no movements | `has_invoice=False`; no invoice items; no movement lines | `has_invoice=False` | config flag (`has_invoice=False`); no ledger/movement machinery in `post_save_tasks` |

### 5.2 `reverse`

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `InternalTransferReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `InternalTransferReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No explicit txs to reverse | all txs are implicit (one-shot issuance + payment) | `ValidationError` (would require manual reversal) | `"You can't reverse this object as it has non-reversed transactions…"` | `ReversableModel._requires_transaction_reversal` + `Operation._implicit_reversable_transaction_types` | implied by successful reverse |
| VR4 | No non-reversed adjustments | n/a — Internal Transfer is not adjustable | never fails | — | `is_adjustable=False` | n/a |
| VR5 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `InternalTransferReversalTest.test_reverse_creates_reversal_operation` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `InternalTransferReversalTest.test_reverse_marks_original_as_reversed` |
| SR3 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `InternalTransferReversalTest.test_reverse_inherits_amount_source_destination` · `test_reversal_is_reversal` |
| SR4 | Counter-tx for issuance | `destination → source`, same amount, same type, `reversal_of=original` | `Transaction.reverse()` | `InternalTransferReversalTest.test_reverse_creates_counter_transactions` |
| SR5 | Counter-tx for payment | `destination → source`, same amount, same type, `reversal_of=original` | same as SR4 | `InternalTransferReversalTest.test_reverse_creates_counter_transactions` |
| SR6 | Counter-txs preserve type + amount | `counter.type == original.type`, `counter.amount == original.amount` | same as SR4 | `InternalTransferReversalTest.test_reverse_counter_transactions_flip_funds` · `test_reverse_counter_transactions_preserve_type` |
| SR7 | Reversal op owns no txs | `reversal.get_all_transactions().count() == 0` (save skips tx creation for reversals) | `LinkedIssuanceTransactionMixin.save()` | implied by counter-tx tests (reversal created via `reverse()`) |
| SR8 | Source + destination restored | both balances back to pre-create baseline | `balance_at` | `InternalTransferReversalTest.test_source_balance_restored_after_reversal` · `test_destination_balance_restored_after_reversal` |
| SR9 | Settlement state cleared | `amount_settled == 0`, `is_fully_settled == False` | `amount_settled` | `InternalTransferReversalTest.test_settlement_state_cleared_after_reversal` |
| SR10 | Reason flows to reversal | `reversal.description` contains the reason | `ReversableModel.reverse()` | `InternalTransferReversalTest.test_reversal_description_contains_reason` |
| SR11 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger) | whole engine | `InternalTransferReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.3 `pay` (one-shot guard)

There is **no standalone pay action** for Internal Transfer:

| Branch | Behavior | Enforced by | Pinned by test |
|--------|----------|-------------|----------------|
| `process_payment()` called | no-op (returns immediately — `can_pay=False`) | `process_payment` | n/a (covered by `can_pay=False`) |
| `create_payment_transaction()` called after create | `ValidationError` — one-shot allows a single payment only, amount must equal `op.amount` | `create_payment_transaction` | `InternalTransferCreateTest.test_one_shot_prevents_second_payment` |

### 5.4 Immutability

`source`, `destination`, `amount` (and `period`) **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`.

| Branch | Enforced by | Pinned by test |
|--------|-------------|----------------|
| `source` changed after save | `ImmutableMixin.save()` | `InternalTransferCreateTest.test_source_is_immutable` |
| `destination` changed after save | `ImmutableMixin.save()` | `InternalTransferCreateTest.test_destination_is_immutable` |
| `amount` changed after save | `ImmutableMixin.save()` | `InternalTransferCreateTest.test_amount_is_immutable` |

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **source person** (`_source_role = "url"`) — `Operation.url_entity`.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- **Requirement — no virtual funds.** A virtual entity (**System** or **World**) can never be the source or the destination of an Internal Transfer, because a virtual fund cannot own a transferable balance. Enforced at model `clean()` (VC3/VC4 — `"Internal Transfer source/destination cannot be a system or world entity."`) and again at the transaction layer (VC15 — requires `not_virtual` on both sides).
- Both sides must additionally be **internal** (VC1/VC2) — enforced at model `clean()`.
- `source.balance` / `destination.balance` are derived exclusively from **payment-type** transactions (`balance_at`); the issuance tx never moves a balance.
- The source fund is a **real internal fund** and is balance-checked at create (`clean_on_create()`, VC14) against the balance on the **operation date**. `check_balance_on_payment` stays `False` — the balance is guaranteed once at creation, and the one-shot payment then matches it exactly. Metadata/date edits do not re-run the balance check.
- Source ≠ destination is guaranteed structurally by the picker (which excludes the URL person) plus the `Transaction.clean()` guard (VC17).

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `POST/GET /<person_pk>/internal-transfer/create` → `OperationCreateView` |
| Source selection | the **internal Person** from the URL (`_source_role="url"`, resolved by `resolve_request`); no picker |
| Destination selection | an **internal Person** picked from the secondary field (`_dest_role="post"`); `get_related_entities` returns all Person entities except the URL person (internal-ness enforced at model `clean()`) |
| Category | hidden (no category) |
| Amount | raw `amount` POST field (`_compute_amount`); validated > 0 at model; balance-checked as of the operation date at create (VC14) |
| POST parsing | `OperationDataValidator` — date format, description, category (n/a), `amount_paid` (n/a, forced 0) |
| List entry | "Internal Transfer" link |
| Detail | `operation_detail_view` — shows the operation total + settlement status + reversal action; the individual issuance/payment transactions are hidden (one-shot — two identical amounts would confuse users) |
| Reverse | `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source internal · VC2 dest internal · VC3 source not system/world · VC4 dest not system/world · VC5 source active · VC6 dest active · VC7 source fund active · VC8 target fund active · VC9 amount>0 · VC10 officer staff · VC11 officer active · VC14 balance checked at operation date (`clean_on_create`) · VC15 tx entity-type · VC16 tx op-type · VC17 source≠destination

**create — effects:** SC1 issuance tx · SC2 payment tx · SC3 amounts equal · SC4 direction source→destination · SC5 settled immediately · SC6 source ▼ · SC7 destination ▲ · SC8 no invoice/movements

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no explicit txs · VR4 no adjustments (n/a) · VR5 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 identity copied · SR4 issuance counter-tx · SR5 payment counter-tx · SR6 type/amount preserved · SR7 reversal owns no txs · SR8 source+destination restored · SR9 settlement cleared · SR10 reason in description · SR11 differential invariant

**pay / immutability:** BP1 `process_payment` no-op · BP2 `create_payment_transaction` blocked after create · IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| Tx creation + counts | `InternalTransferCreateTest.test_creates_issuance_and_payment_transactions` | SC1, SC2 |
| Tx direction | `InternalTransferCreateTest.test_transaction_funds_are_correct` | SC4 |
| Tx amounts equal op amount | `InternalTransferCreateTest.test_transaction_amounts_equal_operation_amount` | SC3 |
| Settlement (create) | `InternalTransferCreateTest.test_is_fully_settled_immediately` | SC5 |
| Source internal / non-virtual | `InternalTransferCreateTest.test_non_internal_source_raises_validation_error`, `test_system_entity_as_source_raises_validation_error`, `test_world_entity_as_source_raises_validation_error` | VC1, VC3 |
| Destination internal / non-virtual | `InternalTransferCreateTest.test_non_internal_destination_raises_validation_error`, `test_system_entity_as_destination_raises_validation_error`, `test_world_entity_as_destination_raises_validation_error` | VC2, VC4 |
| Active entities (source + fund + dest) | `InternalTransferCreateTest.test_source_must_be_active`, `test_source_fund_must_be_active`, `test_destination_must_be_active` | VC5–VC8 |
| Balance check | `InternalTransferCreateTest.test_source_insufficient_balance_raises_validation_error` | VC14 |
| Amount | `InternalTransferCreateTest.test_amount_zero_raises_validation_error`, `test_amount_negative_raises_validation_error` | VC9 |
| Officer | `InternalTransferCreateTest.test_officer_user_must_be_staff`, `test_officer_must_be_active` | VC10, VC11 |
| Immutability | `InternalTransferCreateTest.test_source_is_immutable`, `test_destination_is_immutable`, `test_amount_is_immutable` | IM1–IM3 |
| One-shot guard | `InternalTransferCreateTest.test_one_shot_prevents_second_payment` | BP2 |
| Source ▼ / destination ▲ | `InternalTransferCreateTest.test_source_balance_decreases_after_transfer`, `test_destination_balance_increases_after_transfer` | SC6, SC7 |
| Reverse happy path | `InternalTransferReversalTest.test_reverse_creates_reversal_operation`, `test_reverse_marks_original_as_reversed`, `test_reverse_inherits_amount_source_destination` | SR1–SR3 |
| Counter txs | `InternalTransferReversalTest.test_reverse_creates_counter_transactions`, `test_reverse_counter_transactions_flip_funds`, `test_reverse_counter_transactions_preserve_type` | SR4–SR7 |
| Reverse constraints | `InternalTransferReversalTest.test_cannot_reverse_already_reversed_operation`, `test_cannot_reverse_a_reversal` | VR1, VR2 |
| Balance restored | `InternalTransferReversalTest.test_source_balance_restored_after_reversal`, `test_destination_balance_restored_after_reversal` | SR8 |
| Settlement cleared after reverse | `InternalTransferReversalTest.test_settlement_state_cleared_after_reversal` | SR9 |
| Reason in reversal description | `InternalTransferReversalTest.test_reversal_description_contains_reason` | SR10 |
| Differential invariant | `InternalTransferReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR11 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** source **Person** (url) and destination **Person** (post) — both internal.

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Source Person | ▼ amount | — | — | — | `INTERNAL_TRANSFER_ISSUANCE` (non-cash), `INTERNAL_TRANSFER_PAYMENT` (cash, source → destination) |
| `create` | Destination Person | ▲ amount | — | — | — | same payment tx |
| `reverse` | Source Person | restored | — | — | — | counter-txs of both issuance and payment |
| `reverse` | Destination Person | restored | — | — | — | same counter payment tx |

No standalone `pay`, adjustments, write-offs, or movements exist (one-shot).
