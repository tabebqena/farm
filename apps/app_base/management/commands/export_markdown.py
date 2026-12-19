"""``manage.py export_markdown`` — render the database as one Markdown file.

NotebookLLM (and most LLM notebook tools) accept Markdown but not SQLite files
or JSON dumps, so this command turns the live database into a single readable
document: a section per app, a subsection per model, and one Markdown table per
model. Foreign keys are rendered as ``Name (#id)``, choice fields keep the
stored code plus a label appendix, and money is formatted with the project's
currency symbol.

The document is meant for a human/LLM reader, not for restoring the database:
audit rows are skipped by default,
and credentials (password hashes, session payloads) are never written.

Examples::

    manage.py export_markdown
    manage.py export_markdown -o exports/farm-database.md
    manage.py export_markdown --include-audit
    manage.py export_markdown --stdout > farm-database.md
"""

from __future__ import annotations

import json
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import django
from django.apps import apps as django_apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import Model
from django.utils import timezone

from apps.app_base.entity_scope import (
    SCOPED_MODEL_LABELS,
    EntityScopeError,
    build_entity_scope,
)

# Apps that belong to the project itself. Everything else (admin, auth,
# contenttypes, sessions, staticfiles) is framework bookkeeping.
PROJECT_APP_PREFIX = "app_"

# Framework apps whose rows are only included on explicit request. Even when
# skipped, they are listed in the overview so the reader knows they exist.
SYSTEM_APPS = {"admin", "auth", "contenttypes", "sessions", "messages", "staticfiles"}

# High-volume provenance apps: excluded by default because their JSON payloads
# drown the business data in an LLM source.
AUDIT_APPS = {"app_audit"}

# Never write secrets into an exported document.
HIDDEN_FIELDS = {
    ("app_base", "User", "password"): "… (hash hidden)",
}

# M2M values are capped so a wide reverse relation cannot produce a huge cell.
DEFAULT_MAX_M2M = 25

EMPTY = "—"

# Business-oriented descriptions for the app sections. The app modules only
# carry boilerplate docstrings ("The app_x Django application package.").
APP_DESCRIPTIONS = {
    "app_base": (
        "Shared infrastructure: the custom User (staff officer account), the "
        "BaseModel timestamps/soft-delete machinery, reversal helpers, managers, "
        "navigation and logging."
    ),
    "app_entity": (
        "The participants of the business — Entity (person, project, vendor, "
        "client, system/world funds), their contact details, project "
        "stakeholders and financial spending categories."
    ),
    "app_transaction": (
        "The ledger: each Transaction moves money between two entity funds and "
        "belongs to the Operation that created it."
    ),
    "app_operation": (
        "The business events recorded by users (sales, purchases, expenses, "
        "loans, transfers, births/deaths, consumption, corrections), their "
        "expense lines and attachments."
    ),
    "app_adjustment": (
        "Post-facto corrections applied to an invoice or a financial operation."
    ),
    "app_inventory": (
        "Stock: the product-template catalog, individual products "
        "(animals/commodities), invoice lines and physical movement lines."
    ),
    "app_animal": "Veterinary and health records attached to individual animals.",
    "app_note": "Free-text notes scoped to one project or to the whole app.",
    "app_audit": (
        "Provenance trail: one ActionTrace per mutating request and one SaveLog "
        "per saved row."
    ),
    "app_replay": "Recorded executions of the audit replay engine.",
}

# Parent-before-child ordering inside an app (unlisted models keep the
# alphabetical fallback).
MODEL_ORDER = {
    "app_entity": [
        "Entity",
        "Stakeholder",
        "ContactInfo",
        "EntityFile",
        "FinancialCategory",
        "FinancialCategoriesEntitiesRelations",
    ],
    "app_operation": ["Operation", "ExpenseLine", "OperationAttachment"],
    "app_inventory": [
        "ProductTemplate",
        "Product",
        "InvoiceItem",
        "InventoryMovementLine",
        "ProductCapitalValuation",
    ],
    "app_adjustment": [
        "Adjustment",
        "InvoiceItemAdjustment",
        "InvoiceItemAdjustmentLine",
    ],
}


# --------------------------------------------------------------------------- #
# Small formatting helpers
# --------------------------------------------------------------------------- #
def _clean_text(text: str) -> str:
    """Collapse newlines/whitespace and escape Markdown table separators."""
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return text.replace("|", "\\|")


def _short(value: str, limit: int) -> str:
    """Trim *value* to *limit* characters (``limit=0`` means no trimming)."""
    if limit and len(value) > limit:
        return value[: limit - 1].rstrip() + "…"
    return value


def _number(value: Decimal) -> str:
    """Format a decimal with thousands separators and four places."""
    return f"{value:,.4f}"


def _object_label(obj: Any) -> str:
    """A compact, human-readable label for a related object.

    ``__str__`` is used when it is short and informative; generic fallbacks keep
    operation/product reprs from dominating a table cell.
    """
    for attr in ("name", "username", "title", "codename"):
        value = getattr(obj, attr, None)
        if isinstance(value, str) and value.strip():
            return _clean_text(value)

    label = _clean_text(str(obj))
    if len(label) > 60:
        label = label[:59].rstrip() + "…"
    return label


