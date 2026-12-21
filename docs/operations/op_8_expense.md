# Expense — Operation Contract

**Epic:** 11.3 — Payable Operations
**Type:** Multi-stage, partially payable, category-required
**Actions:** `create`, `pay`, `adjust`, `adjust-lines`, `reverse`
**Contract status:** v4 (line-itemized + line changes) — the expense is created from one or more line items (a description, category and amount each); the operation amount is the sum of its lines and each line carries its own category. After creation, lines can be added, have their effective amount changed, or be removed through `ExpenseLineAdjustment` (one line change → one linked `Adjustment`). All branches recorded, business logic registered, test coverage mapped.

> **Primary source of contract.** This document is the authoritative contract for the **Expense** operation.
> Every clause below names its implementing code (model → mixin → transaction → view) and its pinning test — as plain names, never links, so renames do not break the spec.
> Where code and spec disagree, the spec states the *intended* behavior — fix the code, not the spec.
> Other operations follow the same structure — see [`_OPERATION_SPEC_TEMPLATE.md`](_OPERATION_SPEC_TEMPLATE.md) and
> [`op_1_cash_injection.md`](op_1_cash_injection.md) for a fully worked example.

**Concept:** Records an obligation to pay for a service or product purchased from an unregistered (world) vendor. The expense is created from one or more **line items** (`ExpenseLine` — a description, a `FinancialCategory` and an amount each); the operation amount is the sum of its lines, so related low-amount expenses are recorded and paid as a single obligation. After creation the line set can still change through **`ExpenseLineAdjustment`** (add a line, change a line's effective amount, remove a line): each change records its own line-level row linked 1:1 to an accounting `Adjustment`, so the immutable operation `amount` and the line's base `amount` stay untouched while `effective_amount`, payables and reports move through the adjustment. The destination is always the **World** entity and the issuance is **unguarded** — the project payables increase by the issuance amount, and only the individual payments are balance-guarded.

---

## 1. Identity

| Field | Value | Defined in |
|-------|-------|-----------|
| Operation type | `OperationType.EXPENSE` (`"EXPENSE"`) | |
| Proxy class | `ExpenseOperation` | |
| URL slug | `"expense"` | |
| Label | `"Expense Issuance"` | |
| Theme | n/a (not defined on the proxy) | — |
| Source role | `url` (must be a Project) | |
| Destination role | `world` | |
| Registered in | `PROXY_MAP` | |

**Configuration flags**:

| Flag | Value | Meaning |
|------|-------|---------|
| `_issuance_transaction_type` | `EXPENSE_ISSUANCE` | issuance tx created on save (obligation record) |
| `_payment_transaction_type` | `EXPENSE_PAYMENT` | payment tx created via the standalone `pay` action |
| `_is_one_shot_operation` | `False` | no auto-payment on create; payments happen later via **pay** |
| `can_pay` | `True` | `process_payment()` / `create_payment_transaction()` are active |
| `is_partially_payable` | `True` | multiple partial payments allowed |
| `max_payment_transaction_count` | `-1` | unlimited number of payment txs |
| `check_balance_on_payment` | `True` | each payment is guarded against the project fund balance on its payment date |
| `has_category` | `False` | no operation-level category — each expense line carries its own |
| `has_repayment` | `False` | no repayment action |
| `has_invoice` | `False` | no invoice items / no inventory movements (lines are not invoice items) |
| `is_adjustable` / `is_items_adjustable` | `True` / `False` | amount-adjustable; no item-level adjustment |

---

## 2. Registered business logic (contract map)

The tables below **register every file that implements this operation**. The spec is the primary source of contract; each row names the code that must honor it (plain names, no links).

### 2.1 Model / config layer

| Concern | Implementing code |
|---------|-------------------|
| Proxy class + type-specific config + `clean_source`/`clean_destination` | |
| Expense line model (`ExpenseLine`: description, category, amount; immutability; positivity; `effective_amount`) | `apps/app_operation/models/expense_line.py` |
| Line formset (`ExpenseLineForm` / `ExpenseLineFormSet`) and line-change forms | `apps/app_operation/forms.py` |
| Line-change document (`ExpenseLineAdjustment` / `ExpenseLineAdjustmentKind`; add / edit / remove; atomic batches; shared `LineAdjustmentMixin` lifecycle) | `apps/app_adjustment/models.py` |
| Uniform line-change service (`apply_line_changes`; shared across Purchase/Sale/Expense) | `apps/app_adjustment/services.py` |
| Expense line correction account types (`EXPENSE_ITEM_CORRECTION_INCREASE` / `EXPENSE_ITEM_CORRECTION_DECREASE`) | `apps/app_adjustment/models.py` |
| Proxy registry / URL→class resolution | |
| Shared `Operation` engine (`clean`, `save`, `create`, `reverse`, `resolve_request`, period assignment, category FK enforcement, reversable tx types) | |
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
| Standalone payment + per-payment balance guard + settlement | `LinkedPaymentTransactionMixin` |
| Reversal mechanics (clone, `reversal_of`, implicit tx reversal, guards) | `ReversableModel` + `Operation.reverse()` |
| Adjustable effective amount | `AdjustableMixin` |

### 2.3 Transaction layer

| Concern | Implementing code |
|---------|-------------------|
| `Transaction` model + `create()` (entity-type + operation-type guards) + `reverse()` | |
| `EXPENSE_ISSUANCE` (project → world, non-cash, payables ▲) | |
| `EXPENSE_PAYMENT` (project → world, cash, payables ▼) | |
| `EXPENSE_ADJUSTMENT_INCREASE` (project → world, non-cash, payables ▲) | |
| `EXPENSE_ADJUSTMENT_DECREASE` (world → project, non-cash, payables ▼) | |

### 2.4 Entity / balance layer

| Concern | Implementing code |
|---------|-------------------|
| Project payables = issuance/adjustment-increase txs − payment/adjustment-decrease txs | `Entity.payables` → `payables_at` |
| Project receivables (unaffected by Expense) | `Entity.receivables` → `receivables_at` |
| World (virtual) never balance-checked | `Entity.can_pay` |
| Entry floor (`start_date`, else creation date) + books lock (`locked_through`) | `Entity.entry_floor` / `Entity.validate_writable_date` |

### 2.5 View / UI layer

| Concern | Implementing code |
|---------|-------------------|
| Create view (generic, resolves URL project source + world destination, category dropdown) | `OperationCreateView` |
| POST parsing/validation (date, description, category, amount) | `OperationDataValidator` |
| Amount computation (sum of the submitted line totals, read-only field — no raw amount input) | `_compute_amount` |
| Category passed into `Operation.create()` | |
| Standalone pay view | `record_transaction_payment` |
| Adjust view (accounting adjustment for PURCHASE/SALE/EXPENSE) | `record_accounting_adjustment` |
| Add/edit/remove line views (expense line adjustments) | `ExpenseLineAddView`, `ExpenseLineEditView`, `ExpenseLineRemoveView`, `expense_line_add`, `expense_line_edit`, `expense_line_remove` |
| Reverse view (reason required) | `operation_reverse_view` |
| Detail view (transactions + settlement + effective line amounts + reversal button) | `operation_detail_view` |
| URL: `/<pk>/<op_type>/create` | |
| URL: `/<pk>/expense/lines/add/` | |
| URL: `/<pk>/expense/lines/<line_pk>/edit/` | |
| URL: `/<pk>/expense/lines/<line_pk>/remove/` | |
| URL: `payment/<pk>/create` (pay) | |
| URL: `/<pk>/adjustment-create` (adjust) | |
| URL: `/<pk>/detail/` | |
| URL: `/<pk>/reverse/` | |
| Templates | |

### 2.6 Tests

| Concern | Test file |
|---------|-----------|
| Create branches | |
| Pay branches | |
| Reverse branches | |
| Adjust branches (shared Purchase/Sale/Expense engine) | |
| Coverage manifest (executable branch registry) | |

---

## 3. Money flow & entities

- **Source (payer):** the **Project** entity in the URL (`is_project=True`, `_source_role="url"`). Its fund is the payment source fund — the real payer.
- **Destination (receiver):** the single **World** entity (`is_world=True`, `_dest_role="world"`). Virtual — never balance-checked, exempt from period checks (world has no periods).
- **Transaction flow:**

| # | Type | Direction | Balance effect |
|---|------|-----------|----------------|
| 1 | `EXPENSE_ISSUANCE` (on create) | `project.fund → world.fund` | none (issuance, non-cash) — project **payables ▲** |
| 2 | `EXPENSE_PAYMENT` (on pay) | `project.fund → world.fund` | ▼ project fund; project **payables ▼** |
| 3 | `EXPENSE_ADJUSTMENT_INCREASE` (on adjust ↑) | `project.fund → world.fund` | none (non-cash) — project payables ▲ |
| 4 | `EXPENSE_ADJUSTMENT_DECREASE` (on adjust ↓) | `world.fund → project.fund` | none (non-cash) — project payables ▼ |

- **Payment source fund:** `self.source` (project)
- **Payment target fund:** `self.destination` (world)
---

## 4. Settlement model

Derived from `LinkedPaymentTransactionMixin` using **payment-type** transactions (`EXPENSE_PAYMENT`) only:

| Property | After create | After partial pay | After full pay | After reverse |
|----------|--------------|-------------------|----------------|---------------|
| `amount_settled` | `0.00` | partial sum | `== amount` | `0.00` |
| `total_settlable_amount` (`effective_amount`) | `== amount` | unchanged (until adjust) | unchanged | unchanged |
| `amount_remaining_to_settle` | `== amount` | decreases by each payment | `0.00` | `== amount` |
| `is_fully_settled` | `False` | `False` | `True` | `False` |

Because the operation is **not one-shot**, settlement is driven by the standalone **pay** action — payments can be made in multiple partial installments up to `amount_remaining_to_settle`, each guarded by `check_balance_on_payment=True`.

> **After-reverse column:** reversal is blocked while any payment exists (VR3), so the "After reverse" values equal the after-create state — reversal itself clears no settlement (the payments were already absent).

---

## 5. Actions

### 5.1 `create`

Entry points: model `ExpenseOperation.save()` (tests/admin — plain amount, no lines) or `ExpenseOperation.create()` (view — lines formset). Both converge on `save()` → `full_clean()` → `post_save_tasks` (issuance tx only — no payment, not one-shot); the create path additionally saves the expense lines and verifies their total against the amount inside one atomic block.

#### 5.1.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VC1 | Source is Project | `source.is_project` | `ValidationError` | `"Expense source must be a Project entity."` | `clean_source` | `ExpenseCreateTest.test_source_must_be_a_project_entity` |
| VC2 | Destination is World | `destination.is_world` | `ValidationError` | `"Expense destination must be the World entity."` | `clean_destination` | `ExpenseCreateTest.test_destination_must_be_world_entity` · `test_destination_person_entity_raises_validation_error` |
| VC3 | Source entity active | `source.active` | `ValidationError` | `"Entity '%(name)s' must be active…"` | `Operation.clean()` | `ExpenseCreateTest.test_source_must_be_active` |
| VC4 | Destination entity active | `destination.active` | `ValidationError` | same as VC3 | `Operation.clean()` | structural (world is always active) |
| VC5 | Source fund active | `payment_source_fund.active` | `ValidationError` | `"The Payment source entity should be active."` | `SourceFundMixin` | `ExpenseCreateTest.test_source_fund_must_be_active` |
| VC6 | Target fund active | `payment_target_fund.active` | `ValidationError` | `"The Payment target entity should be active."` | `TargetFundMixin` | structural (world is always active) |
| VC7 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `ExpenseCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| VC8 | Officer is staff | `officer.is_staff` | `ValidationError` | `"Officer should be a staff user."` | `OfficerMixin` | `ExpenseCreateTest.test_officer_user_must_be_staff` |
| VC9 | Officer active | `officer.is_active` | `ValidationError` | `"Officer should be an active user."` | `OfficerMixin` | `ExpenseCreateTest.test_officer_must_be_active` |
| VC10 | Date on/after each party's start and after its books-lock date | `date` >= both entities' entry floors and > their `locked_through` | `ValidationError` | entry-date floor/lock message | `Operation.clean()` | `DownstreamEntryDateGuardTest` |
| VC12 | Issuance balance exempt | no balance check on create (not one-shot; no payment at save) | never fails | — | `_is_one_shot_operation=False`; issuance is non-cash | structural (see `test_project_fund_balance_unchanged_after_save`) |
| VC13 | ≥1 line required | at least one non-deleted line submitted | `ValidationError` | `"At least one expense line is required."` | `ExpenseOperation._save_lines` | `ExpenseLinesTest.test_no_lines_rejected` · `ExpenseCreateViewTests.test_post_with_no_lines_shows_error` |
| VC13a | Line amount positive | each line `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `ExpenseLine.clean()` (`AmountCleanMixin`) | `ExpenseLinesTest.test_line_amount_must_be_positive` · `test_line_model_amount_must_be_positive` |
| VC13b | Line category required | each line has a category | form error | `"This field is required."` | `ExpenseLineForm.category` | `ExpenseLinesTest.test_line_category_required` |
| VC13c | Line description required | each line has a description | form error | `"This field is required."` | `ExpenseLineForm.description` | `ExpenseLinesTest.test_line_description_required` |
| VC13d | Line total == operation amount | `Σ line.amount == op.amount` at creation (afterwards `Σ line.effective_amount == op.effective_amount`) | `ValidationError` | `"Expense lines total … does not match …"` | `ExpenseOperation._save_lines` | `ExpenseLinesTest.test_lines_total_must_match_operation_amount` |
| VC14 | Tx entity-type contract | `source.is_project` and `target.is_world` | `ValidationError` | `"Transaction type '…' has invalid entity types: …"` | `Transaction.create()` | implied by VC1/VC2 (model clean blocks first) |
| VC15 | Tx operation-type allowed | document is `EXPENSE` | `ValidationError` | `"Transaction type '…' is not allowed for operation '…'."` | `Transaction.create()` | implied by VC1/VC2 |
| VC16 | Source ≠ target | project ≠ world | always true | `"Source and target funds must be different."` | `Transaction.clean()` | structural (project ≠ world) |

#### 5.1.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SC1 | Issuance tx created | 1 × `EXPENSE_ISSUANCE`, amount `== op.amount`, `project → world` | `LinkedIssuanceTransactionMixin.save()` | `ExpenseCreateTest.test_save_creates_exactly_one_issuance_transaction` |
| SC2 | No payment on save | no `EXPENSE_PAYMENT` tx at save (not one-shot) | `_is_one_shot_operation=False` | `ExpenseCreateTest.test_no_payment_transaction_created_on_save` |
| SC3 | Tx amount equals op amount | issuance tx `amount == op.amount` | transaction creation | `ExpenseCreateTest.test_issuance_transaction_amount_matches_operation` |
| SC4 | Tx fund direction | issuance tx `source=project`, `target=world` | | `ExpenseCreateTest.test_issuance_transaction_direction_is_project_to_world` |
| SC5 | Non-cash issuance | project fund balance unchanged after save | issuance not a payment type (`payment_types()`) | `ExpenseCreateTest.test_project_fund_balance_unchanged_after_save` |
| SC6 | Remaining == full amount | `amount_remaining_to_settle == amount` after create | `LinkedPaymentTransactionMixin` | `ExpenseCreateTest.test_amount_remaining_to_settle_equals_full_amount_after_creation` |
| SC7 | Not fully settled | `is_fully_settled == False` after create | `amount_settled == 0` | `ExpenseCreateTest.test_is_not_fully_settled_after_creation` |
| SC8 | Project payables ▲ amount | `project.payables == amount` after create | `Entity.payables` | `ExpenseCreateTest.test_create_project_payables_increase` |
| SC9 | Project receivables unchanged | `project.receivables == 0.00` | `Entity.receivables` | `ExpenseCreateTest.test_create_project_receivables_unchanged` |
| SC10 | Line rows created | one `ExpenseLine` per submitted row, each with its own category | `ExpenseOperation._save_lines` | `ExpenseLinesTest.test_create_with_lines_creates_line_rows` |
| SC11 | No invoice / no movements | `has_invoice=False`; lines are not invoice items; no movement lines | `has_invoice=False` | structural (covered by config flag) |
| SC13 | Lines atomic with the operation | an invalid line rolls back the whole operation | `ExpenseOperation.create()` atomic block | `ExpenseLinesTest.test_invalid_lines_roll_back_the_operation` |
| SC14 | Lines immutable | line `operation` / `amount` cannot change after save (amount feeds the immutable op amount) | `ExpenseLine` `_immutable_fields` | `ExpenseLinesTest.test_line_amount_is_immutable_after_save` · `test_line_operation_is_immutable_after_save` |
| SC15 | Lines removed on hard delete | the grace-window undo also removes the expense lines | `Operation.hard_delete()` batches | `ExpenseLinesTest.test_hard_delete_removes_lines` |

### 5.2 `pay`

Entry points: model `op.create_payment_transaction(amount, officer, date)` or view `record_transaction_payment` (`POST payment/<pk>/create`). Payment is a cash movement `project.fund → world.fund` that reduces the project payables.

#### 5.2.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VP1 | Balance enforced per payment | project fund balance as of the payment date ≥ payment amount | `ValidationError` | `"Insufficient funds: fund balance … as of …"` | `LinkedPaymentTransactionMixin.create_payment_transaction()` (`check_balance_on_payment=True`) | `ExpensePaymentTest.test_payment_blocked_when_project_fund_has_insufficient_balance` · `test_check_balance_on_payment_is_enabled` |
| VP2 | Amount > 0 | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `ExpensePaymentTest.test_zero_payment_raises_validation_error` · `test_negative_payment_raises_validation_error` |
| VP3 | Amount ≤ remaining (over-payment guard) | `amount ≤ amount_remaining_to_settle` | `ValidationError` | over-payment rejected | `LinkedPaymentTransactionMixin` | `ExpensePaymentTest.test_payment_exceeding_operation_amount_raises_validation_error` · `test_partial_payment_then_over_payment_raises_validation_error` |
| VP4 | Partial allowed | multiple payments accumulate | — | — | `is_partially_payable=True`, `max_payment_transaction_count=-1` | `ExpensePaymentTest.test_multiple_partial_payments_are_allowed` |
| VP5 | Tx entity/op-type contract | `source.is_project`, `target.is_world`, document is `EXPENSE` | `ValidationError` | tx-type guards | `Transaction.create()` + transaction-type maps | implied by model clean |

#### 5.2.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SP1 | Payment tx created | 1 × `EXPENSE_PAYMENT`, `project → world` | `create_payment_transaction` | `ExpensePaymentTest.test_payment_creates_expense_payment_transaction` |
| SP2 | Tx direction | `source=project`, `target=world` | | `ExpensePaymentTest.test_payment_transaction_direction_is_project_to_world` |
| SP3 | Project fund ▼ amount | `project.balance` decreases by payment amount | `Entity.balance_at` | `ExpensePaymentTest.test_project_fund_decreases_by_payment_amount` |
| SP4 | Remaining ▼ | `amount_remaining_to_settle` decreases by payment | `amount_settled` | `ExpensePaymentTest.test_amount_remaining_to_settle_decreases_after_payment` |
| SP5 | Settled ▲ | `amount_settled` accumulates | `amount_settled` | `ExpensePaymentTest.test_multiple_payments_accumulate_correctly` |
| SP6 | Fully settled at full payment | `amount_settled == amount`, `remaining == 0`, `is_fully_settled` | `LinkedPaymentTransactionMixin` | `ExpensePaymentTest.test_full_payment_marks_operation_as_fully_settled` |
| SP7 | Tx count = issuance + payments | 1 issuance + N payments | transaction creation | `ExpensePaymentTest.test_total_transactions_after_partial_payment_is_two` |

### 5.3 `adjust`

Entry points: model `Adjustment` (shared engine for PURCHASE/SALE/EXPENSE) or view `record_accounting_adjustment` (`POST <pk>/adjustment-create`). Adjustments are **non-cash** and change `effective_amount` and the project payables.

#### 5.3.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VA1 | Operation is adjustable | `operation_type` in {PURCHASE, SALE, EXPENSE} | `ValidationError` | non-adjustable op rejected | `Adjustment.clean()` | `AdjustmentValidationTest.test_non_adjustable_operation_type_raises_validation_error` (EXPENSE adjustable via `AdjustmentTransactionTest.test_expense_adjustment_creates_expense_adjustment_transaction`) |
| VA2 | General types require a reason | `reason` set for GENERAL_* types | `ValidationError` | missing reason rejected | `Adjustment.clean()` | `AdjustmentValidationTest.test_general_reduction_without_reason_raises_validation_error` · `test_general_increase_without_reason_raises_validation_error` · `test_general_reduction_with_reason_saves_ok` · `test_non_general_type_without_reason_saves_ok` |
| VA3 | Amount positive | `amount > 0` | `ValidationError` | `"Amount should be positive, got …"` | `AmountCleanMixin` | `AdjustmentValidationTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` |
| VA4 | Officer staff + active | `officer.is_staff` and `officer.is_active` | `ValidationError` | officer guards | `OfficerMixin` | `AdjustmentValidationTest.test_officer_user_must_be_staff` · `test_officer_must_be_active` |
| VA5 | Not reversed / not a reversal | `reversed_by is None` and `reversal_of is None` | `ValidationError` | reversal guards | `ReversableModel` | `AdjustmentReversalTest.test_cannot_reverse_already_reversed_adjustment` · `test_cannot_reverse_a_reversal` |
| VA6 | Immutability | `operation`/`type`/`amount` unchanged after save | `ValidationError` | `ImmutableMixin` | `ImmutableMixin` | `AdjustmentImmutabilityTest.test_operation_is_immutable_after_save` · `test_type_is_immutable_after_save` · `test_amount_is_immutable_after_save` |

#### 5.3.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SA1 | Adjustment tx created | `EXPENSE_ADJUSTMENT_INCREASE` / `EXPENSE_ADJUSTMENT_DECREASE` (non-cash) | `Adjustment` + maps / | `AdjustmentTransactionTest.test_expense_adjustment_creates_expense_adjustment_transaction` |
| SA2 | Direction per type | increase `project → world`; decrease `world → project` | / | `AdjustmentDirectionTest` (shared direction suite) |
| SA3 | `effective_amount` delta | ▲ for increase, ▼ for decrease, excluding reversed adjustments | `AdjustableMixin` | `AdjustmentEffectiveAmountTest.test_single_decrease_reduces_effective_amount` · `test_single_increase_raises_effective_amount` · `test_mixed_adjustments_combine_correctly` · `test_reversed_adjustment_excluded_from_effective_amount` |
| SA4 | Payables follow adjustment | decrease reduces project payables; reversed adjustment restores | `Entity.payables` | `AdjustmentReversalTest.test_purchase_return_reduces_project_payables` · `test_reverse_adjustment_restores_project_payables` (shared engine) |

### 5.4 `reverse`

Entry points: model `op.reverse(officer, date, reason)` or view `operation_reverse_view` (`POST <pk>/reverse/`).

#### 5.4.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VR1 | Not already reversed | `reversed_by is None` | `ValidationError` | `"The transaction is already reversed."` | `ReversableModel._validate_can_be_reversed` + view guard | `ExpenseReversalTest.test_cannot_reverse_already_reversed_operation` |
| VR2 | Not itself a reversal | `reversal_of is None` | `ValidationError` | `"You can't reverse this record as it is a reversal of …"` | `ReversableModel._validate_can_be_reversed` + view guard | `ExpenseReversalTest.test_cannot_reverse_a_reversal` |
| VR3 | No non-reversed payment txs | no `EXPENSE_PAYMENT` exists (payments are explicit, not implicit) | `ValidationError` | `"You can't reverse this object as it has non-reversed transactions…"` | `ReversableModel._requires_transaction_reversal` + `Operation._implicit_reversable_transaction_types` | `ExpenseReversalTest.test_reversal_blocked_when_payment_exists` |
| VR4 | No non-reversed adjustments | no active adjustments on the operation | `ValidationError` | adjustment guard on reverse | `Operation.reverse()` | shared engine (implied — no dedicated expense test) |
| VR5 | Reason required | `POST['reversal_reason']` non-empty | view redirect + message | `"A reason for reversal is required."` | `operation_reverse_view` | view contract (see §8) |

#### 5.4.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| SR1 | Reversal record created | cloned op, `reversal_of = original` | `ReversableModel.reverse()` | `ExpenseReversalTest.test_reverse_creates_reversal_operation` |
| SR2 | Original marked reversed | `original.reversed_by = reversal` | `ReversableModel.reverse()` | `ExpenseReversalTest.test_reverse_marks_original_as_reversed` |
| SR3 | Reversal marked `is_reversal` | `reversal.is_reversal`, not `is_reversed` | `ReversableModel.reverse()` | `ExpenseReversalTest.test_reversal_is_marked_as_reversal` |
| SR4 | Reversal inherits identity | `amount`, `source`, `destination` copied | `ReversableModel._get_reverse_kwargs` | `ExpenseReversalTest.test_reverse_inherits_amount_source_destination` |
| SR5 | Counter-tx for issuance only | 1 counter-`EXPENSE_ISSUANCE` (payments block reversal; issuance is the only implicit tx) | `Operation._implicit_reversable_transaction_types` + `Transaction.reverse()` | `ExpenseReversalTest.test_reverse_creates_counter_transaction_for_issuance` |
| SR6 | Counter-tx flips funds | counter: `world → project`, same amount, `reversal_of=original` | `Transaction.reverse()` | `ExpenseReversalTest.test_reverse_counter_transaction_flips_funds` |
| SR7 | Project fund unchanged after reversal | issuance is non-cash → no balance change | `balance_at` | `ExpenseReversalTest.test_project_fund_unchanged_after_reversal` |
| SR8 | Payables restored | `project.payables` back to `0.00` | `Entity.payables` | `ExpenseReversalTest.test_reverse_restores_project_payables` |
| SR9 | Receivables unchanged | `project.receivables == 0.00` after reversal | `Entity.receivables` | `ExpenseReversalTest.test_reverse_project_receivables_unchanged` |
| SR10 | Differential invariant | create + reverse leaves the whole world unchanged (balances, payables, receivables, ledger) | whole engine | `ExpenseReversalTest.test_create_then_reverse_leaves_world_unchanged` |

### 5.5 Immutability

`source`, `destination`, `amount` **cannot be changed after save** — enforced by `ImmutableMixin` via `_immutable_fields`. Each `ExpenseLine`'s `operation` and `amount` are likewise immutable (its `amount` feeds the operation's immutable `amount`); the line `description` and `category` remain editable. The line's *effective* amount changes only through an `ExpenseLineAdjustment` (see §5.6); the base `amount` never changes.

