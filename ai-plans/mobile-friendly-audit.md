# Mobile-friendly pass — Phase 0 baseline & Phase 1 shell

Status: **Phase 0 and Phase 1 implemented** (2026-12-12). Phases 2–6 remain.

## Goal and acceptance criteria

Every page must be usable on a 360–390px phone, in English (LTR) and Arabic
(RTL), without changing how desktop (1280px+) looks:

1. No page-level horizontal scroll; wide tables may scroll **inside** their
   wrapper.
2. Tap targets ≥ 44×44px on coarse pointers.
3. Form controls ≥ 16px on phones (no iOS focus zoom) with sensible
   `inputmode`.
4. Primary actions reachable without sideways scrolling.
5. Desktop layout unchanged.

## Phase 0 — method and baseline

### The probe

`ui_tests/base.py` gained:

- `set_viewport(width, height, mobile=True)` — Chrome DevTools device
  emulation pinned to the requested width, with touch emulation so
  `(pointer: coarse)` applies. `mobile: False` in the metrics override is
  deliberate: `mobile: True` lets Chrome widen the layout viewport to fit
  overflowing content, which hides the very overflow being measured.
- `layout_metrics()` / `assert_no_horizontal_overflow()` — reports the page
  `scrollWidth` and every element that sticks out of the viewport **unless a
  horizontally scrolling ancestor clips it** (`body`/`html` are deliberately
  not counted, so `body { overflow-x: hidden }` cannot mask a problem).
- `FARM_UI_VIEWPORT`, `FARM_UI_CHROME_BINARY`, `FARM_UI_CHROME_PROFILE` env
  knobs (needed for snap-packaged Chromium, whose profile must live under the
  snap-visible home).

`ui_tests/global/test_mobile.py` seeds a populated world (cash withdrawals, a
loan, a purchase, stock and stakeholders) because empty states are trivially
narrow, then loads each page pattern at 390×844. A guard test injects a 600px
element and proves the probe sees it — a probe that silently passes everything
would make the suite worthless.

### Template inventory (121 templates)

| Area | Templates | Pattern / risk |
|---|---|---|
| `app_operation` | 55 | Generic form, sale/purchase wizards + steps, formset snippets, detail snippets — highest risk (dense rows, button rows) |
| `app_entity` | 17 | List (cards), detail (tabs, forms), 7-step setup wizard |
| `app_inventory` | 10 | Stock detail/history tables, movement form (table form), product/template detail |
| `templates/` (root) | 10 | `base.html`, nav row, auth/password, 4 error pages, admin index |
| `app_report` | 9 | 6 statement tables sharing `_report_styles.html` |
| `app_transaction` | 5 | Receivables/payables/payment tables, detail, reverse form |
| `app_adjustment` | 4 | Record/reverse adjustment forms |
| `app_base` | 4 | Login, profile, profile edit, reusable `form_field.html` |
| `app_note` | 4 | List, form, note card/body snippets |
| `app_audit` | 3 | Activity and trace tables |

Out of scope: `operation_export_pdf.html` (print layout), generated docs site,
export scripts. Django admin is upstream-responsive (smoke check only).

### Measured baseline at 390px

| Page | Overflow | Cause |
|---|---|---|
| Stock history | 15 elements, table 730px wide | `.table-responsive { overflow: visible !important }` — wrapper never clipped |
| Entity list | 3 elements, 7px | Card header flex row: text child lacks `min-width: 0` (Phase 3b) |
| Create operation form | 2 elements, 97px | Footer button row does not wrap (Phase 3d) |
| Login | 0 | — |
| All other seeded pages | 0 | — |

A grep confirmed **no table anywhere contains a dropdown menu** (only two
Bootstrap collapse toggles in detail snippets, which expand in place), so
restoring scroll on table wrappers on mobile is safe.

## Phase 1 — global shell (implemented)

`static/css/main.css`:

- `#main-content` padding is now `0.75rem` → `1.25rem` (≥576px) → `2rem`
  (≥768px); nested `.container` inside the base `.container-fluid` loses its
  extra gutter below 576px.
- `.table-responsive` keeps `overflow: visible` on desktop but becomes
  `overflow-x: auto` below 768px with momentum scrolling.
- `.pagination { flex-wrap: wrap }`.
- Flash messages: positioning and the alert frame moved out of `base.html`
  inline styles into `.message-container` / `.alert-message`; on phones the
  stack becomes a full-width sheet with 0.5rem side padding.
- Phones: form controls, textareas, searchable-select inputs and line-row
  amount inputs render at `1rem` (16px) to stop iOS focus zoom.
- `@media (pointer: coarse)`: buttons, dropdown items, page links, form
  controls and the navbar toggler get `min-height: 2.75rem`; language and
  amount stepper buttons also get `min-width: 2.75rem`; dense `.line-row`
  rows grow via `--line-control-height`.
- `img { max-width: 100%; height: auto }` so images never exceed their card.

`templates/base.html`: flash-message inline styles replaced by the classes
above (rendering unchanged on desktop).

### Verification

- `ui_tests.global.test_mobile` — 6 tests green at 390×844, including:
  every seeded page fits; a wide table scrolls inside its wrapper; controls
  are ≥16px and ≥44px; the navbar collapses and opens; the probe detects a
  deliberately over-wide element.
- Existing desktop UI tests (`test_entities`, `test_crosscutting`) still
  green at 1366×768.
- `.venv/bin/python manage.py check` — no issues.

### Known debt (tracked in `MobileLayoutUiTests.KNOWN_OVERFLOW`)

| Page | Owner |
|---|---|
| Entity list card header (7px) | Phase 3b |
| Create-operation footer buttons (97px) | Phase 3d |

## How to run the mobile suite

```bash
.venv/bin/python manage.py test ui_tests.global.test_mobile --keepdb
```

Serial only (the UI suite is not parallel-safe). On snap Chromium:

```bash
FARM_UI_CHROME_BINARY=/snap/bin/chromium \
FARM_UI_CHROME_PROFILE="$HOME/snap/chromium/common/oc-profile" \
  .venv/bin/python manage.py test ui_tests.global.test_mobile --keepdb
```

## Remaining work

- **Phase 2** — shared components: `navigation_row.html` chips, `form_field.html`,
  create-form snippets, detail snippets (two unwrapped tables), a shared
  pagination partial (page range is currently rendered in full, ~10 templates),
  searchable-select/amount-input touch sizing, conditional `autofocus`.
- **Phase 3** — page sweeps: auth/list pages, detail pages, forms and wizards
  (highest risk), report/table conversion via `_report_styles.html`.
- **Phase 4** — JS/touch interactions (tap-outside close, cloned formset rows).
- **Phase 5** — re-verify every page in Arabic RTL.
- **Phase 6** — desktop screenshot diff, full mobile regression, release notes.
