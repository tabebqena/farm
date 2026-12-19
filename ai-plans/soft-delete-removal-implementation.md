# Implementation record — remove soft delete (2.13.0)

Executed from `/home/dr/.opencode/plan/soft-delete-removal-plan.md` (§11 order,
steps 1–9; step 0 pre-deploy backup scan was done earlier against production:
0 tombstones in all 22 tables, 0 `soft_delete` SaveLog rows ever).

## What landed

- **Counters first** (`apps/app_base/counters.py` + `NumberCounter`): non-null
  `scope_id_2` sentinel `0`; single-statement `INSERT … ON CONFLICT … DO UPDATE
  … RETURNING` allocation with busy retry inside the caller's transaction;
  read-only `peek_number` behind all 7 `next_batch_number()` generators and
  `ProductTemplate.next_tag()`; consumption only via the
  `BaseModel._prepare_batch_number()` pre-validation hook at save (add-only
  allocation, sync-on-save for explicit/shared numbers). Product-tag scope is
  `(Entity CT, entity pk, template pk)`; tag sync happens in `Product.save()`
  from trailing digits. Operation-scope counters are deleted with the
  operation in the grace plan; `(entity, template)` tag counters are deleted
  when the Entity/ProductTemplate is hard-deleted.
- **`Product.origin_operation`** (`PROTECT`, nullable): set in
  `InvoiceItem.create_products_for_item` for both INDIVIDUAL and COMMODITY;
  backfill migration (`app_inventory 0026`) assigns each product the operation
  of its min-id invoice-item link. Verified on a copy of the production
  backup: 90/90 products backfilled (89 PURCHASE, 1 STOCK_TRANSFER).
- **Schema removal**: plain `RemoveField deleted_at` per app + plain unique
  constraints (names kept) + manager changes; test-migrated on a copy of the
  prod backup (`/tmp/opencode/farm-backup-check/db-migrate-test.sqlite3`):
  all migrations OK, FK check clean.
- **Core delete rework**: default-deny `_hard_delete_allowed`; renamed
  `_hard_delete_auto_relations`; whole-set BFS plan
  (`_build_hard_delete_plan`) with blockers for root **and** auto-collected
  children; `deletion_preview()` lists every deletable row incl. M2M link
  counts; per-model leaf-up Collector groups in one atomic block (Collector
  requires homogeneous batches); SaveLog `hard_delete` rows written before
  the Collector (unconditional, `ValidationError` on audit failure); file
  cleanup on commit for EntityFile / `Entity.feasibility_study` /
  OperationAttachment; queryset deletes plan the whole set (SafeQuerySet and
  OperationQuerySet); `Entity.delete()` override removed (single success-only
  central log line); `delete()` forwards `using`/`keep_parents`.
- **`hard_delete` refactor**: eligibility/veto extraction, `_hard_delete_plan`
  (mirror transactions first, movement lines, origin products (later-activity
  veto incl. medical records / capital valuations / offspring / outside
  links), items, expense lines, attachments, operation; operation counters);
  confirm GET page (`operation_hard_delete_confirm.html`) with the same
  eligibility as POST; Undo button links to it; per-model deleted counts in
  the audit line.
- **Audit**: `SaveKind.HARD_DELETE` (choices migration); dedicated
  `record_hard_delete()` (unconditional, concrete labels for proxies, reuses
  the request trace/draft, explicit actor fallback); `purge_savelogs` skips
  `hard_delete` on every path incl. `--trace`, `--include-hard-delete` opt-in;
  `build_seed` ignores `hard_delete`/`soft_delete` untraced rows.
- **Replay**: `deleted_at` removed from timestamps/shapes/exports (incl.
  `_save_entry`, `_patch_seed_timestamps` guard, `_get_reverse_kwargs`);
  strip-and-skip for seed tombstones (guarded-delete seeded row or loud
  `ReplayError`), prelude rows (skipped + counted), and journal saves
  (filtered from pairing/timestamps, recreated rows guarded-deleted after
  submission, counted in `ReplayReport.skipped_soft_deleted`);
  `compare.py` ignores `app_base_numbercounter`; `_pair_saves` excludes
  `hard_delete` rows; `_missing_saves` documents hard_delete rows as expected
  missing.
- **Admin/scripts/UI**: `NoDeleteModelAdminMixin` on every admin + inline
  (incl. previously unattached `InvoiceItemInline`, and a banned `Group`
  admin replacing Django's default) + blocking system check
  `app_base.admin_delete_allowed`; `SoftDeleteAdminGuardMixin` deleted;
  `clean` command deleted; `export_markdown --include-deleted` removed;
  entity deletion filter removed (view + template); `fingerprint` algo 2
  (app_audit + counters hashed, sessions/admin excluded); `restore.sh`
  tombstone warning in the shared verification path (both `--check` and full
  restore); SQLite `OPTIONS.timeout=30`.
- **Docs**: AGENTS.md deletion policy + quirks, MODEL_CONVENTIONS rewritten,
  BACKUP_RESTORE (fingerprint algo 2 + pre-removal cutoff + replay counter
  note), entity specs + feature docs scoped updates, VERSION 2.13.0,
  CHANGES entry.

## Verification

- `manage.py check` clean (admin-delete-ban system check passes).
- Focused suites green (see test-out in session): app_base managers/base/user/
  counters, app_audit context/purge/hard-delete-audit, app_entity guard/
  unique-reuse/admin-ban/list filters, app_operation hard-delete/soft-delete/
  plan tests, app_transaction, app_inventory product, app_note, adjustment
  transaction, replay export/compare/replay/roundtrip, fingerprint,
  export_markdown.
- Prod-copy migration applied cleanly with expected backfill distribution.

## Deviations / notes

- `next_batch_number()` keeps its signature but is now a **peek** (non-consuming)
  everywhere; consumption moved to the save hook. Call sites that passed the
  peeked value explicitly as a shared batch rely on sync-on-save.
- `ActiveUserManager` name kept as a deprecated alias for `SafeUserManager`
  because historical migrations serialize the manager by that path.
- `get_undeleted_transactions()` name kept as an alias returning all rows.
- Pre-removal backups are not in this repo; the pre-deploy scan of older
  retained backups (Dec 7–16) remains a deploy-time runbook step (§8.3).