| Branch | Enforced by | Pinned by test |
|--------|-------------|----------------|
| `source` changed after save | `ImmutableMixin.save()` | `ExpenseCreateTest.test_source_is_immutable_after_save` |
| `destination` changed after save | `ImmutableMixin.save()` | `ExpenseCreateTest.test_destination_is_immutable_after_save` |
| `amount` changed after save | `ImmutableMixin.save()` | `ExpenseCreateTest.test_amount_is_immutable_after_save` |
| line `amount` changed after save | `ExpenseLine._immutable_fields` | `ExpenseLinesTest.test_line_amount_is_immutable_after_save` |
| line `operation` changed after save | `ExpenseLine._immutable_fields` | `ExpenseLinesTest.test_line_operation_is_immutable_after_save` |
| line-change row fields changed after save | `ExpenseLineAdjustment._immutable_fields` | `ExpenseLineAdjustmentModelTests.test_adjustment_row_is_immutable` |

### 5.6 `adjust-lines` (add / edit amount / remove line)

Entry points: uniform service `apply_line_changes()`, model `ExpenseLineAdjustment.add_line()`, `.edit_amount()`, `.remove_line()`, or the atomic batch `.apply_changes()`; views `ExpenseLineAddView` (`expense_line_add`), `ExpenseLineEditView` (`expense_line_edit`), `ExpenseLineRemoveView` (`expense_line_remove`). Each change creates one `ExpenseLineAdjustment` row linked 1:1 to an accounting `Adjustment` of type `EXPENSE_ITEM_CORRECTION_INCREASE` or `EXPENSE_ITEM_CORRECTION_DECREASE` (transaction `EXPENSE_ADJUSTMENT_INCREASE` / `EXPENSE_ADJUSTMENT_DECREASE`). Rows in one `apply_changes()` call share a `batch_number` and roll back together. `ExpenseLineAdjustment` shares `LineAdjustmentMixin` with `InvoiceItemAdjustment` (batch allocation, `finalize()`, latest-active reversal guard and atomic reversal) while keeping its category-specific validation. A removed line is never deleted: its row stays, and its `effective_amount` becomes zero. Reversing the linked `Adjustment` delegates to `ExpenseLineAdjustment.reverse()` (via `LineAdjustmentMixin`), which reverses both records.

