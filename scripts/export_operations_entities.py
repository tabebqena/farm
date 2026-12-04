#!/usr/bin/env python3
"""Export all Entities and Operations from the farm SQLite database to HTML.

Standalone: reads the database with the standard library only, so it works even
when the database predates the current custom user model (the live db.sqlite3 is
a pre-user-migration snapshot whose officer FK points at ``auth_user``).

Usage:
    python scripts/export_operations_entities.py [db.sqlite3] [out.html]

Defaults: ``db.sqlite3`` -> ``operations_entities.html`` in the repo root.
"""

import html
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[1] / "db.sqlite3"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "operations_entities.html"

TYPE_LABELS = {
    "CASH_INJECTION": "Cash Injection",
    "CASH_WITHDRAWAL": "Cash Withdrawal",
    "PROJECT_FUNDING": "Project Funding",
    "PROJECT_REFUND": "Project Refund",
    "INTERNAL_TRANSFER": "Internal Transfer",
    "LOAN": "Loan",
    "PURCHASE": "Purchase",
    "SALE": "Sale",
    "EXPENSE": "Expense",
    "CAPITAL_GAIN": "Capital Gain",
    "CAPITAL_LOSS": "Capital Loss",
    "WORKER_ADVANCE": "Worker Advance",
    "CORRECTION_CREDIT": "Correction Credit",
    "CORRECTION_DEBIT": "Correction Debit",
    "BIRTH": "Birth",
    "DEATH": "Death",
    "CONSUMPTION": "Consumption",
}

ENTITY_ICONS = {
    "world": "🌍",
    "system": "⚙️",
    "person": "👤",
    "project": "📁",
}


def table_columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def fetch_dicts(conn, sql, params=()):
    conn.row_factory = sqlite3.Row
    return [dict(row) for row in conn.execute(sql, params)]


def money(value):
    if value is None:
        return "—"
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return html.escape(str(value))


def text(value):
    if value is None or value == "":
        return "—"
    return html.escape(str(value))


def dash(value):
    return "—" if value is None else html.escape(str(value))


def bool_badge(value):
    return (
        '<span class="pill yes">yes</span>'
        if value
        else '<span class="pill no">no</span>'
    )


def load(conn):
    entity_cols = table_columns(conn, "app_entity_entity")
    op_cols = table_columns(conn, "app_operation_operation")

    entities = fetch_dicts(conn, "SELECT * FROM app_entity_entity ORDER BY id")
    operations = fetch_dicts(conn, "SELECT * FROM app_operation_operation ORDER BY date, id")

    officers = {
        row["id"]: row["username"]
        for row in fetch_dicts(conn, "SELECT id, username FROM auth_user")
    }
    try:
        periods = {
            row["id"]: row
            for row in fetch_dicts(
                conn,
                "SELECT id, start_date, end_date FROM app_operation_financialperiod",
            )
        }
    except sqlite3.OperationalError:
        periods = {}
    try:
        categories = {
            row["id"]: row["name"]
            for row in fetch_dicts(
                conn, "SELECT id, name FROM app_entity_financialcategory"
            )
        }
    except sqlite3.OperationalError:
        categories = {}

    return entities, operations, officers, periods, categories, entity_cols, op_cols


def entity_rows(entities, operations, entity_cols):
    names = {e["id"]: e.get("name") or f"Entity #{e['id']}" for e in entities}
    out_count = {}
    in_count = {}
    out_sum = {}
    in_sum = {}
    for op in operations:
        sid, did = op.get("source_id"), op.get("destination_id")
        amt = float(op.get("amount") or 0)
        if sid in names:
            out_count[sid] = out_count.get(sid, 0) + 1
            out_sum[sid] = out_sum.get(sid, 0.0) + amt
        if did in names:
            in_count[did] = in_count.get(did, 0) + 1
            in_sum[did] = in_sum.get(did, 0.0) + amt

    rows = []
    for e in entities:
        eid = e["id"]
        deleted = e.get("deleted_at") if "deleted_at" in entity_cols else None
        rows.append(
            {
                "id": eid,
                "name": e.get("name") or f"Entity #{eid}",
                "type": e.get("entity_type") or "",
                "active": e.get("active"),
                "flags": [
                    ("internal", e.get("is_internal")),
                    ("vendor", e.get("is_vendor")),
                    ("client", e.get("is_client")),
                    ("worker", e.get("is_worker")),
                    ("shareholder", e.get("is_shareholder")),
                ],
                "description": e.get("description") or "",
                "start_date": e.get("start_date"),
                "end_date": e.get("end_date"),
                "created_at": e.get("created_at"),
                "deleted_at": deleted,
                "ops_out": out_count.get(eid, 0),
                "ops_in": in_count.get(eid, 0),
                "sum_out": out_sum.get(eid, 0.0),
                "sum_in": in_sum.get(eid, 0.0),
                "is_referenced": eid in out_count or eid in in_count,
            }
        )
    return rows


