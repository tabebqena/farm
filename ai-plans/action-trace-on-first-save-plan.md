# Plan: audit trace written on first save (rollback-safe capture)

## Goal

Make the audit capture trustworthy as the basis for exporting user actions and
re-feeding them into a fresh app. Previously the `ActionTrace` row was created
eagerly at request start (committed independently), which recorded failed
validations but was decoupled from the writes it described. The new model ties
the trace to the writes: the trace only exists if the request actually wrote
something, and it commits or rolls back together with those writes.

## Decisions (agreed with the user)

- **Trace on first save:** the middleware stashes a pending draft; the first
  `record_save()` flushes it inside the same transaction as the business write.
- **Failed validations are not audited in the DB** — they leave no trace
  (partial `audit.log` coverage accepted).
- **Session-only actions** (wizard steps, cancels) leave no trace; the future
  replay script will rebuild wizard flows from the final save action's manifest.
- **One atomic write:** `BaseModel.save()` wraps validate → save → provenance →
  post-save tasks in one `transaction.atomic()`, so the business row, `SaveLog`
  and `ActionTrace` commit or roll back together; a failed audit write fails the
  save (fail-closed by construction).

## Implemented

- `apps/app_audit/context.py`
  - New `_pending_draft` contextvar; `start_trace()` now builds a draft dict
    (actor, method, path, resolved view name + kwargs, sanitized payload,
    group key, IP) without touching the DB.
  - `_resolve_view()` resolves the view via `request.resolver_match` or
    `django.urls.resolve` fallback.
  - `_flush_draft()` materialises the draft as an `ActionTrace`
    (`IN_PROGRESS`) inside the current transaction and binds it as the active
    trace; it raises on failure (fail-closed).
  - `record_save()` flushes the draft on the first tracked write, then writes
    the `SaveLog`; the defensive try/except around the insert was removed.
  - `finish_trace()` reads the active trace when none is passed, skips the
    update when the row was rolled back (existence check), and `set_root()`
    now accepts an explicit trace.
  - Removed `mark_failed()` / `record_validation_error()` (no trace exists to
    mark before the first save).
- `apps/app_audit/middleware.py` — stashes/resets the draft and the trace
  contextvars, finalises status after the response (no eager DB write).
- `apps/app_audit/models.py` — added `ActionTrace.view_kwargs` (JSON) and
  updated the lifecycle docstring; migration `0002_actiontrace_view_kwargs`.
- `apps/app_audit/admin.py` — `view_kwargs` added to the read-only admin.
- `apps/app_base/models.py` — `save()` wrapped in `transaction.atomic()`;
  `_record_provenance()` now propagates audit-write failures.
- Tests
  - `apps/app_audit/tests/test_middleware.py` rewritten for the lazy design:
    no trace without a save / on exception before save, flush on first save,
    one trace shared by subsequent saves, view name + kwargs, forwarded IP,
    payload redaction, uploaded file names, rollback removes trace with
    writes, trace-insert failure rolls back the business write, derived saves.
  - `apps/app_audit/tests/test_context.py` extended: payload sanitising
    (redaction, unserialisable values, lists failure, `__files__`), draft
    lifecycle, `set_root` guards, `finish_trace` root/unsaved/save-failure,
    `record_save` skips audit models.

## Verification

- `manage.py check` clean; `manage.py makemigrations --check` clean.
- `.venv/bin/python manage.py test apps --parallel=10 --keepdb` → 1669 tests OK.
- Coverage (full `apps` suite, serial): `apps/app_audit/context.py` and
  `apps/app_audit/middleware.py` at 100%; the changed `BaseModel.save` lines
  covered. (Repo-wide 100% was not achievable before this change either — the
  pre-existing `htmlcov/` report showed 82%.)

## Not implemented (follow-up)

- Export/import of actions into a fresh app (bundle schema, reference
  registry, replay command) — designed earlier in this conversation, deferred
  to a later plan; `view_kwargs` here is the capture groundwork for it.