#### 5.6.1 Validation branches

| # | Branch | Pass condition | Failure outcome | Error (on failure) | Enforced by | Pinned by test |
|---|--------|----------------|-----------------|--------------------|-------------|----------------|
| VLA1 | Operation is an Expense | `operation_type == EXPENSE` | `ValidationError` | `"Expense line adjustments are only allowed on Expense operations."` | `ExpenseLineAdjustment._validate_operation` / `clean` | `ExpenseLineAdjustmentOperationsTests.test_guard_rejects_non_expense_and_reversed_operations` |
| VLA2 | Operation not reversed / not a reversal | `not is_reversed and not is_reversal` | `ValidationError` | `"Cannot adjust the lines of a reversed or reversal operation."` | `ExpenseLineAdjustment._validate_operation` | `ExpenseLineAdjustmentOperationsTests.test_guard_rejects_non_expense_and_reversed_operations` |
| VLA3 | At least one change | non-empty `changes` list | `ValidationError` | `"At least one expense line change is required."` | `ExpenseLineAdjustment.apply_changes` | `ExpenseLineAdjustmentOperationsTests.test_validation_guards_for_line_changes` |
| VLA4 | Known action | action in {add, edit, remove} | `ValidationError` | `"Unknown expense line change action: …"` | `ExpenseLineAdjustment.apply_changes` | `ExpenseLineAdjustmentOperationsTests.test_validation_guards_for_line_changes` |
| VLA5 | Line belongs to the operation | `expense_line.operation_id == operation.pk` | `ValidationError` | `"The expense line does not belong to this operation."` | `ExpenseLineAdjustment._validate_expense_line` / `clean` | `ExpenseLineAdjustmentOperationsTests.test_validation_guards_for_line_changes` |
| VLA6 | Added line fields valid | non-empty description, project-linked active category, positive amount | `ValidationError` | required / linked-category / positive-amount messages | `ExpenseLineAdjustment._add_line` | `ExpenseLineAdjustmentOperationsTests.test_validation_guards_for_line_changes` |
| VLA7 | Edited/removed line is active | `line.effective_amount > 0` | `ValidationError` | `"Cannot change the amount of a removed expense line."` / `"The expense line is already removed."` | `_edit_amount` / `_remove_line` | `ExpenseLineAdjustmentOperationsTests.test_validation_guards_for_line_changes` |
| VLA8 | Amount actually changes | `new_amount > 0` and `new_amount != current` | `ValidationError` | `"The new amount must differ from the current amount."` | `_edit_amount` / `_clean_amount` | `ExpenseLineAdjustmentOperationsTests.test_validation_guards_for_line_changes` |
| VLA9 | Row shape consistent with kind | `ADDED`: prev=0, delta=new; `EDITED`: prev/new>0, delta=new−prev≠0; `REMOVED`: prev>0, new=0, delta=−prev | `ValidationError` | kind-specific message | `ExpenseLineAdjustment.clean` | `ExpenseLineAdjustmentModelTests.test_clean_rejects_inconsistent_kind_amounts` |
| VLA10 | Entry date floor / books lock | `date` on/after both parties' floor and after lock | `ValidationError` | entry-date floor/lock message | `ExpenseLineAdjustment.clean` + `Adjustment.clean` | implied by shared `validate_entry_dates` |
| VLA11 | Officer staff + active | officer is staff and active | `ValidationError` | officer guards | `OfficerMixin` | shared mixin coverage |
| VLA12 | Linked adjustment finalized once | `adjustment_id is None` | `ValidationError` | `"This expense line adjustment has already been finalized."` | `ExpenseLineAdjustment.finalize` (`LineAdjustmentMixin`) | `ExpenseLineAdjustmentModelTests.test_finalize_rejects_double_finalize_and_zero_delta` |
| VLA13 | Net delta non-zero | `delta != 0` | `ValidationError` | `"Net adjustment is zero — nothing to record."` | `ExpenseLineAdjustment.finalize` (`LineAdjustmentMixin`) | `ExpenseLineAdjustmentModelTests.test_finalize_rejects_double_finalize_and_zero_delta` |
| VLA14 | Reversed row was finalized | `adjustment_id is not None` | `ValidationError` | `"Cannot reverse an un-finalized expense line adjustment."` | `ExpenseLineAdjustment.reverse` (`LineAdjustmentMixin`) | `ExpenseLineAdjustmentModelTests.test_reverse_unfinalized_row_raises` |
| VLA15 | Only the latest active row for the line may be reversed | no later active (`pk > self.pk`, non-reversed, non-mirror) row on the same `expense_line` | `ValidationError` | `"This is not the latest adjustment for this expense line. Reverse the later adjustments for this expense line first."` | `ExpenseLineAdjustment` (`LineAdjustmentMixin._validate_no_later_active_for_line` / `reverse`) | `ExpenseLineAdjustmentOperationsTests.test_reverse_earlier_edit_blocked_until_later_edit_reversed` · `test_reverse_earlier_edit_blocked_when_line_removed` |

