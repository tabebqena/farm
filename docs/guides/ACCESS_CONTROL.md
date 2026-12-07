# Access Control: Staff vs Read-Only Accounts

The farm UI has two access levels for authenticated accounts:

| Account | Capability | Typical use |
|---|---|---|
| **Staff** (`is_staff=True`) | Full operator: create and change entities, operations, periods, inventory, adjustments and transactions, plus the Django admin. | Bookkeeper / farm manager |
| **Non-staff** (`is_staff=False`) | **Read-only** across the ledger. Can still manage their own account and write notes. | Owner, auditor, accountant review |

There is no separate role or permission table: `is_staff` is the write
capability. The predicate is exposed as:

- `User.can_write` / `User.is_read_only` (`apps/app_base/models.py`)
- the `can_write` template variable, injected by
  `apps.app_base.context_processors.permissions`

## Creating a read-only account

1. Sign in to the Django admin as a superuser.
2. **Users → Add user**, choose a username and password.
3. Leave **Staff status** unchecked. (Group/model permissions are irrelevant
   for the app UI; only staff status gates writes.)
4. Save. The account can now sign in and read, but every ledger write returns
   **403 Forbidden**.

To promote the account later, tick **Staff status** in the admin.

## What a read-only account can do

Everything read-only: entity list and detail, operations, periods, inventory,
reports, audit/activity, and notes they are allowed to see.

Self-service writes that stay available (the allowlist in
`farm.middlewares.READONLY_ALLOWED_VIEW_NAMES`):

- sign in and sign out;
- switch the UI language;
- edit their own profile;
- change their own password;
- create notes and edit their own notes (the note view still applies its
  author-or-staff rule).

## How enforcement works

1. **`farm.middlewares.LoginRequiredMiddleware`** requires a session for every
   page except login, health, the admin index and the language switch.
2. **`farm.middlewares.ReadOnlyMiddleware`** rejects every unsafe HTTP method
   (`POST`, `PUT`, `PATCH`, `DELETE`) from an authenticated non-staff account
   with `PermissionDenied` → `templates/403.html`, unless the resolved view is
   in `READONLY_ALLOWED_VIEW_NAMES`. This is the server-side guarantee and
   covers views that never had an `is_staff` check of their own. Unresolvable
   URLs still produce a normal 404.
3. **UI hiding** is convenience only: templates read `can_write` and hide
   create/edit/reverse/close/upload controls, and
   `get_navigation_context(..., can_write=...)` drops related links whose target
   view is in `apps.app_base.navigation.WRITE_VIEW_NAMES`. Never rely on hidden
   buttons for security.

## Adding or changing write flows

- **New mutating view:** it is denied to read-only accounts automatically. If it
  appears in the navigation row, add its URL name to `WRITE_VIEW_NAMES` so the
  link is hidden too; gate direct buttons with `{% if can_write %}`.
- **New self-service write:** add the view name to
  `READONLY_ALLOWED_VIEW_NAMES` only when it cannot change ledger data, and
  document why in the set's comment.
- **New tests:** extend `apps/app_base/tests/test_readonly_access.py` with the
  reader's GET (allowed) and POST (403) behaviour.

## Deferred: per-user data visibility

Read-only users currently see **all** data. `Entity.user` already links an
entity to a login account, so a later phase can scope the entity list, detail,
operations, periods and reports to `request.user.entity` and return 404 for
other entities. That change is separate from write enforcement and needs its own
tests.
