# Complete Arabic (ar) support

Status: **implemented** (2026-12-12, v1.53.0).

## Goal

Make Arabic a complete UI language: every user-visible string translated, RTL
layout and typography correct, locale formats consistent with the money model,
and a repeatable workflow so the catalog cannot silently fall back to English.

## Baseline (measured before the change)

- Infrastructure existed: `LocaleMiddleware`, `i18n_patterns`, `/i18n/setlang`,
  EN/AR switcher, Bootstrap RTL, RTL icon flipping, RTL error pages/PDF, and a
  1,217-entry catalog that was complete as of 2026-09-02.
- ~353 strings added after that pass were missing from the catalog.
- Whole surfaces were never wrapped, so `makemessages` could not see them:
  navigation titles/breadcrumbs/related labels (`apps/app_base/navigation.py`),
  `OperationType`/`TransactionType` labels (transaction labels rendered raw
  codes such as `PURCHASE_ISSUANCE`), 103 `messages.*` calls, 152
  `ValidationError`s, 39 form labels/help texts, 37 verbose names, and 6
  templates.
- Django's built-in `ar` formats use `,` for decimals and `.` for thousands,
  clashing with `1,234.56` money rendering and IMask inputs.
- No Arabic typeface (Inter has no Arabic glyphs).
- Audit `reason_text` was English-only in the UI.
- No tests for Arabic, no catalog guard.

## What was implemented

1. **Tooling** — GNU gettext workflow documented; `manage.py i18n_audit`
   reports empty entries and gettext-wrapped strings missing from the catalog
   (exits non-zero with `--strict`).
2. **Extractable strings**
   - Navigation refactored to stable keys (`entities`, `operations`,
     `source_entity`, …) with `gettext_lazy` labels; per-view
     `request.navigation_overrides` now key on the key, not the English label.
   - `OperationType` labels translated and made readable; `TransactionType`
     labels replaced raw codes with readable `… — obligation / payment /
     collection / repayment / adjustment` labels.
   - Remaining Python UI text wrapped across all apps (messages, validation
     errors, form labels/help texts, verbose names, report headings, audit
     reason catalog).
   - Remaining template text wrapped; direction now comes from
     `{% get_current_language_bidi %}`; JS strings flow from translated
     `data-*` attributes.
3. **Catalog** — regenerated, fuzzy guesses cleared and re-translated, compiled:
   1,786 entries, **0 untranslated, 0 fuzzy**.
4. **Formats and currency** — `farm/formats/ar/formats.py` keeps Western digits
   with `1,234.56` grouping and Arabic month names, accepts day-first and ISO
   date input; `display_currency_symbol()` returns `E£` (en) / `ج.م` (ar).
5. **Typography/RTL** — self-hosted Cairo (OFL) with an RTL font stack; numeric
   cells keep their LTR monospace treatment.
6. **Audit UI** — `reason_code`, `kind` and `status` translate at display time;
   stored `reason_text` and the Markdown export stay English (evidence/machine
   contract).
7. **Tests** — `apps/app_base/tests/test_i18n.py` covers catalog completeness,
   placeholder parity, formats, currency symbol, navigation translation/keyed
   overrides, and runs the audit command.

## Verification

- `manage.py i18n_audit --strict` → “Arabic catalog is complete.”
- `manage.py check` clean; `makemigrations --check` clean.
- `manage.py test apps --parallel=10 --keepdb` → all tests pass.
- Selenium UI suite not run (serial-only by project convention).

## Follow-ups (not required for parity)

- Normalize Arabic-Indic digits typed into amount/quantity inputs (currently
  dropped by IMask; display intentionally uses Western digits).
- Arabic UI Selenium pass for bidi/visual regressions (screenshots).
- Translator review of the glossary in `docs/guides/I18N.md` and long-form
  help texts.