#### 5.6.2 Success effects

| # | Effect | Detail / invariant | Implemented by | Verified by |
|---|--------|--------------------|----------------|-------------|
| ELA1 | Added line created + row | new `ExpenseLine` (`origin=MANUAL`, own line batch), row `kind=ADDED`, delta `+amount` | `_add_line` | `ExpenseLineAdjustmentOperationsTests.test_add_line_creates_line_and_increase_adjustment` |
| ELA2 | Edited amount recorded as delta | base line `amount` unchanged; row `kind=EDITED`, delta `new − previous` | `_edit_amount` | `ExpenseLineAdjustmentOperationsTests.test_edit_amount_records_signed_delta_without_mutating_base` |
| ELA3 | Removed line zeroed, not deleted | row stays; effective amount 0; row `kind=REMOVED`, delta `−previous` | `_remove_line` | `ExpenseLineAdjustmentOperationsTests.test_remove_line_keeps_row_and_zeroes_effective_amount` |
| ELA4 | Linked accounting Adjustment + tx | `EXPENSE_ITEM_CORRECTION_INCREASE/DECREASE` → `EXPENSE_ADJUSTMENT_INCREASE/DECREASE`, amount `|delta|` | `finalize` | `test_add_line_creates_line_and_increase_adjustment`, `test_edit_amount_records_signed_delta_without_mutating_base` |
| ELA5 | Effective amount follows active rows | `ExpenseLine.effective_amount` = newest active row `new_amount`, else `amount` (0 for a line added by a reversed ADD) | `ExpenseLine.effective_amount` | `test_reverse_add_zeroes_added_line_and_restores_operation` |
| ELA6 | Operation effective amount / payables follow | `op.effective_amount` = `op.amount ± active adjustments`; `Σ line.effective_amount == op.effective_amount` | `AdjustableMixin` | `test_apply_changes_batch_is_atomic_and_shares_batch_number` |
| ELA7 | Batch atomic + shared number | all changes in one `apply_changes()` share one `batch_number`, roll back together | `apply_changes` | `test_apply_changes_batch_is_atomic_and_shares_batch_number`, `test_apply_changes_rolls_back_all_changes_on_failure` |
| ELA8 | Reversal restores previous state | reversing the linked `Adjustment` reverses the row too; only the latest active row per line may be reversed (later active rows block first); edit/remove reverts to prior effective amount, reversed ADD zeroes an added line | `ExpenseLineAdjustment.reverse` (`LineAdjustmentMixin`) + `Adjustment.reverse` delegation | `test_reverse_edit_restores_previous_effective_amount`, `test_reverse_add_zeroes_added_line_and_restores_operation`, `test_reverse_earlier_edit_blocked_until_later_edit_reversed` |
| ELA9 | Reports use effective amounts | expenses-by-category sums `line.effective_amount` and skips removed lines | `app_report.reporting._expenses_by_category` | `ExpenseLineAdjustmentOperationsTests.test_expense_category_report_uses_effective_amounts` |
| ELA10 | Detail UI offers actions | detail shows effective amounts and add/edit/remove links for writers; removed lines show REMOVED | `expense_lines.html`, line views | `ExpenseLineAdjustmentViewTests` |