def build_html(db_path, entities, operations, officers, periods, categories):
    names = {e["id"]: (e.get("name") or f"Entity #{e['id']}") for e in entities}
    etypes = {e["id"]: e.get("entity_type") or "" for e in entities}

    ent_rows = entity_rows(entities, operations, set())

    total_amount = sum(float(o.get("amount") or 0) for o in operations)

    by_type = {}
    for op in operations:
        t = op.get("operation_type") or "UNKNOWN"
        agg = by_type.setdefault(t, {"count": 0, "amount": 0.0})
        agg["count"] += 1
        agg["amount"] += float(op.get("amount") or 0)

    type_options = "".join(
        f'<option value="{html.escape(t)}">{html.escape(TYPE_LABELS.get(t, t))} '
        f"({by_type[t]['count']})</option>"
        for t in sorted(by_type)
    )
    entity_options = "".join(
        f'<option value="{e["id"]}">{html.escape(e["name"] or f"Entity #{e['id']}")}</option>'
        for e in entities
    )

    summary_cards = f"""
      <div class="card"><div class="num">{len(entities)}</div><div class="lbl">Entities</div></div>
      <div class="card"><div class="num">{len(operations)}</div><div class="lbl">Operations</div></div>
      <div class="card"><div class="num">{money(total_amount)}</div><div class="lbl">Total operation amount</div></div>
      <div class="card"><div class="num">{len(by_type)}</div><div class="lbl">Operation types in use</div></div>
    """

    entity_type_pills = "".join(
        f'<span class="pill type-{html.escape(t)}">{ENTITY_ICONS.get(t, "")} '
        f"{html.escape(t)}: {sum(1 for e in entities if e.get('entity_type') == t)}</span>"
        for t in sorted({e.get("entity_type") or "" for e in entities})
    )

    entity_table_rows = []
    for e in ent_rows:
        flags = " ".join(
            f'<span class="pill flag">{html.escape(label)}</span>'
            for label, on in e["flags"]
            if on
        ) or '<span class="muted">none</span>'
        deleted = (
            f'<span class="pill deleted">soft-deleted</span>'
            if e["deleted_at"]
            else ""
        )
        entity_table_rows.append(
            f"""<tr data-search="{html.escape((e['name'] + ' ' + e['description'] + ' ' + e['type']).lower())}" data-type="{html.escape(e['type'])}">
              <td class="num-cell">{e['id']}</td>
              <td class="name" dir="auto"><span class="etype">{ENTITY_ICONS.get(e['type'], '')}</span> {html.escape(e['name'])} {deleted}</td>
              <td><span class="pill type-{html.escape(e['type'])}">{html.escape(e['type'] or '—')}</span></td>
              <td>{bool_badge(e['active'])}</td>
              <td class="flags">{flags}</td>
              <td class="num-cell">{e['ops_out']}</td>
              <td class="num-cell">{money(e['sum_out'])}</td>
              <td class="num-cell">{e['ops_in']}</td>
              <td class="num-cell">{money(e['sum_in'])}</td>
              <td class="date">{dash(e['created_at'][:19] if e['created_at'] else None)}</td>
              <td class="desc" dir="auto">{text(e['description'])}</td>
            </tr>"""
        )

    op_table_rows = []
    for op in operations:
        oid = op["id"]
        otype = op.get("operation_type") or "UNKNOWN"
        sid, did = op.get("source_id"), op.get("destination_id")
        source = names.get(sid, f"#{sid}" if sid else "—")
        destination = names.get(did, f"#{did}" if did else "—")
        period = periods.get(op.get("period_id"))
        if period:
            p_label = dash(period.get("start_date"))
            if period.get("end_date"):
                p_label += " → " + dash(period.get("end_date"))
            else:
                p_label += " → open"
        else:
            p_label = "—"
        officer = officers.get(op.get("officer_id"), f"#{op.get('officer_id')}")
        category = categories.get(op.get("category_id"), "—")
        desc = op.get("description") or ""
        search_blob = " ".join(
            [
                str(oid),
                otype,
                TYPE_LABELS.get(otype, otype),
                source,
                destination,
                desc,
                str(officer),
                category or "",
            ]
        ).lower()
        reversed_badge = (
            f'<span class="pill rev">reversal of #{op["reversal_of_id"]}</span>'
            if op.get("reversal_of_id")
            else ""
        )
        deleted = (
            f'<span class="pill deleted">soft-deleted</span>'
            if op.get("deleted_at")
            else ""
        )
        op_table_rows.append(
            f"""<tr data-search="{html.escape(search_blob)}" data-type="{html.escape(otype)}"
                data-source="{sid or ''}" data-destination="{did or ''}">
              <td class="num-cell">{oid}</td>
              <td><span class="pill op type-{html.escape(otype)}">{html.escape(TYPE_LABELS.get(otype, otype))}</span> {reversed_badge}{deleted}</td>
              <td class="date">{dash(op.get('date'))}</td>
              <td class="name" dir="auto">{text(source)}</td>
              <td class="name" dir="auto">{text(destination)}</td>
              <td class="num-cell amount">{money(op.get('amount'))}</td>
              <td class="desc" dir="auto" title="{html.escape(desc)}">{text(desc)}</td>
              <td>{text(officer)}</td>
              <td>{html.escape(p_label)}</td>
              <td>{text(category)}</td>
              <td class="date">{dash(op.get('created_at', '')[:19] if op.get('created_at') else None)}</td>
            </tr>"""
        )

    type_summary_rows = "".join(
        f"""<tr>
          <td><span class="pill op type-{html.escape(t)}">{html.escape(TYPE_LABELS.get(t, t))}</span></td>
          <td class="num-cell">{by_type[t]['count']}</td>
          <td class="num-cell amount">{money(by_type[t]['amount'])}</td>
        </tr>"""
        for t in sorted(by_type, key=lambda k: (-by_type[k]["amount"], k))
    )

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    db_name = html.escape(str(db_path))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Farm DB Export — Entities &amp; Operations</title>
<style>
  :root {{
    --bg: #0f1419; --panel: #161c24; --panel2: #1c242e; --border: #2a3542;
    --text: #e6edf3; --muted: #8b98a5; --accent: #4c9aff; --green: #3fb950;
    --red: #f85149; --amber: #d29922; --purple: #bc8cff;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: var(--bg); color: var(--text);
    font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans Arabic", sans-serif; }}
  header {{ padding: 28px 32px 12px; border-bottom: 1px solid var(--border);
    background: linear-gradient(180deg, #131a22, var(--bg)); }}
  h1 {{ margin: 0 0 4px; font-size: 24px; letter-spacing: -.3px; }}
  .meta {{ color: var(--muted); font-size: 12.5px; }}
  .meta code {{ background: var(--panel2); padding: 1px 6px; border-radius: 4px; }}
  main {{ padding: 24px 32px 60px; }}
  h2 {{ font-size: 16px; margin: 34px 0 12px; display: flex; align-items: baseline; gap: 10px; }}
  h2 .count {{ color: var(--muted); font-size: 12px; font-weight: 400; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
    gap: 12px; margin-top: 18px; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px 16px; }}
  .card .num {{ font-size: 22px; font-weight: 650; font-variant-numeric: tabular-nums; }}
  .card .lbl {{ color: var(--muted); font-size: 12px; margin-top: 2px; }}
  .toolbar {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    margin: 12px 0; }}
  .toolbar input, .toolbar select {{ background: var(--panel); color: var(--text);
    border: 1px solid var(--border); border-radius: 8px; padding: 8px 11px; font-size: 13px; }}
  .toolbar input {{ min-width: 300px; flex: 1; max-width: 520px; }}
  .toolbar .hits {{ color: var(--muted); font-size: 12px; margin-left: auto; }}
  .tablewrap {{ overflow: auto; border: 1px solid var(--border); border-radius: 10px;
    max-height: 72vh; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
  thead th {{ position: sticky; top: 0; z-index: 2; background: var(--panel2);
    text-align: left; padding: 9px 12px; border-bottom: 1px solid var(--border);
    white-space: nowrap; font-weight: 600; color: #c7d1db; }}
  tbody td {{ padding: 8px 12px; border-bottom: 1px solid #212a34; vertical-align: top; }}
  tbody tr:nth-child(even) {{ background: #131a22; }}
  tbody tr:hover {{ background: #1a2430; }}
  tbody tr.hidden {{ display: none; }}
  .num-cell {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .amount {{ font-weight: 600; color: #a5d6ff; }}
  .date {{ white-space: nowrap; color: var(--muted); }}
  .desc {{ max-width: 340px; overflow: hidden; text-overflow: ellipsis;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
    color: #b9c5d0; }}
  .name {{ min-width: 120px; }}
  .etype {{ opacity: .8; }}
  .muted {{ color: var(--muted); }}
  .pill {{ display: inline-block; padding: 1px 7px; border-radius: 999px;
    font-size: 10.5px; line-height: 1.6; white-space: nowrap;
    border: 1px solid transparent; }}
  .pill.yes {{ color: #7ee787; background: #1b2f22; border-color: #2e5a3a; }}
  .pill.no {{ color: #8b98a5; background: #1a2028; border-color: #2a3542; }}
  .pill.flag {{ color: #9fc6ff; background: #16263a; border-color: #294468; margin: 1px; }}
  .pill.deleted {{ color: #ffb4ae; background: #3a1b1b; border-color: #6b2b28; }}
  .pill.rev {{ color: #f2cc60; background: #33290f; border-color: #6b5320; }}
  .pill.type-world {{ color: #8bd5ca; background: #102a28; border-color: #23524d; }}
  .pill.type-system {{ color: #c9b6ff; background: #211b33; border-color: #493a70; }}
  .pill.type-person {{ color: #7ee787; background: #152a1b; border-color: #2d5237; }}
  .pill.type-project {{ color: #9fc6ff; background: #16263a; border-color: #294468; }}
  .pill.op {{ color: #e6edf3; background: #232c37; border-color: #354150; }}
  .empty-note {{ color: var(--muted); font-size: 12px; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }}
  footer {{ color: var(--muted); font-size: 11.5px; margin-top: 40px;
    border-top: 1px solid var(--border); padding-top: 14px; }}
</style>
</head>
<body>
<header>
  <h1>Farm DB Export — Entities &amp; Operations</h1>
  <div class="meta">Generated {generated} from <code>{db_name}</code> ·
    read-only snapshot · amounts in the database's currency units</div>
  <div class="cards">{summary_cards}</div>
  <div class="legend">{entity_type_pills}</div>
</header>
<main>

  <h2>Entities <span class="count">{len(entities)} rows</span></h2>
  <div class="toolbar">
    <input id="entity-search" type="search" placeholder="Search name, type, description…">
    <select id="entity-type">
      <option value="">All entity types</option>
      {''.join(f'<option value="{html.escape(t)}">{html.escape(t)}</option>' for t in sorted({e.get("entity_type") or "" for e in entities}))}
    </select>
    <span class="hits" id="entity-hits"></span>
  </div>
  <div class="tablewrap">
    <table>
      <thead><tr>
        <th>ID</th><th>Name</th><th>Type</th><th>Active</th><th>Role flags</th>
        <th>Ops out</th><th>Amount out</th><th>Ops in</th><th>Amount in</th>
        <th>Created</th><th>Description</th>
      </tr></thead>
      <tbody>
        {''.join(entity_table_rows) if entity_table_rows else '<tr><td colspan="11" class="empty-note">No entities.</td></tr>'}
      </tbody>
    </table>
  </div>

  <h2>Operations <span class="count">{len(operations)} rows · {money(total_amount)} total</span></h2>
  <div class="toolbar">
    <input id="op-search" type="search" placeholder="Search id, type, source, destination, description…">
    <select id="op-type">
      <option value="">All operation types</option>
      {type_options}
    </select>
    <select id="op-entity">
      <option value="">Any entity (source or destination)</option>
      {entity_options}
    </select>
    <span class="hits" id="op-hits"></span>
  </div>
  <div class="tablewrap">
    <table>
      <thead><tr>
        <th>ID</th><th>Type</th><th>Date</th><th>Source</th><th>Destination</th>
        <th>Amount</th><th>Description</th><th>Officer</th><th>Period</th>
        <th>Category</th><th>Created</th>
      </tr></thead>
      <tbody>
        {''.join(op_table_rows) if op_table_rows else '<tr><td colspan="11" class="empty-note">No operations.</td></tr>'}
      </tbody>
    </table>
  </div>

  <h2>Operations by type</h2>
  <div class="tablewrap" style="max-height:none">
    <table>
      <thead><tr><th>Type</th><th>Count</th><th>Total amount</th></tr></thead>
      <tbody>{type_summary_rows or '<tr><td colspan="3" class="empty-note">No operations.</td></tr>'}</tbody>
    </table>
  </div>

  <footer>
    Static export. Source rows are shown as stored, including soft-deleted rows
    (marked) when present. “Amount out” / “Amount in” are the sums of operations
    where the entity is the source / destination.
  </footer>
</main>
<script>
(function () {{
  function apply(table, searchEl, selects) {{
    var q = (searchEl.value || "").toLowerCase().trim();
    var rows = table.tBodies[0].rows, shown = 0;
    for (var i = 0; i < rows.length; i++) {{
      var r = rows[i];
      if (r.cells.length === 1) return; // empty note row
      var ok = !q || (r.dataset.search || "").indexOf(q) !== -1;
      for (var s = 0; s < selects.length; s++) {{
        var sel = selects[s];
        if (sel && sel.value) {{
          var d = r.dataset[sel.dataset.key] || "";
          if (d !== sel.value) ok = false;
        }}
      }}
      r.classList.toggle("hidden", !ok);
      if (ok) shown++;
    }}
    return shown;
  }}
  var et = document.getElementById("entity-search");
  var ett = document.getElementById("entity-type");
  var eh = document.getElementById("entity-hits");
  var entityTable = document.querySelectorAll("table")[0];
  function entityApply() {{
    eh.textContent = apply(entityTable, et, [{{value: ett.value, dataset: {{key: "type"}}}}]) + " shown";
  }}
  et.addEventListener("input", entityApply); ett.addEventListener("change", entityApply); entityApply();

  var os = document.getElementById("op-search");
  var ot = document.getElementById("op-type");
  var oe = document.getElementById("op-entity");
  var oh = document.getElementById("op-hits");
  var opTable = document.querySelectorAll("table")[1];
  function opApply() {{
    var q = (os.value || "").toLowerCase().trim();
    var rows = opTable.tBodies[0].rows, shown = 0;
    for (var i = 0; i < rows.length; i++) {{
      var r = rows[i];
      if (r.cells.length === 1) return;
      var ok = !q || (r.dataset.search || "").indexOf(q) !== -1;
      if (ot.value && r.dataset.type !== ot.value) ok = false;
      if (oe.value && r.dataset.source !== oe.value && r.dataset.destination !== oe.value) ok = false;
      r.classList.toggle("hidden", !ok);
      if (ok) shown++;
    }}
    oh.textContent = shown + " shown";
  }}
  os.addEventListener("input", opApply); ot.addEventListener("change", opApply);
  oe.addEventListener("change", opApply); opApply();
}})();
</script>
</body>
</html>
"""


def main(argv):
    db_path = Path(argv[1]) if len(argv) > 1 else DEFAULT_DB
    out_path = Path(argv[2]) if len(argv) > 2 else DEFAULT_OUT

    if not db_path.exists():
        sys.exit(f"Database not found: {db_path}")

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        entities, operations, officers, periods, categories, *_ = load(conn)
    finally:
        conn.close()

    out_path.write_text(
        build_html(db_path, entities, operations, officers, periods, categories),
        encoding="utf-8",
    )
    print(f"Wrote {out_path} ({len(entities)} entities, {len(operations)} operations)")


if __name__ == "__main__":
    main(sys.argv)