def _field_value(
    instance: Model, field, text_limit: int, max_m2m: int, scope=None
) -> str:
    """Render one field of *instance* as a table cell.

    With *scope* set (entity-scoped export), relation cells only show rows
    inside the scope; references to out-of-scope rows render as ``—`` so an
    unrelated entity name can never leak through a label or M2M list.
    """
    model = instance._meta.model
    hidden = HIDDEN_FIELDS.get((model._meta.app_label, model.__name__, field.name))
    if hidden:
        return hidden

    # Many-to-many (forward declared): "A (#1), B (#2)".
    if field.many_to_many:
        try:
            related_qs = getattr(instance, field.name).all()
            if scope is not None:
                allowed = scope.ids_for(field.related_model._meta.label)
                if not allowed:
                    return EMPTY
                related_qs = related_qs.filter(pk__in=allowed)
            related = list(related_qs[: max_m2m + 1])
        except Exception:  # pragma: no cover - defensive, table may be absent
            return EMPTY
        if not related:
            return EMPTY
        rendered = [f"{_object_label(obj)} (#{obj.pk})" for obj in related[:max_m2m]]
        if len(related) > max_m2m:
            rendered.append(f"… +{len(related) - max_m2m} more")
        return _short(", ".join(rendered), text_limit)

    value = getattr(instance, field.attname, None)

    if value is None or value == "":
        return EMPTY

    # Foreign key / one-to-one: resolve to "Label (#id)".
    if field.is_relation:
        try:
            related = getattr(instance, field.name)
        except Exception:  # pragma: no cover - defensive
            return EMPTY
        if related is None:
            return EMPTY
        if scope is not None and not scope.allows(
            related._meta.label, related.pk
        ):
            return EMPTY
        return _short(f"{_object_label(related)} (#{related.pk})", text_limit)

    if isinstance(value, bool):
        return "Yes" if value else "No"

    if isinstance(value, Decimal):
        return _number(value)

    if isinstance(value, datetime):
        # Stored in UTC; the project runs with USE_TZ = True / TIME_ZONE = UTC.
        value = timezone.localtime(value) if timezone.is_aware(value) else value
        if value.time() == time(0, 0):
            # A date stored in a DateTimeField reads as a date.
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M")

    if isinstance(value, (date, time)):
        return value.isoformat()

    if isinstance(value, (dict, list, tuple)):
        try:
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        except TypeError:  # pragma: no cover - defensive
            rendered = str(value)
        return _short(_clean_text(rendered), text_limit)

    if hasattr(value, "name"):  # FieldFile / ImageFieldFile
        return _clean_text(str(value.name or EMPTY))

    return _short(_clean_text(str(value)), text_limit)


def _doc_first_paragraph(obj: Any) -> str:
    """First paragraph of a class docstring, with RST roles stripped."""
    doc = (obj.__doc__ or "").strip()
    if not doc:
        return ""
    paragraph = []
    for line in doc.splitlines():
        line = line.strip()
        if not line:
            if paragraph:
                break
            continue
        if paragraph and line.startswith((":param", ":return", ":raises", ">>>")):
            break
        paragraph.append(line)
    text = " ".join(paragraph)
    # ``:class:`Entity` `` -> ``Entity``; ``:mod:`apps.x` `` -> ``apps.x``.
    for role in ("class", "mod", "func", "meth", "attr", "exc", "data"):
        text = text.replace(f":{role}:`", "").replace("`", "")
    return _clean_text(text)


def _manager(model):
    """The model's default project manager (every row is live)."""
    return getattr(model, "objects", model._base_manager)


def _app_models(app_config) -> list[Model]:
    """Concrete (non-proxy, non-auto) models of an app, parent-first."""
    models = []
    for model in app_config.get_models():
        if model._meta.proxy or model._meta.auto_created:
            continue
        models.append(model)
    order = MODEL_ORDER.get(app_config.label, [])
    index = {name: position for position, name in enumerate(order)}
    return sorted(
        models, key=lambda m: (index.get(m.__name__, len(order)), m.__name__)
    )


def _slug(text: str) -> str:
    """GitHub-flavoured Markdown heading anchor."""
    out = []
    for char in text.lower():
        if char.isalnum() or char in {" ", "-", "_"}:
            out.append(char)
        elif char == ".":
            out.append("")
    return "".join(out).strip().replace(" ", "-")


def _table(headers: Iterable[str], rows: Iterable[Iterable[str]]) -> list[str]:
    """Markdown table lines for *headers* and *rows*."""
    headers = list(headers)
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return lines