---

## 6. Entry-date & books-lock contract

- Every real (non-world/system) entity has an **entry floor** (its `start_date`, else its creation date) and an optional staff-set books lock (`locked_through`) — `Entity.entry_floor` / `Entity.validate_writable_date`.
- The operation's URL-role entity (`url_entity`) is the **source project** (`_source_role = "url"`) — `Operation.url_entity`.
- New operations dated before a party's start date or on/before its books-lock date (`locked_through`) are rejected — `Entity.validate_writable_date` via `Operation.clean`.
- Reversals are checked on their own (current) entry date via the same floor/lock validation — there is no closed-period exemption.

---

## 7. Entity roles & balance contract

- Project is the only allowed source; world the only allowed destination — enforced at model (VC1/VC2) and transaction (VC15) layers.
- `project.payables` is derived from **issuance + adjustment-increase** minus **payment + adjustment-decrease** transactions; only `EXPENSE_PAYMENT` moves the project fund balance.
- World is **virtual**: `can_pay` always returns `True`, so the destination never blocks and is never balance-checked (VC12/VP1 apply to the **project** payer).
- The issuance is intentionally **unguarded**: recording the obligation must succeed even with insufficient balance; the actual cash outflow is guarded per payment (VP1).

---

## 8. View / UI contract

| Concern | Behavior |
|---------|----------|
| Create route | `POST/GET /<project_pk>/expense/create` → `ExpenseCreateView` (dedicated; listed above the generic create route) |
| Source selection | the **Project** from the URL (`_source_role="url"`); no picker |
| Destination selection | the single **World** entity (`_dest_role="world"`, auto) — no secondary-entity field |
| Lines | **required** formset (`ExpenseLineFormSet`, prefix `lines`): one row per expense with a description, a **category** dropdown of the project's linked (active) categories and an amount; at least one row (VC13). The dropdown is ordered alphabetically by name and filters as you type in the browser (`static/js/searchable-select.js`) |
| Amount | computed as the sum of the submitted line amounts (no raw amount input; the field is read-only) and validated > 0 at model; `Σ lines == amount` re-verified at model (VC13d) |
| Change lines | `GET/POST <pk>/expense/lines/add/` → `ExpenseLineAddView`; `GET/POST <pk>/expense/lines/<line_pk>/edit/` → `ExpenseLineEditView` (new amount); `GET/POST <pk>/expense/lines/<line_pk>/remove/` → `ExpenseLineRemoveView` (confirmation). Each records an `ExpenseLineAdjustment` + linked accounting `Adjustment` (see §5.6) |
| POST parsing | `OperationDataValidator` — date format, description, `amount_paid` (no operation-level category) |
| Pay | `POST payment/<pk>/create` → `record_transaction_payment` — partial or full payment; per-payment balance guard |
| Adjust | `POST <pk>/adjustment-create` → `record_accounting_adjustment` — accounting adjustment (increase/decrease) |
| List entry | "Expense Issuance" link (points at `expense_create_view`) |
| Detail | `operation_detail_view` — shows the expense lines table with **effective amounts** (description, category, amount), add/edit/remove links for writers (hidden when reversed), transactions, settlement (paid/remaining), pay + reversal actions |
| Reverse | `operation_reverse_view` — `POST` requires `reversal_reason`; guards already-reversed / is-reversal (VR1/VR2) |

