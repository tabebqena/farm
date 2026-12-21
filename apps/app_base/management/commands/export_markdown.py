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
from dataclasses import dataclass
from datetime import date, datetime, time, timezone as dt_timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import django
from django.apps import apps as django_apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import Model, Q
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

# Operational bookkeeping models that are not part of the business export.
INTERNAL_MODELS = {"app_entity.EntityNotebookExport"}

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
        "ExpenseLineAdjustment",
        "PriceAdjustment",
    ],
}


# --------------------------------------------------------------------------- #
# Small formatting helpers
# --------------------------------------------------------------------------- #
@dataclass
class MarkdownExport:
    """Rendered export plus the range metadata the upload flows need."""

    document: str
    changed_rows: int
    is_delta: bool
    since: datetime | None
    until: datetime | None


def parse_export_timestamp(value: str | datetime | None, label: str) -> datetime | None:
    """Parse an ISO timestamp (date, naive, or aware) into an aware UTC value."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value).strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{label} must be an ISO date/time, got {raw!r}") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt_timezone.utc)
    return parsed.astimezone(dt_timezone.utc)


def _format_timestamp(value: datetime | None) -> str:
    if value is None:
        return EMPTY
    value = value.astimezone(dt_timezone.utc)
    return value.strftime("%Y-%m-%d %H:%M:%S UTC")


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
        if model._meta.label in INTERNAL_MODELS:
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
            "--since",
            default=None,
            metavar="ISO",
            help=(
                "Delta export: include only entity-scoped rows whose "
                "created_at or updated_at is after this UTC/ISO timestamp."
            ),
        )
        parser.add_argument(
            "--until",
            default=None,
            metavar="ISO",
            help=(
                "Upper change-time cut-off for the export (UTC/ISO timestamp). "
                "Used together with --since for a delta range."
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
        self.range_since = None
        self.range_until = None
        try:
            self.range_since = parse_export_timestamp(
                options.get("since"), "--since"
            )
            self.range_until = parse_export_timestamp(
                options.get("until"), "--until"
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        if self.range_since is not None and self.range_until is None:
            self.range_until = timezone.now()
        if (
            self.range_since is not None
            and self.range_until is not None
            and self.range_until < self.range_since
        ):
            raise CommandError("--until must not be before --since")
        entity_id = options.get("entity_id")
        if entity_id is not None:
            try:
                self.scope = build_entity_scope(entity_id)
            except EntityScopeError as exc:
                raise CommandError(str(exc)) from exc

        export = self.build_export()
        document = export.document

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
        return self.build_export().document

    def build_export(self) -> MarkdownExport:
        """Build the document and its range/row metadata."""
        sections = self.collect_sections()
        self._count_cache = {}
        self.exported_row_count = 0
        for _app_config, models in sections:
            for model in models:
                self.exported_row_count += self.model_counts(model)[1]
        lines: list[str] = []
        lines += self.render_header()
        lines += self.render_toc(sections)
        lines += self.render_data_model()
        lines += self.render_overview(sections)
        for app_config, models in sections:
            lines += self.render_app(app_config, models)
        lines += self.render_choice_appendix()
        lines.append("")
        return MarkdownExport(
            document="\n".join(lines),
            changed_rows=self.exported_row_count,
            is_delta=self.range_since is not None,
            since=self.range_since,
            until=self.range_until,
        )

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
                # With a change-time range, a table with no rows in the range
                # is omitted from the delta document.
                if label in SYSTEM_APPS or label in AUDIT_APPS:
                    continue
                models = [
                    m
                    for m in _app_models(app_config)
                    if m._meta.label in scoped_labels
                    and scope.has_rows(m._meta.label)
                    and self._has_export_rows(m)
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
        since = getattr(self, "range_since", None)
        until = getattr(self, "range_until", None)
        exported_rows = getattr(self, "exported_row_count", 0)
        title = (
            "# Farm Financial Database — Entity Export"
            if scope is not None
            else "# Farm Financial Database — Complete Data Export"
        )
        if since is not None:
            mode_label = "Delta (changes only)"
            range_label = (
                f"{_format_timestamp(since)} → {_format_timestamp(until)}"
            )
        elif until is not None:
            mode_label = "Base (complete snapshot)"
            range_label = f"complete through {_format_timestamp(until)}"
        else:
            mode_label = "Complete"
            range_label = "all rows"

        lines = [
            title,
            "",
            f"- **Generated:** {now} (UTC)",
            f"- **Export mode:** {mode_label}",
            f"- **Export range (change-time):** {range_label}",
            f"- **Rows in this export:** {exported_rows:,}",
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
            "- **Entity types are `project`, `person`, `system` and `world`.** Vendor,",
            "  client, worker and shareholder/stakeholder are **roles**, not entity",
            "  types: project, person and world entities can act in these roles in",
            "  operations/relationships (project/person carry the role flags",
            "  `is_vendor`, `is_client`, `is_worker`, `is_shareholder` and",
            "  `Stakeholder` rows; `world` acts as the external/vendor-like",
            "  counterparty); `system` is a virtual bookkeeping counterparty only.",
            "  Read the role flags/Stakeholder rows — never infer a role from",
            "  `entity_type`.",
            "- A project or person is a **Fund** (a wallet) whose balance is derived",
            "  from **Transactions**. `World`/`System` are virtual counterparties, not",
            "  real bank wallets; their fund entries are outside/contra bookkeeping.",
            "- **Operations** are the business events a user records (sale, purchase,",
            "  expense, loan, cash injection/withdrawal, project funding, internal",
            "  transfer, birth, death, consumption, capital valuation, correction).",
            "  Every cash money operation generates its transactions; stock-event",
            "  operations (birth, death, consumption, capital gain/loss) generate",
            "  inventory movements/valuations instead of ledger transactions.",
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
        lines += [
            "",
            "## Reversal policy",
            "",
            "- A reversal never deletes or edits the original. It creates a mirror",
            "  row whose `reversal_of` points to the original's id; ledger mirror",
            "  rows have source/target swapped, and both rows remain in the data.",
            "- Never count an original and its mirror as two independent events.",
            "  For all-time totals of obligations and P&L, exclude the original and",
            "  its mirror together. For a dated period, count the original in its",
            "  own period and count the mirror in the mirror's period with the",
            "  opposite effect (or negate mirror rows when matching a bucket).",
            "- For fund balances, payment mirror rows swap source/target and cancel",
            "  their original automatically when payment rows are summed. Issuances,",
            "  adjustments, bad-debt write-offs and stock rows never affect fund",
            "  balances.",
            "- For stock on hand, ignore mirror `InventoryMovementLine` rows",
            "  (`reversal_of` set) and originals that have a reversal mirror",
            "  (`reversed_by` present); product status derives from active movements.",
            "- This applies to every reversible record (`Operation`, `Transaction`,",
            "  `Adjustment`, `InvoiceItemAdjustment`, `ExpenseLineAdjustment`,",
            "  `PriceAdjustment`, `InventoryMovementLine`): `reversal_of` always points",
            "  from the mirror to the original. A reversed original is still present,",
            "  not deleted. For adjustment headers and audit rows, `is_active = No`",
            "  marks a superseded or reversed row; only `is_active = Yes` rows are live.",
            "",
            "## Adjustment mechanics",
            "",
            "- Adjustments apply only to `PURCHASE`, `SALE` and `EXPENSE` operations",
            "  (a purchase from `World` is fully settled and cannot be adjusted). They",
            "  never modify the original `Operation.amount` or original transactions.",
            "- There is **one active accounting `Adjustment` header per operation**",
            "  (`is_active = Yes`; a partial unique constraint allows one). It is",
            "  immutable and changed only by reverse-and-replace: the old header is",
            "  reversed (its mirror is inactive) and a new active header is issued",
            "  for the operation's net adjustment. A zero net adjustment leaves no",
            "  active header. Its `type` is one of the six generic header codes",
            "  (`PUR_HEAD_INC`, `PUR_HEAD_DEC`, `SALE_HEAD_INC`, `SALE_HEAD_DEC`,",
            "  `EXP_HEAD_INC`, `EXP_HEAD_DEC`); its `amount` is a snapshot equal to",
            "  its own issuance transaction, not a calculation source.",
            "- Each active header writes exactly one non-cash ledger transaction",
            "  (type `*_ADJUSTMENT_INCREASE` keeps the operation's direction;",
            "  `*_ADJUSTMENT_DECREASE` flows counter-direction, the operation's",
            "  target becomes source). It is not a payment and never changes a fund",
            "  balance; it changes payables/receivables, project P&L and the",
            "  operation's effective amount.",
            "- **Transactions are authoritative for money**, not `Adjustment.amount`",
            "  or the audit rows. Effective amount of an operation = sum of its",
            "  active obligation transactions: issuance + adjustment increases −",
            "  adjustment decreases, excluding payment/settlement rows and excluding",
            "  reversal mirrors and reversed originals. Use the `Transaction.operation`",
            "  link and ignore rows with `reversal_of` set or `reversed_by` present.",
            "  For an as-of/business-day calculation, count the original up to its",
            "  date and its mirror only from the mirror's date.",
            "- Line and price corrections are **audit rows linked to the operation**,",
            "  not 1:1 to the accounting header. Each has at most one active row",
            "  (`is_active = Yes`) per item, line or operation: recording a change",
            "  auto-reverses the previous active row (a mirror row with",
            "  `reversal_of` and reason \"Superseded by a newer adjustment.\") and",
            "  stores a complete baseline-relative snapshot. Reversing the active row",
            "  reverses it and refreshes the operation header, returning the line or",
            "  total to baseline.",
            "- `InvoiceItemAdjustment` records one item change on a `PURCHASE`/`SALE`",
            "  (`kind` `ADDED` or `EDITED`; `new_quantity` and `new_unit_price` are",
            "  the target snapshot, quantity `0` is a financial removal; the baseline",
            "  is `0/0` for an added item). `quantity_delta` / `value_delta` are",
            "  derived from the baseline and the prior active state;",
            "  `InvoiceItem.adjusted_*` fields use active, non-reversed, non-mirror",
            "  rows; added items are moved manually later.",
            "- `ExpenseLineAdjustment` records one expense-line change (`kind`",
            "  `ADDED`, `EDITED` or `REMOVED`; `previous_amount`, `new_amount` and",
            "  `delta` are baseline-relative). The base `ExpenseLine.amount` stays",
            "  immutable and `effective_amount` applies the active row (a removed",
            "  line becomes zero and its row is kept, never deleted).",
            "- `PriceAdjustment` is the sibling audit row for a signed total",
            "  adjustment without touching child lines: one active row per operation,",
            "  snapshot `previous_amount = 0`, signed `new_amount`, and",
            "  `delta = new_amount` (may be negative). It carries `kind` (a",
            "  reason/category code) and feeds the same operation header.",
            "- Several item/line changes submitted in one action share a",
            "  `batch_number`; rows created together keep the operation's batch",
            "  numbering. Reversing a header that is still the operation's current",
            "  aggregate is rejected: reverse the active line/price row instead (or",
            "  a standalone header when no active audit rows exist).",
            "- General adjustment kinds require a `reason`. Bad-debt write-offs",
            "  (`ObligationSettlement` / `*_BAD_DEBT_WRITE_OFF`) are **not**",
            "  adjustments; legacy `SALE_WRITE_OFF` rows are historical adjustments.",
            "",
        ]
        if since is not None:
            lines += [
                "## Delta export — how to merge with earlier sources",
                "",
                "- This file is a **delta**: it contains only entity-scoped rows",
                "  created or updated in the change-time range shown above (`created_at`",
                "  / `updated_at`). The earlier base and delta sources remain part of",
                "  the notebook and must be kept.",
                "- Treat all sources for this entity as one dataset. Identify each row",
                "  by `(table, id)`; where the same `(table, id)` appears in more than",
                "  one source, use the copy from the newest source (latest",
                "  `updated_at`, or the later export range). Never add duplicate copies",
                "  of the same `(table, id)` together.",
                "- Rows absent from this delta have not changed since the previous",
                "  range. References `Name (#id)` may point to unchanged rows that",
                "  live in an earlier source.",
                "- Reversals can arrive across sources: a mirror row in this delta may",
                "  reference an original in an earlier source; apply the reversal",
                "  policy across the merged dataset.",
                "- Deletions are not represented in an append-only delta. Use the",
                "  merged current dataset and reversal rows to determine active",
                "  records.",
                "",
            ]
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
                *(
                    [
                        "",
                        f"This document covers the change-time range "
                        f"**{_format_timestamp(since)} → "
                        f"{_format_timestamp(until)}**: only rows created or "
                        "updated inside that range are listed. Apply the delta "
                        "merge rules above when combining with earlier sources.",
                    ]
                    if since is not None
                    else []
                ),
                "",
            ]
        lines.append("")
        return lines

    def render_toc(self, sections) -> list[str]:
        lines = ["## Contents", ""]
        lines.append("1. [How the data fits together](#how-the-data-fits-together)")
        lines.append("1. [Data at a glance](#data-at-a-glance)")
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

    def _has_export_rows(self, model) -> bool:
        """True when *model* has at least one row inside the current scope/range."""
        try:
            return self._base_queryset(model).exists()
        except Exception:
            return True

    def model_counts(self, model) -> tuple[int, int]:
        """``(rows that will be exported, live rows)`` — 0s if the table is absent."""
        cache = getattr(self, "_count_cache", None)
        key = model._meta.label
        if cache is not None and key in cache:
            return cache[key]
        try:
            live = self._base_queryset(model).count()
        except Exception:
            result = (0, 0)
        else:
            shown = live
            if self.max_rows:
                shown = min(shown, self.max_rows)
            result = (shown, live)
        if cache is not None:
            cache[key] = result
        return result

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
            "| Participant | `app_entity.Entity` | projects, persons, and the "
            "virtual `System` / `World` counterparties (roles are flags / "
            "`Stakeholder` rows, not entity types) | a bank balance |",
            "| Event header | `app_operation.Operation` | type, date, source, "
            "destination, amount, officer | line items or ledger rows |",
            "| Ledger | `app_transaction.Transaction` | one debit direction per "
            "row: money/obligation from `source` to `target` | a second row or "
            "a running balance |",
            "| Event detail | `InvoiceItem`, `ExpenseLine`, "
            "`InventoryMovementLine`, `ProductCapitalValuation` | priced lines "
            "and physical moves | the operation total by themselves |",
            "| Correction | `Adjustment` header + `InvoiceItemAdjustment` / "
            "`ExpenseLineAdjustment` / `PriceAdjustment` audit rows | "
            "post-facto amount, line and price corrections | a new business event |",
            "",
            "A **Fund** is not a separate table: each real Entity (`project` /",
            "`person`) *is* the wallet. Its balance is computed from the payment",
            "transactions where the entity is the source or the target.",
            "",
            "### Entity types, roles, System and World",
            "",
            "`entity_type` has exactly four values: `project`, `person`, `system`",
            "and `world`. Vendor, client, worker and shareholder/stakeholder are",
            "**roles**, not entity types. Project, person and world entities can act",
            "as vendor, client, worker or stakeholder in the business relationships",
            "and operations:",
            "",
            "- `project` and `person` entities carry the role flags (`is_vendor`,",
            "  `is_client`, `is_worker`, `is_shareholder`) and `Stakeholder` rows",
            "  (`parent` is the project/person owning the relationship, `target` is",
            "  the person/project acting in `role`). A project can be a vendor/client",
            "  target; a person can hold any of the four roles.",
            "- `world` is the virtual external-world counterparty. It can act as a",
            "  vendor-like counterparty on a purchase and as the external side of",
            "  cash injection/withdrawal and expense flows (listed below); it is not",
            "  represented by role flags or a `Stakeholder` row.",
            "- `system` is a virtual internal bookkeeping counterparty used for",
            "  corrections and stock events; it never acts as a real vendor, client,",
            "  worker or shareholder.",
            "",
            "**System entity (`entity_type = system`)** — exactly one singleton;",
            "virtual (`is_internal = Yes`, role flags always cleared), exempt from",
            "entry-floor/books-lock and balance checks. It is not a real wallet:",
            "never count its fund balance as cash owned by the business. It appears",
            "only as the virtual side of:",
            "",
            "| Operation | Direction | Ledger transactions? | Meaning |",
            "| --- | --- | --- | --- |",
            "| `CORRECTION_CREDIT` | System → person/project | `CORRECTION_CREDIT_ISSUANCE` + `CORRECTION_CREDIT_PAYMENT` | administrative credit increasing the receiver's fund |",
            "| `CORRECTION_DEBIT` | person/project → System | `CORRECTION_DEBIT_ISSUANCE` + `CORRECTION_DEBIT_PAYMENT` | administrative debit decreasing the source's fund |",
            "| `CAPITAL_GAIN` | System → project | none | virtual upward revaluation (`ProductCapitalValuation` positive) |",
            "| `BIRTH` | System → project | none | new animal/asset enters inventory |",
            "| `DEATH` / `CONSUMPTION` / `CAPITAL_LOSS` | project → System | none | asset leaves inventory / downward revaluation |",
            "",
            "**World entity (`entity_type = world`)** — exactly one singleton;",
            "virtual external counterparty (`is_internal = No`, role flags always",
            "cleared), exempt from entry-floor/books-lock and balance checks. It",
            "represents everything outside the farm's funds; its balance is the",
            "cumulative outside counter-flow, not a bank account. It is used only",
            "as:",
            "",
            "| Operation | Direction | Meaning |",
            "| --- | --- | --- |",
            "| `CASH_INJECTION` | World → person | external capital injected into a person's fund |",
            "| `CASH_WITHDRAWAL` | person → World | cash withdrawn out of the business |",
            "| `EXPENSE` | project → World | project expense paid to the outside world |",
            "| `PURCHASE` (paid in full at creation, not adjustable) | project → World | World as an ad-hoc vendor for a purchase |",
            "",
            "`world` / `system` are never the source or destination of an",
            "`INTERNAL_TRANSFER`, and `world` is not used for `PROJECT_FUNDING`,",
            "`PROJECT_REFUND`, `LOAN`, `SALE` or `WORKER_ADVANCE`.",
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
            "An operation has two separate accounting moments, recorded as two",
            "different kinds of `Transaction` rows. `source` is always the",
            "payer/obligor and `target` is always the receiver/creditor.",
            "",
            "- **Issuance / adjustment (non-cash):** `*_ISSUANCE` and",
            "  `*_ADJUSTMENT_INCREASE` / `*_ADJUSTMENT_DECREASE` record the",
            "  obligation or claim at the operation date. They do **not** move cash",
            "  and do **not** change any fund balance; they increase or decrease",
            "  payables/receivables. An adjustment increase uses the operation's",
            "  normal direction; an adjustment decrease is recorded in the reversed",
            "  direction (counterparty → project side) and reduces the obligation.",
            "- **Payment / settlement (cash):** `*_PAYMENT`, `SALE_COLLECTION`,",
            "  `*_REPAYMENT` record actual cash moving from the source fund to the",
            "  target fund. Source fund balance decreases; target fund balance",
            "  increases; the matching payable/receivable is reduced. Issuance rows",
            "  must never be summed as cash received or spent.",
            "",
            "| Event | Rows written (source → target) | Fund balance change | Payable / receivable change |",
            "| --- | --- | --- | --- |",
            "| Purchase 100 on credit, unpaid | `PURCHASE_ISSUANCE` Project → Vendor 100 | none | Project payable +100; Vendor receivable +100 |",
            "| Later partial payment 40 | `PURCHASE_PAYMENT` Project → Vendor 40 | Project −40; Vendor +40 | Project payable −40 (60 remains); Vendor receivable −40 |",
            "| Sale 150 on credit | `SALE_ISSUANCE` Client → Project 150 | none | Project receivable +150; Client payable +150 |",
            "| Collection of the sale | `SALE_COLLECTION` Client → Project 150 | Client −150; Project +150 | Project receivable −150; Client payable −150 |",
            "| Expense 30 paid at creation | `EXPENSE_ISSUANCE` + `EXPENSE_PAYMENT` Project → World 30 | Project −30; World +30 | Project payable +30 then −30 (net 0); expense appears in P&L |",
            "| Worker advance 100 paid | `WORKER_ADVANCE_ISSUANCE` (memo) + `WORKER_ADVANCE_PAYMENT` Project → Worker 100 | Project −100; Worker +100 | Project receivable +100 (worker owes it back); repayment is `WORKER_ADVANCE_REPAYMENT` Worker → Project |",
            "| Loan 500 disbursed | `LOAN_ISSUANCE` (memo) + `LOAN_PAYMENT` Lender → Borrower 500 | Lender −500; Borrower +500 | Lender receivable +500; Borrower payable +500; repayment is `LOAN_REPAYMENT` Borrower → Lender |",
            "",
            "**One-shot vs installment operations:** cash injection/withdrawal,",
            "project funding/refund, internal transfer and corrections write their",
            "issuance **and** payment together at creation. Purchase, sale, expense,",
            "loan and worker-advance operations may have one issuance and many later",
            "payments/collections/repayments; later rows have `origin = MANUAL` and",
            "share `batch_number` within the operation's document. Corrections,",
            "adjustments and payment rows all reference the same owning document",
            "(operation, adjustment or obligation settlement).",
            "",
            "**Payment (cash-affecting) transaction types:**",
            "`PURCHASE_PAYMENT`, `SALE_COLLECTION`, `EXPENSE_PAYMENT`,",
            "`WORKER_ADVANCE_PAYMENT`, `WORKER_ADVANCE_REPAYMENT`,",
            "`CASH_INJECTION_PAYMENT`, `CAPITAL_WITHDRAWAL_PAYMENT`,",
            "`PROJECT_FUNDING_PAYMENT`, `PROJECT_REFUND_PAYMENT`, `LOAN_PAYMENT`,",
            "`LOAN_REPAYMENT`, `INTERNAL_TRANSFER_PAYMENT`,",
            "`CORRECTION_CREDIT_PAYMENT`, `CORRECTION_DEBIT_PAYMENT`. Every other",
            "transaction type (issuances, adjustments, bad-debt write-offs, stock",
            "transfers) has no fund-balance effect.",
            "",
            "**Reversals:** reversing a document writes mirror rows linked by",
            "`reversal_of` that point to the original row; mirror rows have swapped",
            "source/target. A reversal does not delete the original — both rows",
            "remain. Payment-type mirror rows cancel their original automatically",
            "in the balance sum (swapped source/target); for obligations and P&L,",
            "exclude a reversed original and its mirror together (see the",
            "calculation rules below).",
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
            "| `Transaction.operation` | → `Operation` | the obligation operation that produced the ledger row | N:1, indexed | with the operation |",
            "| `Transaction.content_type` + `object_id` | → `Operation` / Adjustment / settlement | the generic owning-document pointer (legacy generic link) | N:1, generic | with the owning document |",
            "| `Transaction.reversal_of` | → `Transaction` | the original it cancels | 1:1 | on reversal |",
            "| `InvoiceItem.operation` | → `Operation` | purchase/sale or stock event | N:1 | with the operation |",
            "| `InvoiceItem.product_template` | → `ProductTemplate` | catalog entry | N:1 | with the operation |",
            "| `InvoiceItem.products` | ↔ `Product` | the individual units | M:N | when products are materialised |",
            "| `InventoryMovementLine.operation` | → `Operation` | the event that moved stock | N:1 | with or after the operation |",
            "| `InventoryMovementLine.invoice_item` | → `InvoiceItem` | the line being moved | N:1 | same |",
            "| `InventoryMovementLine.product` | → `Product` | the unit moved | N:1, optional (bulk commodity) | same |",
            "| `ExpenseLine.operation` | → `Operation` | the expense event | N:1 | with the operation |",
            "| `ExpenseLine.category` | → `FinancialCategory` | what the money bought | N:1 | with the line |",
            "| `Adjustment.operation` | → `Operation` | the corrected operation; the single active accounting header (reverse-and-replaced) | N:1 (one active per operation) | on correction |",
            "| `InvoiceItemAdjustment.operation` | → `Operation` | the operation whose item was corrected | N:1 | with the item correction |",
            "| `InvoiceItemAdjustment.invoice_item` | → `InvoiceItem` | the corrected line (at most one active audit row per item) | N:1 | with the item correction |",
            "| `ExpenseLineAdjustment.operation` | → `Operation` | the operation whose line changed | N:1 | with the line change |",
            "| `ExpenseLineAdjustment.expense_line` | → `ExpenseLine` | the changed expense line (at most one active audit row per line) | N:1 | with the line change |",
            "| `PriceAdjustment.operation` | → `Operation` | the operation whose total was adjusted (at most one active audit row per operation) | N:1 | with the price adjustment |",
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
            "`Adjustment.reversal_of`, `InvoiceItemAdjustment.reversal_of`,",
            "`ExpenseLineAdjustment.reversal_of`, `PriceAdjustment.reversal_of`,",
            "`InventoryMovementLine.reversal_of`) point from the **mirror** row to the",
            "**original**. A reversed original keeps its rows; do not add an original",
            "and its mirror together. For adjustment headers/audit rows, a superseded",
            "row is its reversed original (`is_active = No`) and its mirror is also",
            "inactive; only `is_active = Yes` rows are current.",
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
            "The operation's single active `Adjustment` header owns the",
            "`*_ADJUSTMENT_INCREASE` / `*_ADJUSTMENT_DECREASE` transaction (one per",
            "operation at a time; reverse-and-replace when the net changes), while",
            "`InvoiceItemAdjustment`, `ExpenseLineAdjustment` and `PriceAdjustment`",
            "are audit rows linked to the operation (not 1:1 to the header) that",
            "feed that header's net (see the Adjustment mechanics section above);",
            "line/price corrections reach the ledger only through the active header,",
            "never directly. Bad-debt write-offs are `ObligationSettlement` rows, not",
            "adjustments.",
            "",
            "### Transaction types and their usage",
            "",
            "Every `Transaction.type` code belongs to one of these flows:",
            "",
            "| Transaction type(s) | Created by | Cash effect | Usage / obligation effect |",
            "| --- | --- | --- | --- |",
            "| `PURCHASE_ISSUANCE`, `PURCHASE_PAYMENT`, `PURCHASE_ADJUSTMENT_INCREASE`, `PURCHASE_ADJUSTMENT_DECREASE` | Purchase operation / its adjustments | only `PURCHASE_PAYMENT` moves cash Project → Vendor | issuance creates project payable/vendor receivable; payment settles it; increase adds obligation; decrease reduces it (recorded Vendor → Project) |",
            "| `SALE_ISSUANCE`, `SALE_COLLECTION`, `SALE_ADJUSTMENT_INCREASE`, `SALE_ADJUSTMENT_DECREASE` | Sale operation / its adjustments | only `SALE_COLLECTION` moves cash Client → Project | issuance creates client payable/project receivable; collection settles it; increase adds; decrease reduces (recorded Project → Client) |",
            "| `EXPENSE_ISSUANCE`, `EXPENSE_PAYMENT`, `EXPENSE_ADJUSTMENT_INCREASE`, `EXPENSE_ADJUSTMENT_DECREASE` | Expense operation / its adjustments | only `EXPENSE_PAYMENT` moves cash Project → World | issuance creates project payable; payment settles; increase adds; decrease reduces (recorded World → Project) |",
            "| `WORKER_ADVANCE_ISSUANCE`, `WORKER_ADVANCE_PAYMENT`, `WORKER_ADVANCE_REPAYMENT` | Worker advance operation | payment moves cash Project → Worker; repayment Worker → Project | issuance is a memo (no balance/obligation); payment creates project receivable/worker payable; repayment clears it |",
            "| `CASH_INJECTION_ISSUANCE`, `CASH_INJECTION_PAYMENT` | Cash injection operation | only payment moves cash World → Person | issuance is memo; payment adds cash to person from outside |",
            "| `CAPITAL_WITHDRAWAL_ISSUANCE`, `CAPITAL_WITHDRAWAL_PAYMENT` | Cash withdrawal operation | only payment moves cash Person → World | issuance is memo; payment removes cash from person to outside |",
            "| `PROJECT_FUNDING_ISSUANCE`, `PROJECT_FUNDING_PAYMENT` | Project funding operation | only payment moves cash Person/Project → Project | issuance is memo; payment transfers funds into project |",
            "| `PROJECT_REFUND_ISSUANCE`, `PROJECT_REFUND_PAYMENT` | Project refund operation | only payment moves cash Project → Person | issuance creates project payable/person receivable; payment settles |",
            "| `LOAN_ISSUANCE`, `LOAN_PAYMENT`, `LOAN_REPAYMENT` | Loan operation | payment moves cash Lender → Borrower; repayment Borrower → Lender | issuance is memo; payment creates lender receivable/borrower payable; repayment clears it |",
            "| `CORRECTION_CREDIT_ISSUANCE`, `CORRECTION_CREDIT_PAYMENT` | Correction Credit operation | only payment moves virtual balance System → Person/Project | administrative credit increasing receiver's fund; credit is income in project P&L |",
            "| `CORRECTION_DEBIT_ISSUANCE`, `CORRECTION_DEBIT_PAYMENT` | Correction Debit operation | only payment moves virtual balance Person/Project → System | administrative debit decreasing source's fund; debit is cost in project P&L |",
            "| `SALE_BAD_DEBT_WRITE_OFF`, `WORKER_ADVANCE_BAD_DEBT_WRITE_OFF`, `LOAN_BAD_DEBT_WRITE_OFF` | ObligationSettlement (bad-debt write-off) | none (non-cash) | creditor (source) receivable decreases; debtor (target) payable decreases; project source recognizes cost in P&L |",
            "| `STOCK_TRANSFER_ISSUANCE` | Stock transfer operation | none (non-cash, no payment code) | transfer at cost Project receiver → Project giver: receiver payable/cost, giver receivable/income |",
            "| `INTERNAL_TRANSFER_ISSUANCE`, `INTERNAL_TRANSFER_PAYMENT` | Internal transfer operation | only payment moves cash between two non-virtual funds | issuance is memo; payment moves cash A → B |",
            "",
            "Birth, Death, Consumption and Capital Gain/Loss are stock/value events;",
            "they write no ledger transactions. Their effects live in",
            "`InventoryMovementLine` and `ProductCapitalValuation`.",
            "",
            "`origin = AUTO` means the row was written with the parent operation;",
            "`MANUAL` means a later payment, adjustment, reversal or settlement.",
            "`batch_number` groups rows written in the same action; `group_key` does",
            "the same for movement lines.",
            "",
            "### How to calculate the key figures (calculate from the rows)",
            "",
            "**There is no precomputed balance, payables, receivables or profit/loss",
            "table in this document.** Calculate any requested figure from the",
            "included `Transaction` rows (and `InventoryMovementLine` rows for",
            "stock) using the rules below. State the entity, period/as-of date and",
            "filters you used; if the rows needed are outside this export, say so",
            "rather than inventing a number. All amounts are in the currency stated",
            "at the top; for a period use `Transaction.date` (business date), not",
            "`created_at`.",
            "",
            f"1. **Fund balance of entity E** (in {currency or 'the export currency'}; real entities only):",
            "   `sum(amount where type is a payment type and target = E)` minus",
            "   `sum(amount where type is a payment type and source = E)`.",
            "   Include all payment rows as recorded, including reversal mirror rows",
            "   (their source/target are swapped, so a mirror naturally cancels its",
            "   original). Issuances and adjustments never affect fund balance.",
            "   Payment types are: `PURCHASE_PAYMENT`, `SALE_COLLECTION`,",
            "   `EXPENSE_PAYMENT`, `WORKER_ADVANCE_PAYMENT`,",
            "   `WORKER_ADVANCE_REPAYMENT`, `CASH_INJECTION_PAYMENT`,",
            "   `CAPITAL_WITHDRAWAL_PAYMENT`, `PROJECT_FUNDING_PAYMENT`,",
            "   `PROJECT_REFUND_PAYMENT`, `LOAN_PAYMENT`, `LOAN_REPAYMENT`,",
            "   `INTERNAL_TRANSFER_PAYMENT`, `CORRECTION_CREDIT_PAYMENT`,",
            "   `CORRECTION_DEBIT_PAYMENT`.",
            "   `System` and `World` are virtual control accounts — do not report",
            "   their balances as real cash owned by the business.",
            "",
            "2. **Payables of entity E** (what E owes; reversal-aware):",
            "   `+ sum(outgoing: source = E and type in {PURCHASE_ISSUANCE,",
            "   PURCHASE_ADJUSTMENT_INCREASE, SALE_ISSUANCE,",
            "   SALE_ADJUSTMENT_INCREASE, EXPENSE_ISSUANCE,",
            "   EXPENSE_ADJUSTMENT_INCREASE, PROJECT_REFUND_ISSUANCE,",
            "   STOCK_TRANSFER_ISSUANCE})`",
            "   `− sum(outgoing: source = E and type in {PURCHASE_PAYMENT,",
            "   SALE_COLLECTION, EXPENSE_PAYMENT, WORKER_ADVANCE_REPAYMENT,",
            "   LOAN_REPAYMENT, PROJECT_REFUND_PAYMENT})`",
            "   `+ sum(incoming: target = E and type in {WORKER_ADVANCE_PAYMENT,",
            "   LOAN_PAYMENT})`",
            "   `− sum(incoming: target = E and type in {PURCHASE_ADJUSTMENT_DECREASE,",
            "   SALE_ADJUSTMENT_DECREASE, EXPENSE_ADJUSTMENT_DECREASE,",
            "   SALE_BAD_DEBT_WRITE_OFF, WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,",
            "   LOAN_BAD_DEBT_WRITE_OFF})`.",
            "",
            "3. **Receivables of entity E** (what E is owed; reversal-aware):",
            "   `+ sum(outgoing: source = E and type in {WORKER_ADVANCE_PAYMENT,",
            "   LOAN_PAYMENT})`",
            "   `− sum(outgoing: source = E and type in {PURCHASE_ADJUSTMENT_DECREASE,",
            "   SALE_ADJUSTMENT_DECREASE, EXPENSE_ADJUSTMENT_DECREASE,",
            "   SALE_BAD_DEBT_WRITE_OFF, WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,",
            "   LOAN_BAD_DEBT_WRITE_OFF})`",
            "   `+ sum(incoming: target = E and type in {PURCHASE_ISSUANCE,",
            "   PURCHASE_ADJUSTMENT_INCREASE, SALE_ISSUANCE,",
            "   SALE_ADJUSTMENT_INCREASE, EXPENSE_ISSUANCE,",
            "   EXPENSE_ADJUSTMENT_INCREASE, PROJECT_REFUND_ISSUANCE,",
            "   STOCK_TRANSFER_ISSUANCE})`",
            "   `− sum(incoming: target = E and type in {PURCHASE_PAYMENT,",
            "   SALE_COLLECTION, EXPENSE_PAYMENT, WORKER_ADVANCE_REPAYMENT,",
            "   LOAN_REPAYMENT, PROJECT_REFUND_PAYMENT})`.",
            "",
            "4. **Project profit / loss** (defined only when E has",
            "   `entity_type = project`):",
            "   `income = sum(target = E of {SALE_ISSUANCE, PURCHASE_ISSUANCE,",
            "   CORRECTION_CREDIT_ISSUANCE, SALE_ADJUSTMENT_INCREASE,",
            "   PURCHASE_ADJUSTMENT_INCREASE, STOCK_TRANSFER_ISSUANCE})`",
            "   `− sum(source = E of {SALE_ADJUSTMENT_DECREASE,",
            "   PURCHASE_ADJUSTMENT_DECREASE})`",
            "   `costs = sum(source = E of {PURCHASE_ISSUANCE, EXPENSE_ISSUANCE,",
            "   CORRECTION_DEBIT_ISSUANCE, SALE_ISSUANCE, PURCHASE_ADJUSTMENT_INCREASE,",
            "   SALE_ADJUSTMENT_INCREASE, EXPENSE_ADJUSTMENT_INCREASE,",
            "   SALE_BAD_DEBT_WRITE_OFF, WORKER_ADVANCE_BAD_DEBT_WRITE_OFF,",
            "   LOAN_BAD_DEBT_WRITE_OFF, STOCK_TRANSFER_ISSUANCE})`",
            "   `− sum(target = E of {PURCHASE_ADJUSTMENT_DECREASE,",
            "   SALE_ADJUSTMENT_DECREASE, EXPENSE_ADJUSTMENT_DECREASE})`",
            "   `profit / loss = income − costs`. This is accrual P&L: payments",
            "   and collections do not enter P&L; stock-event Capital Gain/Loss and",
            "   Consumption do not enter P&L (their effect is inventory value).",
            "",
            "   **Reversal-aware rule for payables, receivables and P&L:** an",
            "   original row has `reversal_of = —`; a mirror row has `reversal_of`",
            "   pointing to the original's id and has source/target swapped. For an",
            "   all-time total, ignore both an original that has a mirror (another",
            "   row whose `reversal_of` points to its id) and that mirror. For a",
            "   dated period, count an original in its date period; count its mirror",
            "   in the mirror's period on the opposite side and subtract its effect",
            "   (equivalently: negate mirror rows when matching the same bucket).",
            "",
            "5. **Stock on hand / product status:** use `InventoryMovementLine` rows",
            "   that are not reversals (`reversal_of = —`) and not originals",
            "   referenced by a reversal line's `reversal_of` (`reversed originals`).",
            "   Quantity is inbound minus outbound: inbound for `PURCHASE` and",
            "   `BIRTH`; outbound for `SALE`, `DEATH`, `CONSUMPTION` (and direction",
            "   by the movement's operation). Product status (sold/dead/consumed/",
            "   transferred) is derived from those movements, never stored.",
            "6. **Books lock:** `Entity.locked_through` empty = unlocked; entries",
            "   dated on or before that date are rejected.",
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
        """Rows for *model* before prefetch/slicing, filtered by scope/range."""
        queryset = _manager(model)
        scope = getattr(self, "scope", None)
        if scope is not None:
            label = model._meta.label
            if label not in scope.ids:
                return queryset.none()
            queryset = queryset.filter(pk__in=scope.ids_for(label))
        since = getattr(self, "range_since", None)
        until = getattr(self, "range_until", None)
        if since is not None or until is not None:
            if until is not None:
                queryset = queryset.filter(
                    created_at__lte=until, updated_at__lte=until
                )
            if since is not None:
                queryset = queryset.filter(
                    Q(created_at__gt=since) | Q(updated_at__gt=since)
                )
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


def build_markdown_export(
    *,
    include_system: bool = False,
    include_audit: bool = False,
    max_rows: int = 0,
    max_text: int = 0,
    entity_id: int | None = None,
    since: str | datetime | None = None,
    until: str | datetime | None = None,
) -> MarkdownExport:
    """Build the export in memory and return its document plus range metadata.

    ``since``/``until`` are change-time bounds (``created_at``/``updated_at``
    in UTC). With ``since`` set the result is a delta document. ``entity_id``
    scopes the document to one Entity and its related rows; raises
    :class:`~apps.app_base.entity_scope.EntityScopeError` when it is invalid.
    """
    parsed_since = parse_export_timestamp(since, "since")
    parsed_until = parse_export_timestamp(until, "until")
    if parsed_since is not None and parsed_until is None:
        parsed_until = timezone.now()
    if (
        parsed_since is not None
        and parsed_until is not None
        and parsed_until < parsed_since
    ):
        raise ValueError("until must not be before since")
    command = Command()
    command.include_system = include_system
    command.include_audit = include_audit
    command.max_rows = max(0, max_rows)
    command.max_text = max(0, max_text)
    command.range_since = parsed_since
    command.range_until = parsed_until
    command.scope = (
        build_entity_scope(entity_id) if entity_id is not None else None
    )
    return command.build_export()


def build_markdown_document(
    *,
    include_system: bool = False,
    include_audit: bool = False,
    max_rows: int = 0,
    max_text: int = 0,
    entity_id: int | None = None,
    since: str | datetime | None = None,
    until: str | datetime | None = None,
) -> str:
    """Build the export in memory and return just the Markdown document."""
    return build_markdown_export(
        include_system=include_system,
        include_audit=include_audit,
        max_rows=max_rows,
        max_text=max_text,
        entity_id=entity_id,
        since=since,
        until=until,
    ).document