class Command(BaseCommand):
    help = (
        "Export the live database as a single Markdown document suitable for "
        "NotebookLLM (one section per app/model, one table per model)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            "-o",
            default="exports/farm-database.md",
            help="Markdown file to write (default: exports/farm-database.md).",
        )
        parser.add_argument(
            "--stdout",
            dest="to_stdout",
            action="store_true",
            help="Write the document to stdout instead of a file.",
        )
        parser.add_argument(
            "--include-system",
            action="store_true",
            help="Include framework rows (users are always included).",
        )
        parser.add_argument(
            "--include-audit",
            action="store_true",
            help="Include app_audit ActionTrace/SaveLog rows (excluded by default).",
        )
        parser.add_argument(
            "--entity-id",
            type=int,
            default=None,
            metavar="ID",
            help=(
                "Scope the export to one Entity (#ID): that entity, its "
                "operations (source or destination), and related rows only."
            ),
        )
        parser.add_argument(
            "--max-rows",
            type=int,
            default=0,
            metavar="N",
            help="At most N rows per model (0 = every row).",
        )
        parser.add_argument(
            "--max-text",
            type=int,
            default=0,
            metavar="CHARS",
            help="Trim long text/JSON cells to CHARS characters (0 = no limit).",
        )

    # ------------------------------------------------------------------ #
    # Document assembly
    # ------------------------------------------------------------------ #
    def handle(self, *args, **options):
        self.include_system = options["include_system"]
        self.include_audit = options["include_audit"]
        self.max_rows = max(0, options["max_rows"])
        self.max_text = max(0, options["max_text"])
        self.scope = None
        entity_id = options.get("entity_id")
        if entity_id is not None:
            try:
                self.scope = build_entity_scope(entity_id)
            except EntityScopeError as exc:
                raise CommandError(str(exc)) from exc

        document = self.build_document()

        # ``dest="to_stdout"`` matters: a ``--stdout`` flag with the default
        # dest would collide with BaseCommand's reserved ``stdout`` stealth
        # option, turning ``self.stdout`` into a bool on the CLI path
        # (``manage.py export_markdown --stdout`` crashed; ``call_command``
        # with an explicit ``stdout=`` masked it).
        if options.get("to_stdout"):
            self.stdout.write(document, ending="")
            return

        path = Path(options["output"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(document, encoding="utf-8")
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {path} ({len(document.splitlines()):,} lines, "
                f"{len(document.encode('utf-8')):,} bytes)."
            )
        )

    def build_document(self) -> str:
        """Return the complete Markdown document as a string."""
        sections = self.collect_sections()
        lines: list[str] = []
        lines += self.render_header()
        lines += self.render_toc(sections)
        lines += self.render_data_model()
        lines += self.render_overview(sections)
        lines += self.render_financial_snapshot()
        for app_config, models in sections:
            lines += self.render_app(app_config, models)
        lines += self.render_choice_appendix()
        lines.append("")
        return "\n".join(lines)

    def collect_sections(self) -> list[tuple[Any, list[Model]]]:
        """Group the models to export by app, in ``INSTALLED_APPS`` order."""
        scope = getattr(self, "scope", None)
        sections = []
        scoped_labels = set(SCOPED_MODEL_LABELS)
        for app_config in django_apps.get_app_configs():
            label = app_config.label
            if scope is not None:
                # A scoped export lists only models that have rows inside the
                # entity's graph; framework/audit tables never participate.
                if label in SYSTEM_APPS or label in AUDIT_APPS:
                    continue
                models = [
                    m
                    for m in _app_models(app_config)
                    if m._meta.label in scoped_labels
                    and scope.has_rows(m._meta.label)
                ]
                if models:
                    sections.append((app_config, models))
                continue
            if label in SYSTEM_APPS and not self.include_system:
                continue
            if label in AUDIT_APPS and not self.include_audit:
                continue
            models = _app_models(app_config)
            if models:
                sections.append((app_config, models))
        return sections

    def render_header(self) -> list[str]:
        now = timezone.now().strftime("%Y-%m-%d %H:%M")
        version = "unknown"
        version_file = Path(settings.BASE_DIR) / "VERSION"
        if version_file.is_file():
            for raw in version_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line and not line.startswith("#"):
                    version = line
                    break
        db = connection.settings_dict
        db_name = Path(str(db.get("NAME", ""))).name or "(unknown)"
        currency = getattr(settings, "CURRENCY_SYMBOL", "")
        scope = getattr(self, "scope", None)
        title = (
            "# Farm Financial Database — Entity Export"
            if scope is not None
            else "# Farm Financial Database — Complete Data Export"
        )

        lines = [
            title,
            "",
            f"- **Generated:** {now} (UTC)",
            f"- **Project version:** {version}",
            f"- **Django version:** {django.get_version()}",
            f"- **Database:** {db.get('ENGINE', '?').rsplit('.', 1)[-1]} · `{db_name}`",
            f"- **Currency:** {currency or 'not configured'}",
            "",
            "## What this document is",
            "",
            "This is a readable export of the **Farm** database: a financial management",
            "platform for a livestock farm business. The domain works like this:",
            "",
            "- **Entities** are the participants: people, projects, vendors, clients and",
            "  the system/virtual funds.",
            "- Each entity has a **Fund** (a wallet) whose balance is derived from",
            "  **Transactions** — the ledger entries that move money between two funds.",
            "- **Operations** are the business events a user records (sale, purchase,",
            "  expense, loan, cash injection/withdrawal, project funding, internal",
            "  transfer, birth, death, consumption, capital valuation, correction).",
            "  Every operation generates its transactions.",
            "- **Inventory** tracks products (animals and commodities) through",
            "  **ProductTemplates**, **Products**, **InvoiceItems** and",
            "  **InventoryMovementLines**.",
            "- **Adjustments** correct an invoice or a financial operation after the",
            "  fact, and **Notes** hold free-text project/app notes.",
            "",
            "## How to read the tables",
            "",
            "- Every record has an `id`; references are written `Name (#id)`, where the",
            "  number is the referenced row's `id`.",
            "- Ledger rows show the operation that created them in the `operation`",
            "  column (e.g. `SALE operation (#95)`); the raw generic-pointer columns",
            "  (`content_type` / `object_id`) are omitted for readability.",
            "- `—` (em dash) means *no value / not applicable*.",
            "- Money and quantities keep two decimal places; the currency is the one",
            "  stated above.",
            "- Booleans read `Yes` / `No`.",
            "- Timestamps are UTC and shown as `YYYY-MM-DD HH:MM`.",
            "- Choice fields keep the stored code (e.g. `SALE`, `PURCHASE_ISSUANCE`);",
            "  the code → label reference is in the appendix at the end.",
            "- IDs are stable inside this export but are not meaningful business numbers.",
            "",
        ]
        if not self.include_audit:
            lines.append(
                "- The audit trail (`ActionTrace`, `SaveLog`) is excluded because it "
                "is provenance metadata, not business data. Add `--include-audit` "
                "to include it."
            )
        if scope is not None:
            anchor = scope.entity
            entity_line = (
                f"- **Entity:** {_clean_text(anchor.name or EMPTY)} "
                f"(#{anchor.pk}) · `{anchor.entity_type}`"
            )
            insert_at = next(
                (i + 1 for i, line in enumerate(lines) if line.startswith("- **Currency:**")),
                None,
            )
            if insert_at is not None:
                lines.insert(insert_at, entity_line)
            else:  # pragma: no cover - header always has the currency bullet
                lines.append(entity_line)
            scope_at = lines.index("## How to read the tables")
            lines[scope_at:scope_at] = [
                "## Scope of this export",
                "",
                f"This document is scoped to **{_clean_text(anchor.name or EMPTY)} "
                f"(#{anchor.pk})**. Only **Operations** where this entity is the "
                "source or destination are included, together with their related "
                "ledger transactions, adjustments, settlements, invoice items, "
                "inventory movements, valuations, products, medical records, "
                "stakeholders, contacts, files, categories, notes and referenced "
                "users.",
                "",
                "Other entities appear only as referenced counterparties or "
                "stakeholders for context. Their other operations, transactions, "
                "products, notes and unrelated project data are intentionally "
                "excluded — do not infer or assume records outside this scope.",
                "",
            ]
        lines.append("")
        return lines

    def render_toc(self, sections) -> list[str]:
        lines = ["## Contents", ""]
        lines.append("1. [How the data fits together](#how-the-data-fits-together)")
        lines.append("1. [Data at a glance](#data-at-a-glance)")
        lines.append("1. [Financial snapshot](#financial-snapshot)")
        for app_config, models in sections:
            anchor = _slug(app_config.label)
            lines.append(f"1. [{app_config.label}](#{anchor}) — {app_config.verbose_name}")
        lines.append("1. [Appendix: choice codes and labels](#appendix-choice-codes-and-labels)")
        lines.append("")
        return lines

    def render_overview(self, sections) -> list[str]:
        lines = [
            "## Data at a glance",
            "",
            "| App | App name | Models | Records |",
            "| --- | --- | --- | --- |",
        ]
        total_models = 0
        total_rows = 0
        for app_config, models in sections:
            app_rows = 0
            for model in models:
                count, _ = self.model_counts(model)
                app_rows += count
            total_models += len(models)
            total_rows += app_rows
            lines.append(
                f"| `{app_config.label}` | {app_config.verbose_name} | "
                f"{len(models)} | {app_rows:,} |"
            )
        lines.append(f"| **Total** | | **{total_models}** | **{total_rows:,}** |")
        lines.append("")

        if not self.include_audit and getattr(self, "scope", None) is None:
            audit_rows = 0
            for label in AUDIT_APPS:
                try:
                    app_config = django_apps.get_app_config(label)
                except LookupError:  # pragma: no cover - app not installed
                    continue
                for model in _app_models(app_config):
                    audit_rows += self.model_counts(model)[0]
            if audit_rows:
                lines += [
                    f"> **Not included:** the audit-trail app (`app_audit`) holds "
                    f"{audit_rows:,} rows of provenance data. Re-run with "
                    "`--include-audit` to add it.",
                    "",
                ]
        return lines

    def model_counts(self, model) -> tuple[int, int]:
        """``(rows that will be exported, live rows)`` — 0s if the table is absent."""
        try:
            live = self._base_queryset(model).count()
        except Exception:
            return 0, 0
        shown = live
        if self.max_rows:
            shown = min(shown, self.max_rows)
        return shown, live

    def render_data_model(self) -> list[str]:
        """Explain the schema, the money flow and how rows are created.

        NotebookLLM-style tools read the tables well but infer relationships
        between them badly. This section states the model explicitly so the
        document is self-describing instead of requiring the reader to guess
        from column names.
        """
        currency = getattr(settings, "CURRENCY_SYMBOL", "")
        lines = [
            "## How the data fits together",
            "",
            "Read this section before answering questions from the tables. The",
            "database is event-sourced: a business event is an **Operation**,",
            "its accounting effect is one or more **Transactions**, and physical",
            "stock is recorded in inventory **movement lines**.",
            "",
            "### The layers",
            "",
            "| Layer | Table | Holds | Does NOT hold |",
            "| --- | --- | --- | --- |",
            "| Participant | `app_entity.Entity` | people, projects, vendors, "
            "clients, and the virtual `System` / `World` funds | a bank balance |",
            "| Event header | `app_operation.Operation` | type, date, source, "
            "destination, amount, officer | line items or ledger rows |",
            "| Ledger | `app_transaction.Transaction` | one debit direction per "
            "row: money/obligation from `source` to `target` | a second row or "
            "a running balance |",
            "| Event detail | `InvoiceItem`, `ExpenseLine`, "
            "`InventoryMovementLine`, `ProductCapitalValuation` | priced lines "
            "and physical moves | the operation total by themselves |",
            "| Correction | `Adjustment`, `InvoiceItemAdjustment` | "
            "post-facto amount / item corrections | a new business event |",
            "",
            "A **Fund** is not a separate table: each Entity *is* the wallet. Its",
            "balance is computed from the payment transactions where the entity",
            "is the source or the target.",
            "",
            "### Money flow (source → target)",
            "",
            "```text",
            "Virtual / external            Internal funds                 Virtual",
            "------------------            --------------                 -------",
            "World  --CASH_INJECTION-->  Person (shareholder)",
            "Person --PROJECT_FUNDING--> Project",
            "Person --LOAN-------------> Person",
            "Project --WORKER_ADVANCE--> Worker",
            "Internal --INTERNAL_TRANSFER--> Internal entity",
            "Client --SALE-------------> Project      (sale proceeds are collected)",
            "Project --PURCHASE/EXPENSE--> Vendor or World",
            "Project --PROJECT_REFUND--> Person",
            "Person --CASH_WITHDRAWAL--> World",
            "System --CORRECTION_CREDIT--> Person or Project",
            "Person/Project --CORRECTION_DEBIT--> System",
            "```",
            "",
            "The `source` column is always the payer; the `target` column is",
            "always the receiver. A sale therefore has the **client as source**",
            "and the project as destination, which is the opposite of a purchase.",
            "",
            "### Issuance vs payment transactions",
            "",
            "Every money operation writes an **issuance** transaction at creation.",
            "One-shot operations (cash injection/withdrawal, project funding/refund,",
            "internal transfer, correction) also write their single payment",
            "immediately. Partially payable operations (purchase, sale, expense,",
            "loan, worker advance) write each payment when it settles — possibly",
            "much later, and possibly in several installments.",
            "",
            "| Suffix | Meaning | Affects fund balance? | Affects payables / receivables? |",
            "| --- | --- | --- | --- |",
            "| `*_ISSUANCE` | the obligation is created (invoice issued) | no | yes |",
            "| `*_PAYMENT` / `SALE_COLLECTION` | cash settles the obligation | yes | yes (decreases it) |",
            "| `*_ADJUSTMENT_INCREASE` / `_DECREASE` | the obligation changes | no | yes |",
            "",
            "So `Project --PURCHASE_ISSUANCE--> Vendor` means *the project owes",
            "the vendor*; the matching `PURCHASE_PAYMENT` is the cash leaving the",
            "project. Counting an issuance as money received (or spent) is the",
            "single easiest way to misread this database.",
            "",
            "### How a row is created",
            "",
            "1. The user submits an operation form. Type-specific validation",
            "   (`clean_source` / `clean_destination`) checks the roles: a sale",
            "   source must be a client of the destination project, a purchase",
            "   destination a vendor, and so on.",
            "2. Entry dates are checked against each party's start date and",
            "   books-lock date (`locked_through`) during validation.",
            "3. The operation row is saved (`full_clean()` runs on every save).",
            "4. The **issuance transaction** is written automatically in the same",
            "   database transaction (`origin = AUTO`).",
            "5. If the operation was paid at creation, the **payment transaction**",
            "   is written too (`origin = AUTO`); later partial payments are",
            "   `origin = MANUAL` and share the operation's transaction batch.",
            "6. Type-specific detail is written: invoice items, expense lines,",
            "   inventory movement lines, or capital valuations.",
            "7. Derived rows are written with a shared `batch_number` / `group_key`",
            "   and an `origin` of `AUTO` (created with the parent) or `MANUAL`",
            "   (created later). Reversals create mirror rows linked by",
            "   `reversal_of`.",
            "",
            "Stock-event operations (**BIRTH**, **DEATH**, **CONSUMPTION**,",
            "**CAPITAL_GAIN**, **CAPITAL_LOSS**) intentionally write **no ledger",
            "transactions**. Their value lives in inventory movement lines and",
            "`ProductCapitalValuation` rows, not in a fund balance.",
            "",
            "### Relationship map",
            "",
            "| Child row | Relationship | Parent row | Cardinality | When created |",
            "| --- | --- | --- | --- | --- |",
            "| `Entity.user` | → `User` | staff account linked to a person | 1:1, optional | entity setup |",
            "| `Stakeholder.parent` | → `Entity` | the project | N:1 | when a person is linked to a project |",
            "| `Stakeholder.target` | → `Entity` | the person in that role | N:1 | same |",
            "| `Operation.source` | → `Entity` | payer / issuing fund | N:1 | with the operation |",
            "| `Operation.destination` | → `Entity` | receiver / receiving fund | N:1 | with the operation |",
            "| `Operation.category` | → `FinancialCategory` | spending category | N:1, optional | with expense-type operations |",
            "| `Transaction.content_type` + `object_id` | → `Operation` | the operation that produced the ledger row | N:1, generic | with the operation |",
            "| `Transaction.reversal_of` | → `Transaction` | the original it cancels | 1:1 | on reversal |",
            "| `InvoiceItem.operation` | → `Operation` | purchase/sale or stock event | N:1 | with the operation |",
            "| `InvoiceItem.product_template` | → `ProductTemplate` | catalog entry | N:1 | with the operation |",
            "| `InvoiceItem.products` | ↔ `Product` | the individual units | M:N | when products are materialised |",
            "| `InventoryMovementLine.operation` | → `Operation` | the event that moved stock | N:1 | with or after the operation |",
            "| `InventoryMovementLine.invoice_item` | → `InvoiceItem` | the line being moved | N:1 | same |",
            "| `InventoryMovementLine.product` | → `Product` | the unit moved | N:1, optional (bulk commodity) | same |",
            "| `ExpenseLine.operation` | → `Operation` | the expense event | N:1 | with the operation |",
            "| `ExpenseLine.category` | → `FinancialCategory` | what the money bought | N:1 | with the line |",
            "| `Adjustment.operation` | → `Operation` | the corrected operation | N:1 | on correction |",
            "| `InvoiceItemAdjustment.adjustment` | → `Adjustment` | the financial side of an item correction | 1:1 | when the item correction is finalised |",
            "| `InvoiceItemAdjustmentLine.invoice_item` | → `InvoiceItem` | the corrected line | N:1 | with the item correction |",
            "| `Product.entity` | → `Entity` | owner of the stock | N:1, optional | when the product is materialised |",
            "| `Product.product_template` | → `ProductTemplate` | catalog entry | N:1 | when the product is materialised |",
            "| `Product.mother` | → `Product` | dam of an animal | N:1, optional | on birth |",
            "| `ProductCapitalValuation.operation` | → `Operation` | capital gain/loss event | N:1 | with the event |",
            "| `ProductCapitalValuation.product` | → `Product` | revalued unit | N:1 | same |",
            "| `MedicalRecord.product` | → `Product` | the animal examined | N:1 | when the record is entered |",
            "| `Note.project` | → `Entity` | the project the note belongs to | N:1, optional | when the note is written |",
            "| `EntityFile.entity` | → `Entity` | document owner | N:1 | on upload |",
            "| `OperationAttachment.operation` | → `Operation` | event the file supports | N:1 | on upload |",
            "",
            "All reversal columns (`Operation.reversal_of`, `Transaction.reversal_of`,",
            "`Adjustment.reversal_of`, `InventoryMovementLine.reversal_of`) point from",
            "the **mirror** row to the **original**. A reversed original keeps its",
            "rows; do not add an original and its mirror together.",
            "",
            "### What each operation type writes",
            "",
            "| `operation_type` | Money direction | Ledger transactions | Detail rows |",
            "| --- | --- | --- | --- |",
            "| `CASH_INJECTION` | World → person | `CASH_INJECTION_ISSUANCE` + `CASH_INJECTION_PAYMENT` | — |",
            "| `CASH_WITHDRAWAL` | person → World | `CAPITAL_WITHDRAWAL_ISSUANCE` + `CAPITAL_WITHDRAWAL_PAYMENT` | — |",
            "| `PROJECT_FUNDING` | person/project → project | `PROJECT_FUNDING_ISSUANCE` + `PROJECT_FUNDING_PAYMENT` | — |",
            "| `PROJECT_REFUND` | project → person | `PROJECT_REFUND_ISSUANCE` + `PROJECT_REFUND_PAYMENT` | — |",
            "| `INTERNAL_TRANSFER` | internal → internal | `INTERNAL_TRANSFER_ISSUANCE` + `INTERNAL_TRANSFER_PAYMENT` | — |",
            "| `LOAN` | lender → borrower | `LOAN_ISSUANCE` + `LOAN_PAYMENT`, later `LOAN_REPAYMENT` | — |",
            "| `WORKER_ADVANCE` | project → worker | `WORKER_ADVANCE_ISSUANCE` + `WORKER_ADVANCE_PAYMENT`, later `WORKER_ADVANCE_REPAYMENT` | — |",
            "| `PURCHASE` | project → vendor/World | `PURCHASE_ISSUANCE` + `PURCHASE_PAYMENT` (one per payment) | `InvoiceItem`, inbound `InventoryMovementLine`, `Product` |",
            "| `SALE` | client → project | `SALE_ISSUANCE` + `SALE_COLLECTION` (one per collection) | `InvoiceItem`, outbound `InventoryMovementLine`, `Product` (sold) |",
            "| `EXPENSE` | project → World/vendor | `EXPENSE_ISSUANCE` + `EXPENSE_PAYMENT` (one per payment) | one or more `ExpenseLine` |",
            "| `BIRTH` | System → project | none | `InvoiceItem`, inbound movement lines, new `Product` |",
            "| `DEATH` | project → System | none | `InvoiceItem`, outbound movement lines, `Product` (dead) |",
            "| `CONSUMPTION` | project → System | none | `InvoiceItem`, outbound movement lines, `Product` (consumed) |",
            "| `CAPITAL_GAIN` | System → project | none | `ProductCapitalValuation` (positive) |",
            "| `CAPITAL_LOSS` | project → System | none | `ProductCapitalValuation` (negative) |",
            "| `CORRECTION_CREDIT` | System → person/project | `CORRECTION_CREDIT_ISSUANCE` + `CORRECTION_CREDIT_PAYMENT` | — |",
            "| `CORRECTION_DEBIT` | person/project → System | `CORRECTION_DEBIT_ISSUANCE` + `CORRECTION_DEBIT_PAYMENT` | — |",
            "",
            "`Adjustment` adds one `*_ADJUSTMENT_INCREASE` / `*_ADJUSTMENT_DECREASE`",
            "transaction against the corrected operation; `InvoiceItemAdjustment`",
            "creates an `Adjustment` in `finalize()`, so item corrections reach the",
            "ledger through that row (never directly).",
            "",
            "### Derived values (computed, not stored)",
            "",
            "| Value | Definition |",
            "| --- | --- |",
            f"| fund balance | sum of **payment** transactions into the entity minus sum out of it, in {currency or 'the project currency'}; issuances are ignored |",
            "| payables | issued obligations the entity must pay minus the payments that settle them (reversal-aware) |",
            "| receivables | issued obligations owed to the entity minus the settlements received |",
            "| project profit / loss | income issuances (sale, purchase-as-vendor, correction credit) minus cost issuances (purchase, expense, sale-as-client, correction debit), reversal-aware |",
            "| stock on hand | from active `InventoryMovementLine` rows (inbound positive, outbound negative); reversed lines and their originals are excluded |",
            "| product status | derived from its movement lines (sold / dead / consumed), not a stored event |",
            "| books lock | `Entity.locked_through` empty = unlocked; entries dated on/before it are rejected |",
            "",
            "### Rules for interpreting this data",
            "",
            "- A reference `Name (#id)` is exact: `#id` is the **primary key of the",
            "  referenced table**, not a global id. `source: Musa (#7)` in a",
            "  transaction means Entity 7, never Operation 7.",
            "- Empty means *none / not recorded*. It does not mean zero and it does",
            "  not mean the relationship was deleted.",
            "- Use `Operation.date` (business date) for period questions, not",
            "  `created_at` (when the row was entered). Backdating is supported.",
            "- `description` and `notes` are free user text (often Arabic). They are",
            "  context, not authoritative amounts; the numeric columns are.",
            "- An `AUTO` origin means *written with the parent event*; `MANUAL` means",
            "  *a later, separate action*. Do not treat them as the same event.",
            "- Only rows present in the export exist. Do not infer missing",
            "  operations, payments or products, and do not assume a person owns a",
            "  project unless a `Stakeholder` row says so.",
            "- A reversal does not delete history: both the original and the mirror",
            "  row are present, linked by `reversal_of`.",
            "- Amounts are in the currency stated at the top; there are no",
            "  multi-currency columns.",
            "",
        ]
        scope = getattr(self, "scope", None)
        if scope is not None:
            anchor = scope.entity
            lines += [
                f"- This export is scoped to {_clean_text(anchor.name or EMPTY)} "
                f"(#{anchor.pk}). Absence of another entity's operations, "
                "transactions or products does not mean they do not exist; "
                "they are intentionally outside this document.",
                "",
            ]
        return lines

    def render_financial_snapshot(self) -> list[str]:
        """Derived balances/payables/receivables at export time."""
        from apps.app_entity.models import Entity

        currency = getattr(settings, "CURRENCY_SYMBOL", "")
        scope = getattr(self, "scope", None)
        lines = [
            "## Financial snapshot",
            "",
            (
                "Derived figures for the scoped entity computed from the ledger "
                "at export time (not stored columns). Amounts are in the export "
                "currency stated at the top."
                if scope is not None
                else "Derived figures computed from the ledger at export time "
                "(not stored\ncolumns). Amounts are in the export currency "
                "stated at the top."
            ),
            "",
        ]

        try:
            if scope is not None:
                entities = [scope.entity]
            else:
                entities = list(Entity.objects.order_by("id"))
        except Exception:  # pragma: no cover - table absent on a bare database
            entities = []

        if entities:
            rows = []
            for entity in entities:
                try:
                    balance = _number(entity.balance)
                    payables = _number(entity.payables)
                    receivables = _number(entity.receivables)
                except Exception:  # pragma: no cover - defensive
                    balance = payables = receivables = EMPTY
                try:
                    profit_loss = (
                        _number(entity.profit_loss())
                        if entity.entity_type == "project"
                        else EMPTY
                    )
                except Exception:
                    profit_loss = EMPTY
                flags = ", ".join(
                    name
                    for name, enabled in (
                        ("internal", entity.is_internal),
                        ("vendor", entity.is_vendor),
                        ("client", entity.is_client),
                        ("worker", entity.is_worker),
                        ("shareholder", entity.is_shareholder),
                    )
                    if enabled
                ) or "—"
                rows.append(
                    [
                        entity.pk,
                        _clean_text(entity.name or EMPTY),
                        entity.entity_type,
                        balance,
                        payables,
                        receivables,
                        profit_loss,
                        flags,
                        "Yes" if entity.active else "No",
                    ]
                )
            lines += _table(
                [
                    "id",
                    "name",
                    "type",
                    f"fund balance ({currency})",
                    "payables",
                    "receivables",
                    "profit / loss (projects)",
                    "roles",
                    "active",
                ],
                rows,
            )
            lines.append("")
        else:
            lines += ["No entities are recorded.", ""]

        return lines

    # ------------------------------------------------------------------ #
    # Per-app / per-model rendering
    # ------------------------------------------------------------------ #
    def render_app(self, app_config, models) -> list[str]:
        lines = [
            "",
            f"## {app_config.label} — {app_config.verbose_name}",
            "",
        ]
        description = APP_DESCRIPTIONS.get(app_config.label)
        if not description:
            description = _doc_first_paragraph(app_config.module)
        if description:
            lines += [description, ""]
        for model in models:
            lines += self.render_model(model)
        return lines

    def columns_to_show(self, model) -> list[tuple[str, Any]]:
        """``(header, renderer)`` pairs for one model's table.

        Transaction rows carry a generic pointer (``content_type`` +
        ``object_id``) to their creating operation; the two raw columns are
        replaced by one resolved ``operation`` column.
        """
        columns: list[tuple[str, Any]] = []
        transaction = model._meta.label == "app_transaction.Transaction"
        scope = getattr(self, "scope", None)
        fields = list(model._meta.concrete_fields) + list(model._meta.local_many_to_many)
        for field in fields:
            if transaction and field.name in {"content_type", "object_id"}:
                continue
            columns.append(
                (
                    field.name,
                    lambda obj, f=field: _field_value(
                        obj, f, self.max_text, DEFAULT_MAX_M2M, scope
                    ),
                )
            )
        if transaction:
            columns.append(("operation", self._transaction_operation))
        return columns

    @staticmethod
    def _transaction_operation(transaction) -> str:
        """Resolve a transaction's generic pointer to ``TYPE operation (#id)``."""
        content_type = transaction.content_type
        model = content_type.model_class() if content_type else None
        if model is None:
            return EMPTY
        try:
            operation = model._base_manager.filter(pk=transaction.object_id).first()
        except Exception:  # pragma: no cover - defensive
            operation = None
        if operation is None:
            return f"{content_type.model} #{transaction.object_id} (missing)"
        operation_type = getattr(operation, "operation_type", None) or content_type.model
        return f"{operation_type} operation (#{operation.pk})"

    def render_model(self, model) -> list[str]:
        lines = ["", f"### {model._meta.label} — {model._meta.verbose_name_plural}", ""]
        description = _doc_first_paragraph(model)
        if description:
            lines += [description, ""]

        shown, live = self.model_counts(model)
        try:
            instances = list(self.model_queryset(model))
        except Exception as error:
            # A model can exist in code before its migration ran (e.g. a fresh
            # checkout with a pending app). Report it instead of failing the
            # whole export.
            lines += [
                f"*Table could not be read ({type(error).__name__}: {error}). "
                "It is probably pending a migration; run `manage.py migrate`.*",
                "",
            ]
            return lines

        if not instances:
            lines += ["*No records.*", ""]
            return lines

        columns = self.columns_to_show(model)
        rows = [[renderer(instance) for _, renderer in columns] for instance in instances]
        lines += _table([header for header, _ in columns], rows)

        notes = [f"{shown:,} row(s)."]
        if self.max_rows and live > self.max_rows:
            notes.append(f"Showing the first {self.max_rows:,} of {live:,} live rows.")
        lines += ["", " ".join(notes), ""]
        return lines

    def _base_queryset(self, model):
        """Rows for *model* before prefetch/slicing, filtered by the scope."""
        queryset = _manager(model)
        scope = getattr(self, "scope", None)
        if scope is not None:
            label = model._meta.label
            if label not in scope.ids:
                return queryset.none()
            queryset = queryset.filter(pk__in=scope.ids_for(label))
        return queryset

    def model_queryset(self, model):
        """Rows for *model*, with FK/M2M prefetching to keep rendering cheap."""
        queryset = self._base_queryset(model).order_by("pk")
        fk_names = [f.name for f in model._meta.concrete_fields if f.is_relation]
        if fk_names:
            queryset = queryset.select_related(*fk_names)
        m2m_names = [f.name for f in model._meta.local_many_to_many]
        if m2m_names:
            queryset = queryset.prefetch_related(*m2m_names)
        if self.max_rows:
            queryset = queryset[: self.max_rows]
        return queryset

    # ------------------------------------------------------------------ #
    # Appendix
    # ------------------------------------------------------------------ #
    def render_choice_appendix(self) -> list[str]:
        """Every choice field's stored code → human label."""
        lines = [
            "",
            "## Appendix: choice codes and labels",
            "",
            "Choice fields are stored as short codes. The tables below are the",
            "lookup used throughout the export.",
            "",
        ]
        for app_config, models in self.collect_sections():
            for model in models:
                rendered = []
                for field in model._meta.concrete_fields:
                    if not field.choices:
                        continue
                    choices = getattr(field, "flatchoices", field.choices)
                    rendered += [
                        "",
                        f"**{model._meta.label}.{field.name}**",
                        "",
                    ]
                    rendered += _table(
                        ["code", "label"],
                        [
                            [_clean_text(str(code)), _clean_text(str(label))]
                            for code, label in choices
                        ],
                    )
                if rendered:
                    lines += rendered
        lines.append("")
        return lines


def build_markdown_document(
    *,
    include_system: bool = False,
    include_audit: bool = False,
    max_rows: int = 0,
    max_text: int = 0,
    entity_id: int | None = None,
) -> str:
    """Build the export in memory (used by the entity notebook upload view).

    Arguments mirror the management-command switches. ``entity_id`` scopes the
    document to one Entity and its related rows; raises
    :class:`~apps.app_base.entity_scope.EntityScopeError` when it is invalid.
    """
    command = Command()
    command.include_system = include_system
    command.include_audit = include_audit
    command.max_rows = max(0, max_rows)
    command.max_text = max(0, max_text)
    command.scope = (
        build_entity_scope(entity_id) if entity_id is not None else None
    )
    return command.build_document()