---

## 9. Branch catalog (all possible branches)

**create — validation:** VC1 source=project · VC2 dest=world · VC3 source active · VC4 dest active · VC5 source fund active · VC6 target fund active · VC7 amount>0 · VC8 officer staff · VC9 officer active · VC12 issuance balance exempt · VC13 ≥1 line · VC13a line amount>0 · VC13b line category required · VC13c line description required · VC13d Σ lines == amount · VC14 tx entity-type · VC15 tx op-type · VC16 source≠target

**create — effects:** SC1 issuance tx · SC2 no payment on save · SC3 amounts equal · SC4 direction project→world · SC5 non-cash (fund unchanged) · SC6 remaining == amount · SC7 not fully settled · SC8 payables ▲ · SC9 receivables unchanged · SC10 line rows created · SC11 no invoice/movements · SC13 lines atomic with op · SC14 lines immutable · SC15 lines removed on hard delete

**pay — validation:** VP1 balance per payment · VP2 amount>0 · VP3 amount ≤ remaining (over-payment guard) · VP4 partial allowed · VP5 tx entity/op-type

**pay — effects:** SP1 payment tx · SP2 direction project→world · SP3 project fund ▼ · SP4 remaining ▼ · SP5 settled ▲ · SP6 fully settled · SP7 tx count issuance+payments

**adjust — validation:** VA1 op adjustable · VA2 general types need reason · VA3 amount>0 · VA4 officer staff+active · VA5 not reversed / not a reversal · VA6 immutability

**adjust — effects:** SA1 adjustment tx · SA2 direction per type · SA3 effective_amount delta · SA4 payables follow adjustment

**adjust-lines — validation:** VLA1 expense op · VLA2 not reversed/reversal · VLA3 ≥1 change · VLA4 known action · VLA5 line belongs to op · VLA6 added line fields valid · VLA7 edited/removed line active · VLA8 amount actually changes · VLA9 row shape matches kind · VLA10 entry date floor/lock · VLA11 officer staff+active · VLA12 finalized once · VLA13 net delta non-zero · VLA14 reversed row finalized

