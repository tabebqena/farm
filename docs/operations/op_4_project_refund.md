# Project Refund — Operation Contract

**Epic:** 9.2 — Project Capital Operations
**Type:** One-shot, auto-settled
**Actions:** `create`, `reverse`
**Contract status:** v2 (widened) — all branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Project Refund** operation.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> Other operations follow the same structure — see [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md).

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.PROJECT_REFUND` (`"PROJECT_REFUND"`) | |
| Proxy class | `ProjectRefundOperation` | |
| URL slug | `"project-refunding"` | |
| Label | `"Project Refund"` | |
| Theme | `success` / `bi-box-arrow-in-down` | |
| Source role | `post` (must be a Project, picked from secondary field) | |
| Destination role | `url` (must be a Person) | |
| Registered in | `PROXY_MAP` | |

**Configuration flags**:

| Flag | Value | Meaning |
|------|-------|---------|
| `_issuance_transaction_type` | `PROJECT_REFUND_ISSUANCE` | issuance tx created on save |
| `_payment_transaction_type` | `PROJECT_REFUND_PAYMENT` | payment tx created on save (one-shot) |
| `_is_one_shot_operation` | `True` | payment fires at create; no standalone pay action |
| `can_pay` | `False` | `process_payment()` is a no-op |
| `is_partially_payable` | `False` | payment must equal amount (one-shot) |
| `max_payment_transaction_count` | `1` | exactly one payment tx ever |
| `check_balance_on_payment` | `False` (inherited default) | balance + investment-cap enforced by `clean_on_create()` at create, not per-payment (metadata/date edits do not re-check them) |
| `has_category` | `False` | no financial category |
| `has_repayment` | `False` | no repayment action |
| `has_invoice` | `False` | no invoice items / no inventory movements |

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy class + type-specific config + `clean_source`/`clean_destination` + `clean()` (shareholder) + `clean_on_create()` (balance, net-funded cap) | |
| Project picker (`get_related_entities` — projects the URL person is a shareholder of) | |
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
| Payer balance check + net-funded cap at create | |
| One-shot guard (single payment, amount == op.amount) | `LinkedPaymentTransactionMixin.create_payment_transaction()` |
| Reversal mechanics (clone, `reversal_of`, implicit tx reversal, guards) | `ReversableModel` + `Operation.reverse()` |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| `Transaction` model + `create()` (entity-type + operation-type guards) + `reverse()` | |
| `PROJECT_REFUND_ISSUANCE` (project → shareholder) | |
| `PROJECT_REFUND_PAYMENT` (project → shareholder, affects balance) | |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Person balance = incoming payment txs − outgoing payment txs | `Entity.balance` → `balance_at` |
| Payables / receivables (one-shot nets to zero — SC10) | `Entity.payables`, `Entity.receivables` |
| Balance enforcement: `can_pay` only balance-checks real (non-virtual) internal funds | `Entity.can_pay` |
| Role flags `is_person` / `is_project` | `is_person`, `is_project` |
| Active-shareholder relationship (used by `clean()` + picker) | `Stakeholder` + `StakeholderRole.SHAREHOLDER` |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (generic, resolves `post` project source + URL person destination) | `OperationCreateView` |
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

- **Source (payer):** the **Project** entity selected via the secondary field (`is_project=True`). Its fund is the source fund and is **balance-checked at create** (VC12) against the balance on the **operation date**.
- **Destination (receiver):** the **Person** (shareholder) entity in the URL (`is_person=True`). It must be a registered **active shareholder** of the source project (VC16), and the refund is capped by the shareholder's **net funded amount** into that project (VC17).
- **Transaction flow** (both on create, project → person):

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `PROJECT_REFUND_ISSUANCE` | `project.fund → person.fund` | none (issuance, not a payment type) |
| 2 | `PROJECT_REFUND_PAYMENT` | `project.fund → person.fund` | ▼ project by `amount`; ▲ shareholder by `amount` |

- **Payment source fund:** `self.source` (project)
- **Payment target fund:** `self.destination` (shareholder person)
---

## 4. Settlement model

Derived from `LinkedPaymentTransactionMixin` using payment-type transactions only:

| Property | After create | After reverse |
|----------|--------------|---------------|
| `amount_settled` | `== amount` | `0.00` |
| `total_settlable_amount` (`effective_amount`) | `== amount` (no adjustments) | unchanged |
| `amount_remaining_to_settle` | `0.00` | `== amount` |
| `is_fully_settled` | `True` | `False` |

Because the operation is one-shot and never adjustable, settlement is **immediate and terminal** — there is no standalone `pay` action. The immediate payment settles the issuance, so **payables/receivables net to zero** at all times (SC10/SR12).

---

## 5. Actions

### 5.1 `create`

Entry points: model `ProjectRefundOperation.save()` (tests) or `Operation.create()` (view). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx, then payment tx).

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source is Project | `source.is_project` | `ValidationError` | `"Project Refund source must be a Project entity."` | `clean_source` | `ProjectRefundCreateTest.test_source_must_be_project_entity` |
| VC2 | Destination is Person | `destination.is_person` | `ValidationError` | `"Project Refund destination must be a Person entity."` | `clean_destination` | `ProjectRefundCreateTest.test_destination_must_be_person_entity` |
| VC3 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `ProjectRefundCreateTest.test_source_entity_must_be_active` |
| VC4 | Destination entity active | `destination.active` | `ValidationError` | same as VC3 | `Operation.clean()` | `ProjectRefundCreateTest.test_destination_entity_must_be_active` |
| VC5 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | `ProjectRefundCreateTest.test_source_fund_must_be_active` |
| VC6 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | merged with VC4 |
| VC7 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `ProjectRefundCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| VC8 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `ProjectRefundCreateTest.test_officer_user_must_be_staff` |
| VC9 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `ProjectRefundCreateTest.test_officer_must_be_active` |
| VC10 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC12 | Balance checked at create (project pays) | `payment_source_fund.can_pay(amount, as_of=operation_date)` | `ValidationError` | `"Insufficient project funds: balance is %(balance)s as of %(date)s, cannot refund %(amount)s."` | `Entity.can_pay` via `clean_on_create()` | `ProjectRefundCreateTest.test_amount_exceeding_project_balance_raises_error` · `test_metadata_edit_succeeds_after_project_fund_is_drained` |
| VC13 | Tx entity-type contract | `source.is_project` and `target.is_person` | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by VC1/VC2 (model clean blocks first) |
| VC14 | Tx operation-type allowed | document is `PROJECT_REFUND` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by VC1/VC2 |
| VC15 | Source ≠ target | project ≠ person | always true | `"Source and target funds must be different."` | `Transaction.clean()` | structural (project ≠ person) |
| VC16 | Destination is active shareholder of source | an active `StakeholderRole.SHAREHOLDER` link exists from the source project to the destination | `ValidationError` | `"The refund destination must be a registered shareholder of the project."` | | `ProjectRefundCreateTest.test_destination_must_be_shareholder_of_source_project` |
| VC17 | Refund ≤ net funded by shareholder | `amount <= total_funded − total_refunded` (unreversed `PROJECT_FUNDING` − unreversed `PROJECT_REFUND` for this project↔person pair) | `ValidationError` | `"Refund amount %(amount)s exceeds the net amount funded (%(net_refundable)s) by this shareholder."` | `clean_on_create()` | `ProjectRefundCreateTest.test_amount_exceeding_shareholder_funded_amount_raises_error` · `test_partial_refund_then_second_refund_exceeding_net_raises_error` · `test_amount_equal_to_funded_amount_succeeds` · `test_metadata_edit_succeeds_after_project_fund_is_drained` |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | Issuance tx created | 1 × `PROJECT_REFUND_ISSUANCE`, amount `== op.amount`, `project → person` | `LinkedIssuanceTransactionMixin.save()` | `ProjectRefundCreateTest.test_creates_issuance_and_payment_transactions` |
| SC2 | Payment tx created | 1 × `PROJECT_REFUND_PAYMENT`, amount `== op.amount`, `project → person` | `LinkedPaymentTransactionMixin.save()` | same as SC1 |
| SC3 | Tx amounts equal op amount | both txs `amount == op.amount` | transaction creation | `ProjectRefundCreateTest.test_transaction_amounts_match_operation` |
| SC4 | Tx fund direction | both txs `source=project`, `target=person` | | `ProjectRefundCreateTest.test_transaction_funds_are_correct` |
| SC5 | Fully settled immediately | `amount_settled == amount`, `remaining == 0`, `is_fully_settled` | `LinkedPaymentTransactionMixin` | `ProjectRefundCreateTest.test_is_fully_settled_after_creation` |
| SC6 | Project fund ▼ amount | `project.balance` decreases by `amount` | `Entity.balance_at` | `ProjectRefundCreateTest.test_project_fund_decreases_after_refund` |
| SC7 | Shareholder fund ▲ amount | `person.balance` increases by `amount` | `Entity.balance_at` | `ProjectRefundCreateTest.test_shareholder_fund_increases_after_refund` |
| SC8 | No invoice / no movements | `has_invoice=False`; no invoice items; no movement lines | `has_invoice=False` | config flag (`has_invoice=False`); no ledger/movement machinery in `post_save_tasks` |
| SC10 | Payables/receivables net zero | immediate tles the issuance → `project.payables == 0`, `shareholder.receivables == 0` | one-shot auto-settlement | `ProjectRefundCreateTest.test_create_leaves_payables_receivables_zero` |

