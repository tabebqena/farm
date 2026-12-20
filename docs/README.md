# Documentation

Organized by topic for easy navigation.

## Categories

- **[Guides](guides/)** - Project guides, feature overviews, logging, and test suites
  - [Access Control](guides/ACCESS_CONTROL.md) - Staff (writers) vs read-only accounts, enforcement and the self-service allowlist
  - [Arabic / i18n](guides/I18N.md) - Arabic workflow, code rules, RTL, formats and glossary
  - [Backup & Restore](guides/BACKUP_RESTORE.md) - Scheduled backups to Google Drive, restore runbook
  - [NotebookLM Sync](guides/NOTEBOOKLM_SYNC.md) - Per-entity NotebookLM notebook UID + saved export range (BASE then change-time DELTAs), entity-detail link/button and ENTITY_ID host cron (official API; delete only superseded chains)
  - [Money & quantity precision](guides/MONEY_PRECISION.md) - Four-decimal storage, invoice rounding tolerance, backend notes
  - [Logging](guides/logging/) - Logging standards and implementation guides
  - [Testing](guides/testing/) - Test coverage and test suite documentation

## API reference

- **[API reference](api-docs/index.html)** - pydoc-generated pages from the
  code docstrings. Regenerate (and serve) with
  `.venv/bin/python debug_tools/docs.py build`.

## Specifications

- **[Entities](entities/)** - Entity area specifications (`app_entity`)
- **[Operations](operations/)** - Operation type specifications
- **[Features](features/)** - Feature specifications
  - [Operation export](features/operation_export.md) - CSV/PDF/Markdown download of a filtered operation list
  - [Notes](features/notes.md) - Project/app-wide notes with private/visible access
  - [Bad-debt write-off](features/settlement.md) - Non-cash write-off of uncollectible sale/worker-advance receivables