**adjust-lines — effects:** ELA1 added line + row · ELA2 edited amount delta · ELA3 removed line zeroed not deleted · ELA4 linked Adjustment + tx · ELA5 effective amount follows active rows · ELA6 operation effective amount/payables + Σ invariant · ELA7 batch atomic + shared number · ELA8 reversal restores state · ELA9 reports use effective amounts · ELA10 detail UI actions

**reverse — validation:** VR1 not reversed · VR2 not a reversal · VR3 no payments · VR4 no non-reversed adjustments · VR5 reason required (view)

**reverse — effects:** SR1 reversal record · SR2 original reversed · SR3 is_reversal · SR4 identity copied · SR5 counter-tx for issuance only · SR6 counter-tx flips funds · SR7 fund unchanged · SR8 payables restored · SR9 receivables unchanged · SR10 differential invariant

**pay / immutability:** IM1/IM2/IM3 source/destination/amount immutable

---

## 10. Test coverage matrix

| Area | Test method | Branch(es) |
|------|-------------|------------|
| Tx creation + counts | `ExpenseCreateTest.test_save_creates_exactly_one_issuance_transaction` | SC1 |
| No payment on save | `ExpenseCreateTest.test_no_payment_transaction_created_on_save` | SC2 |
| Tx amount | `ExpenseCreateTest.test_issuance_transaction_amount_matches_operation` | SC3 |
| Tx direction | `ExpenseCreateTest.test_issuance_transaction_direction_is_project_to_world` | SC4 |
| Non-cash issuance | `ExpenseCreateTest.test_project_fund_balance_unchanged_after_save` | SC5, VC12 |
| Settlement after create | `ExpenseCreateTest.test_amount_remaining_to_settle_equals_full_amount_after_creation` · `test_is_not_fully_settled_after_creation` | SC6, SC7 |
| Payables/receivables | `ExpenseCreateTest.test_create_project_payables_increase` · `test_create_project_receivables_unchanged` | SC8, SC9 |
| Category config | `ExpenseCreateTest.test_has_category_config_is_false` | config |
| Operation category optional | `ExpenseCreateTest.test_operation_category_is_optional` · `test_expense_category_is_stored_on_operation` (legacy FK still honoured) | VC13 (negative) |
| Category linking | `ExpenseCreateTest.test_expense_category_can_be_created_and_linked` | config |
| Lines created | `ExpenseLinesTest.test_create_with_lines_creates_line_rows` · `test_create_with_lines_amount_matches_sum` | SC10 |
| Lines + ledger | `ExpenseLinesTest.test_create_with_lines_issuance_unchanged` | SC1–SC5 |
| Model-level plain expense | `ExpenseLinesTest.test_expense_without_raw_post_has_no_lines` | backward compat |
| Lines required | `ExpenseLinesTest.test_no_lines_rejected` · `ExpenseCreateViewTests.test_post_with_no_lines_shows_error` | VC13 |
| Line amount | `ExpenseLinesTest.test_line_amount_must_be_positive` · `test_line_model_amount_must_be_positive` | VC13a |
| Line category | `ExpenseLinesTest.test_line_category_required` | VC13b |
| Line description | `ExpenseLinesTest.test_line_description_required` | VC13c |
| Line total == amount | `ExpenseLinesTest.test_lines_total_must_match_operation_amount` | VC13d |
| Lines atomic | `ExpenseLinesTest.test_invalid_lines_roll_back_the_operation` | SC13 |
| Line immutability | `ExpenseLinesTest.test_line_amount_is_immutable_after_save` · `test_line_operation_is_immutable_after_save` | SC14, §5.5 |
| Line description editable | `ExpenseLinesTest.test_line_description_is_editable` | §5.5 (negative) |
| Hard delete removes lines | `ExpenseLinesTest.test_hard_delete_removes_lines` | SC15 |
| Create view (lines formset) | `ExpenseCreateViewTests.test_get_renders_the_lines_formset` · `test_get_renders_source_fund_balance` | §8 |
| Create view POST | `ExpenseCreateViewTests.test_post_creates_expense_with_lines` · `test_post_with_invalid_line_shows_error` | §8 |
| Non-category op unaffected | `ExpenseCreateTest.test_non_category_operation_does_not_require_category` | VC13 (negative) |
| Source/dest validation | `ExpenseCreateTest.test_source_must_be_a_project_entity` · `test_destination_must_be_world_entity` · `test_destination_person_entity_raises_validation_error` | VC1, VC2 |
| Active entities/funds | `ExpenseCreateTest.test_source_must_be_active` · `test_source_fund_must_be_active` | VC3, VC5 |
| Amount | `ExpenseCreateTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` | VC7 |
| Officer | `ExpenseCreateTest.test_officer_user_must_be_staff` · `test_officer_must_be_active` | VC8, VC9 |
| Immutability | `ExpenseCreateTest.test_source_is_immutable_after_save` · `test_destination_is_immutable_after_save` · `test_amount_is_immutable_after_save` | IM1–IM3 |
| Payment tx | `ExpensePaymentTest.test_payment_creates_expense_payment_transaction` · `test_payment_transaction_direction_is_project_to_world` | SP1, SP2 |
| Remaining/settled | `ExpensePaymentTest.test_amount_remaining_to_settle_decreases_after_payment` · `test_multiple_payments_accumulate_correctly` | SP4, SP5 |
| Partial payments | `ExpensePaymentTest.test_multiple_partial_payments_are_allowed` | VP4 |
| Full payment | `ExpensePaymentTest.test_full_payment_marks_operation_as_fully_settled` | SP6 |
| Fund movement | `ExpensePaymentTest.test_project_fund_decreases_by_payment_amount` | SP3 |
| Tx count | `ExpensePaymentTest.test_total_transactions_after_partial_payment_is_two` | SP7 |
| Over-payment guard | `ExpensePaymentTest.test_payment_exceeding_operation_amount_raises_validation_error` · `test_partial_payment_then_over_payment_raises_validation_error` | VP3 |
| Zero/negative payment | `ExpensePaymentTest.test_zero_payment_raises_validation_error` · `test_negative_payment_raises_validation_error` | VP2 |
| Balance guard | `ExpensePaymentTest.test_payment_blocked_when_project_fund_has_insufficient_balance` · `test_check_balance_on_payment_is_enabled` | VP1 |
| Reverse happy path | `ExpenseReversalTest.test_reverse_creates_reversal_operation` · `test_reverse_marks_original_as_reversed` · `test_reversal_is_marked_as_reversal` · `test_reverse_inherits_amount_source_destination` | SR1–SR4 |
| Counter-tx for issuance only | `ExpenseReversalTest.test_reverse_creates_counter_transaction_for_issuance` | SR5 |
| Counter-tx flips funds | `ExpenseReversalTest.test_reverse_counter_transaction_flips_funds` | SR6 |
| Fund unchanged after reverse | `ExpenseReversalTest.test_project_fund_unchanged_after_reversal` | SR7 |
| Payables restored | `ExpenseReversalTest.test_reverse_restores_project_payables` · `test_reverse_project_receivables_unchanged` | SR8, SR9 |
| Differential invariant | `ExpenseReversalTest.test_create_then_reverse_leaves_world_unchanged` | SR10 |
| Reverse blocked by payment | `ExpenseReversalTest.test_reversal_blocked_when_payment_exists` | VR3 |
| Reverse constraints | `ExpenseReversalTest.test_cannot_reverse_already_reversed_operation` · `test_cannot_reverse_a_reversal` | VR1, VR2 |
| Adjust tx | `AdjustmentTransactionTest.test_expense_adjustment_creates_expense_adjustment_transaction` | SA1, VA1 |
| Adjust validation | `AdjustmentValidationTest.test_non_adjustable_operation_type_raises_validation_error` · `test_general_reduction_without_reason_raises_validation_error` · `test_general_increase_without_reason_raises_validation_error` · `test_general_reduction_with_reason_saves_ok` · `test_non_general_type_without_reason_saves_ok` | VA1, VA2 |
| Adjust amount/officer | `AdjustmentValidationTest.test_amount_zero_raises_validation_error` · `test_amount_negative_raises_validation_error` · `test_officer_user_must_be_staff` · `test_officer_must_be_active` | VA3, VA4 |
| Adjust direction | `AdjustmentDirectionTest` | SA2 |
| Effective amount | `AdjustmentEffectiveAmountTest.test_single_decrease_reduces_effective_amount` · `test_single_increase_raises_effective_amount` · `test_mixed_adjustments_combine_correctly` · `test_reversed_adjustment_excluded_from_effective_amount` | SA3 |
| Adjust immutability | `AdjustmentImmutabilityTest.test_operation_is_immutable_after_save` · `test_type_is_immutable_after_save` · `test_amount_is_immutable_after_save` | VA6 |
| Line-change types | `ExpenseLineAdjustmentModelTests.test_adjustment_type_helpers_include_expense_line_corrections` | VLA1, ELA4 |
| Line-change row shape | `ExpenseLineAdjustmentModelTests.test_clean_rejects_inconsistent_kind_amounts` | VLA9 |
| Line-change finalize | `ExpenseLineAdjustmentModelTests.test_finalize_rejects_double_finalize_and_zero_delta` | VLA12, VLA13 |
| Line-change reverse guard | `ExpenseLineAdjustmentModelTests.test_reverse_unfinalized_row_raises` | VLA14 |
| Line-change immutability | `ExpenseLineAdjustmentModelTests.test_adjustment_row_is_immutable` | §5.5 |
| Add line | `ExpenseLineAdjustmentOperationsTests.test_add_line_creates_line_and_increase_adjustment` | VLA1, ELA1, ELA4, ELA6 |
| Edit amount | `ExpenseLineAdjustmentOperationsTests.test_edit_amount_records_signed_delta_without_mutating_base` | VLA8, ELA2, ELA4 |
| Remove line | `ExpenseLineAdjustmentOperationsTests.test_remove_line_keeps_row_and_zeroes_effective_amount` | ELA3 |
| Reverse edit | `ExpenseLineAdjustmentOperationsTests.test_reverse_edit_restores_previous_effective_amount` | ELA8 |
| Reverse add | `ExpenseLineAdjustmentOperationsTests.test_reverse_add_zeroes_added_line_and_restores_operation` | ELA5, ELA8 |
| Multi-line batch | `ExpenseLineAdjustmentOperationsTests.test_apply_changes_batch_is_atomic_and_shares_batch_number` · `test_apply_changes_rolls_back_all_changes_on_failure` | VLA3, VLA4, ELA6, ELA7 |
| Line-change guards | `ExpenseLineAdjustmentOperationsTests.test_guard_rejects_non_expense_and_reversed_operations` · `test_validation_guards_for_line_changes` | VLA1, VLA2, VLA5, VLA6, VLA7, VLA8 |
| Expense report by category | `ExpenseLineAdjustmentOperationsTests.test_expense_category_report_uses_effective_amounts` | ELA9 |
| Line-change views | `ExpenseLineAdjustmentViewTests` (add/edit/remove get+post, guards, detail links, items fragment) | ELA10 |