### 5.2 `reverse`

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `ProjectRefundReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `ProjectRefundReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No explicit txs to reverse | all txs are implicit (one-shot issuance + payment) | `ValidationError` (would require manual reversal) | `"You can't reverse this object as it has non-reversed transactions…"` | `ReversableModel._requires_transaction_reversal` + `Operation._implicit_reversable_transaction_types` | implied by successful reverse |
| VR4 | No non-reversed adjustments | n/a — Project Refund is not adjustable | never fails | — | `is_adjustable=False` | n/a |
| VR5 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `ProjectRefundReversalTest.test_reverse_creates_reversal_operation` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `ProjectRefundReversalTest.test_reverse_marks_original_as_reversed` |
| SR3 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `ProjectRefundReversalTest.test_reverse_inherits_amount_source_destination` |
| SR4 | Counter-tx for issuance | `person → project`, same amount, same type, `reversal_of=original` | `Transaction.reverse()` | `ProjectRefundReversalTest.test_reverse_creates_counter_transactions` |
| SR5 | Counter-tx for payment | `person → project`, same amount, same type, `reversal_of=original` | same as SR4 | `ProjectRefundReversalTest.test_reverse_creates_counter_transactions` |
| SR6 | Counter-txs preserve type + amount | `counter.type == original.type`, `counter.amount == original.amount` | same as SR4 | `ProjectRefundReversalTest.test_reverse_counter_transactions_flip_funds` · `test_reverse_counter_transactions_preserve_type` |
| SR7 | Reversal op owns no txs | `reversal.get_all_transactions().count() == 0` (save skips tx creation for reversals) | `LinkedIssuanceTransactionMixin.save()` | implied by counter-tx tests (reversal created via `reverse()`) |
| SR8 | Project + shareholder restored | `project.balance` and `person.balance` back to pre-create baseline | `balance_at` | `ProjectRefundReversalTest.test_project_fund_restored_after_reversal` · `test_shareholder_fund_restored_after_reversal` |
| SR9 | Settlement state cleared | `amount_settled == 0`, `is_fully_settled == False` | `amount_settled` | `ProjectRefundReversalTest.test_reversal_clears_settlement_state` |
| SR10 | Reason flows to reversal | `reversal.description` contains the reason | `ReversableModel.reverse()` | `ProjectRefundReversalTest.test_reason_flows_to_reversal_description` |
| SR11 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger) | whole engine | `ProjectRefundReversalTest.test_create_then_reverse_leaves_world_unchanged` |
| SR12 | Payables/receivables stay zero | reversal mirrors must not leak into the buckets → both remain `0.00` | one-shot auto-settlement | `ProjectRefundReversalTest.test_reverse_leaves_payables_receivables_zero` |