---

## 11. Party effect matrix

> Effects are pinned for every **real** party of the operation. Virtual counterparts (**World** / **System**) are excluded — their mirrored ledger side is an implementation detail, not a party effect. The matrix covers every action, including individual transaction reversals, adjustments, item movements, and write-offs.

**Effect basis:**
- **Cash** — `Entity.balance_at`: sum of payment-type transactions (`TransactionType.payment_types()`). Issuance, adjustment, write-off, and stock-event transactions never move cash.
- **Payables** — `Entity.payables_at`: obligation increases minus decreases, reversal-aware (`_tx_sum_excluding_reversed`: reversed originals and reversal mirrors are excluded, so a reversal restores the pre-transaction obligation).
- **Receivables** — `Entity.receivables_at`: creditor-side mirror of the same obligation derivations.
- **Stock value** — `inventory_value(entity)`: active movement lines valued at carried cost (`quantity × Product.unit_price` / `valuation_unit_cost`) plus active `capital_delta` shares from `ProductCapitalValuation`.

**Notation:** `▲` increase · `▼` decrease · `—` unchanged · `restored` returns to the pre-action baseline.

**Parties:** source **Project** (the World destination is excluded).

| Action | Party | Cash | Payables | Receivables | Stock value | Source transaction(s) |
|--------|-------|------|----------|-------------|-------------|-----------------------|
| `create` | Project | — | ▲ amount | — | — | `EXPENSE_ISSUANCE` (non-cash, project → world) |
| `pay` | Project | ▼ paid amount | ▼ paid amount | — | — | `EXPENSE_PAYMENT` (cash, project → world) |
| `payment-reverse` (individual `EXPENSE_PAYMENT`) | Project | restored | restored | — | — | counter-`EXPENSE_PAYMENT` |
| `adjust` (increase) | Project | — | ▲ adjustment amount | — | — | `EXPENSE_ADJUSTMENT_INCREASE` (non-cash, project → world) |
| `adjust` (decrease) | Project | — | ▼ adjustment amount | — | — | `EXPENSE_ADJUSTMENT_DECREASE` (non-cash, world → project) |
| `adjust-lines` (add line / raise amount) | Project | — | ▲ delta | — | — | linked `EXPENSE_ADJUSTMENT_INCREASE` (non-cash, project → world) |
| `adjust-lines` (remove line / lower amount) | Project | — | ▼ delta | — | — | linked `EXPENSE_ADJUSTMENT_DECREASE` (non-cash, world → project) |
| `adjustment-reverse` (incl. line-change reverse) | Project | — | restored | — | — | counter of the adjustment tx |
| `reverse` (operation level) | Project | — | restored | — | — | counter-`EXPENSE_ISSUANCE` only; blocked while active payments or adjustments exist |

Expense has no item movements, invoice item adjustments, or write-offs; expense-line changes (`ExpenseLineAdjustment`) record an ordinary accounting adjustment (increase/decrease) so their party effect is the same as `adjust`. Operation reversal leaves cash untouched because payments must already be absent/reversed.