### 5.3 `pay` (one-shot guard)

There is **no standalone pay action** for Project Refund:

| Branch | Behavior | Enforced by | Pinned by test |
|--------|----------|-------------|----------------|
| `process_payment()` called | no-op (returns immediately — `can_pay=False`) | `process_payment` | n/a (covered by `can_pay=False`) |
| `create_payment_transaction()` called after create | `ValidationError` — one-shot allows a single payment only, amount must equal `op.amount` | `create_payment_transaction` | `ProjectRefundCreateTest.test_one_shot_prevents_second_payment` |

### 5.4 Immutability

`source`, `destination`, `amount` (and `period`) **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`.

| Branch | Enforced by | Pinned by test |
|--------|-------------|----------------|
| `source` changed after save | `ImmutableMixin.save()` | `ProjectRefundCreateTest.test_source_is_immutable` |
| `destination` changed after save | `ImmutableMixin.save()` | `ProjectRefundCreateTest.test_destination_is_immutable` |
| `amount` changed after save | `ImmutableMixin.save()` | `ProjectRefundCreateTest.test_amount_is_immutable` |

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **destination shareholder person** (`_dest_role = "url"`) — `Operation.url_entity`.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- Project is the only allowed source; person (shareholder) the only allowed destination — enforced at model (VC1/VC2/VC16) and transaction (VC13) layers.
- The destination must be a registered **active shareholder** of the source project (VC16) — enforced in `clean()` via the project's `stakeholders` relation.
- Refunds are capped by the shareholder's **net funded amount** into the project (VC17) — computed in `clean_on_create()` as unreversed `PROJECT_FUNDING` minus unreversed `PROJECT_REFUND` for the project↔person pair.
- `project.balance` / `person.balance` are derived exclusively from **payment-type** transactions (`balance_at`); the issuance tx never moves a balance.
- The project fund is a **real internal fund** and is balance-checked at create (`clean_on_create()`, VC12) against the balance on the **operation date**. `check_balance_on_payment` stays `False` — the balance + cap are guaranteed once at creation, and the one-shot payment then matches it exactly. Metadata/date edits do not re-run the check.
- Project Refund is the mirror of Project Funding (PF): PF moves `person → project` (funder pays), PR moves `project → person` (project pays, capped by net funded).

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `POST/GET /<person_pk>/project-refunding/create` → `OperationCreateView` |
| Source selection | a **Project** picked from the secondary field (`_source_role="post"`); `get_related_entities` returns the projects for which the URL person is an active shareholder |
| Destination selection | the **Person (shareholder)** from the URL (`_dest_role="url"`, resolved by `resolve_request`); no picker |
| Category | hidden (no category) |
| Amount | raw `amount` POST field (`_compute_amount`); validated > 0 at model; balance-checked as of the operation date at create (VC12/VC17) |
| POST parsing | `OperationDataValidator` — date format, description, category (n/a), `amount_paid` (n/a, forced 0) |
| List entry | "Project Refund" link (template label text) |
| Detail | `operation_detail_view` — shows the operation total + settlement status + reversal action; the individual issuance/payment transactions are hidden (one-shot — two identical amounts would confuse users) |
| Reverse | `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source=project · VC2 dest=person · VC3 source active · VC4 dest active · VC5 source fund active · VC6 target fund active · VC7 amount>0 · VC8 officer staff · VC9 officer active · VC12 balance checked at operation date (`clean_on_create`) · VC13 tx entity-type · VC14 tx op-type · VC15 source≠target · VC16 dest is active shareholder of source · VC17 refund ≤ net funded

**create — effects:** SC1 issuance tx · SC2 payment tx · SC3 amounts equal · SC4 direction project→person · SC5 settled immediately · SC6 project ▼ · SC7 shareholder ▲ · SC8 no invoice/movements · SC10 payables/receivables net zero

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no explicit txs · VR4 no adjustments (n/a) · VR5 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 identity copied · SR4 issuance counter-tx · SR5 payment counter-tx · SR6 type/amount preserved · SR7 reversal owns no txs · SR8 project+shareholder restored · SR9 settlement cleared · SR10 reason in description · SR11 differential invariant · SR12 payables/receivables stay zero

**pay / immutability:** BP1 `process_payment` no-op · BP2 `create_payment_transaction` blocked after create · IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| Tx creation + counts | `ProjectRefundCreateTest.test_creates_issuance_and_payment_transactions` | SC1, SC2 |
| Tx amounts | `ProjectRefundCreateTest.test_transaction_amounts_match_operation` | SC3 |
| Tx direction | `ProjectRefundCreateTest.test_transaction_funds_are_correct` | SC4 |
| Settlement | `ProjectRefundCreateTest.test_is_fully_settled_after_creation` | SC5 |
| Payables/receivables | `ProjectRefundCreateTest.test_create_leaves_payables_receivables_zero` | SC10 |
| Source/dest validation | `ProjectRefundCreateTest.test_source_must_be_project_entity` · `test_destination_must_be_person_entity` | VC1, VC2 |
| Shareholder check | `ProjectRefundCreateTest.test_destination_must_be_shareholder_of_source_project` | VC16 |
| Active entities | `ProjectRefundCreateTest.test_source_entity_must_be_active` · `test_source_fund_must_be_active` · `test_destination_entity_must_be_active` | VC3–VC6 |
| Amount | `ProjectRefundCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` | VC7 |
| Balance check | `ProjectRefundCreateTest.test_amount_exceeding_project_balance_raises_error` · `test_metadata_edit_succeeds_after_project_fund_is_drained` | VC12 |
| Net-funded cap | `ProjectRefundCreateTest.test_amount_exceeding_shareholder_funded_amount_raises_error` · `test_partial_refund_then_second_refund_exceeding_net_raises_error` · `test_amount_equal_to_funded_amount_succeeds` | VC17 |
| Officer | `ProjectRefundCreateTest.test_officer_user_must_be_staff` · `test_officer_must_be_active` | VC8, VC9 |
| Immutability | `ProjectRefundCreateTest.test_source_is_immutable` · `test_destination_is_immutable` · `test_amount_is_immutable` | IM1–IM3 |
| One-shot guard | `ProjectRefundCreateTest.test_one_shot_prevents_second_payment` | BP2 |
| Project ▼ / shareholder ▲ | `ProjectRefundCreateTest.test_project_fund_decreases_after_refund` · `test_shareholder_fund_increases_after_refund` | SC6, SC7 |
| Reverse happy path | `ProjectRefundReversalTest.test_reverse_creates_reversal_operation` · `test_reverse_marks_original_as_reversed` · `test_reverse_inherits_amount_source_destination` | SR1–SR3 |
| Counter txs | `ProjectRefundReversalTest.test_reverse_creates_counter_transactions` · `test_reverse_counter_transactions_flip_funds` · `test_reverse_counter_transactions_preserve_type` | SR4–SR7 |
| Reverse constraints | `ProjectRefundReversalTest.test_cannot_reverse_already_reversed_operation` · `test_cannot_reverse_a_reversal` | VR1, VR2 |
| Balance restored | `ProjectRefundReversalTest.test_project_fund_restored_after_reversal` · `test_shareholder_fund_restored_after_reversal` | SR8 |
| Payables/receivables through reversal | `ProjectRefundReversalTest.test_reverse_leaves_payables_receivables_zero` | SR12 |
| Settlement cleared | `ProjectRefundReversalTest.test_reversal_clears_settlement_state` | SR9 |
| Reason in description | `ProjectRefundReversalTest.test_reason_flows_to_reversal_description` | SR10 |
| Differential invariant | `ProjectRefundReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR11, SR9 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** source **Project** (payer), destination **Person** (shareholder receiver).

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Project (source) | ▼ amount | — (net 0: issuance ▲, payment ▼) | — | — | `PROJECT_REFUND_ISSUANCE` (payables ▲), `PROJECT_REFUND_PAYMENT` (payables ▼, cash ▼) |
| `create` | Person (destination) | ▲ amount | — | — (net 0: issuance ▲, payment ▼) | — | same issuance and payment txs |
| `reverse` | Project (source) | restored | — (net 0; both counter-txs cancel) | — | — | counter-txs of issuance and payment |
| `reverse` | Person (destination) | restored | — | — (net 0; both counter-txs cancel) | — | same counter-txs |

The immediate payment settles the issuance, so obligations net to zero after create and after reverse.
