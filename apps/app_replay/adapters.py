"""View adapters: how a captured trace becomes a replayable submission.

Three kinds of knowledge live here:

* **Reference maps** — which URL kwargs and which payload fields carry a
  primary key, and of which model. Needed because a bundle's payload has source
  ids that must be translated to target ids.
* **Session builders** — some wizards keep their input in the session instead of
  the POST body (project setup, purchase/sale invoices). The session is not
  journaled, so it is reconstructed from the trace's ``SaveLog`` rows (falling
  back to live relations, filtered to rows that existed when the trace ran).
* **Session remappers** — the inverse, applied at replay time to translate the
  reconstructed ids into the target database.

Everything is keyed by ``view_name`` (the URL name recorded on the trace).
"""

# --------------------------------------------------------------------------- #
# Which URL kwargs carry which model
# --------------------------------------------------------------------------- #
#: ``view_name -> {kwarg: model label}``. A missing view, or an undeclared kwarg
#: whose value is a bare integer, is treated as unsupported at replay time.
KWARG_MODELS: dict[str, dict[str, str]] = {
    "project_setup": {},
    "person_create": {},
    "app_entity_financialcategory_add": {},
    "app_inventory_producttemplate_add": {},
    "purchase_submit": {"pk": "app_entity.entity"},
    "sale_submit": {"pk": "app_entity.entity"},
    "project_edit": {"pk": "app_entity.entity"},
    "entity_file_upload": {"pk": "app_entity.entity"},
    "operation_create_view": {"pk": "app_entity.entity"},
    "operation_update_view": {"pk": "app_operation.operation"},
    "add_vendor": {"pk": "app_entity.entity"},
    "add_client": {"pk": "app_entity.entity"},
    "edit_stakeholder": {"pk": "app_entity.stakeholder"},
    "expense_create_view": {"pk": "app_entity.entity"},
    "record_transaction_payment": {"pk": "app_operation.operation"},
    "record_accounting_adjustment": {"pk": "app_operation.operation"},
    "category_bulk_assign_view": {"parent_entity_id": "app_entity.entity"},
    "app_inventory_producttemplate_change": {
        "object_id": "app_inventory.producttemplate"
    },
}

# --------------------------------------------------------------------------- #
# Which payload fields carry which model (``*`` matches a formset index)
# --------------------------------------------------------------------------- #
PAYLOAD_MODELS: dict[str, dict[str, str]] = {
    "add_vendor": {"target_entity": "app_entity.entity"},
    "add_client": {"target_entity": "app_entity.entity"},
    "operation_create_view": {"secondary_entity": "app_entity.entity"},
    "category_bulk_assign_view": {
        "selected_categories": "app_entity.financialcategory"
    },
    "expense_create_view": {
        "lines-*-category": "app_entity.financialcategory",
        "lines-*-id": "app_operation.expenseline",
    },
    "app_inventory_producttemplate_add": {
        "entities": "app_entity.entity",
        "gives_birth_to": "app_inventory.producttemplate",
    },
    "app_inventory_producttemplate_change": {
        "entities": "app_entity.entity",
        "gives_birth_to": "app_inventory.producttemplate",
    },
}

#: Views whose session state is reconstructed instead of posted.
SESSION_KINDS = {
    "project_setup": "project_setup",
    "purchase_submit": "invoice_purchase",
    "sale_submit": "invoice_sale",
}

#: Views that re-submit a file upload and therefore cannot be replayed.
FILE_VIEWS = {"entity_file_upload"}


def field_matches(pattern: str, field: str) -> bool:
    """Match a payload field against a pattern that may contain one ``*``."""
    if "*" not in pattern:
        return pattern == field
    prefix, _, suffix = pattern.partition("*")
    return field.startswith(prefix) and field.endswith(suffix) and len(field) >= (
        len(prefix) + len(suffix)
    )


def payload_model(view_name: str, field: str) -> str | None:
    """Model label carried by ``field`` in a submission to ``view_name``."""
    for pattern, label in PAYLOAD_MODELS.get(view_name, {}).items():
        if field_matches(pattern, field):
            return label
    return None


# --------------------------------------------------------------------------- #
# Session reconstruction (export side)
# --------------------------------------------------------------------------- #
def _save(trace, model, **match):
    """First save of *model* in *trace* matching extra criteria.

    ``kind`` matches the ``SaveLog.kind`` column; every other criterion matches
    a value inside ``new_shape``.
    """
    for log in trace.saves.all().order_by("pk"):
        if log.model != model:
            continue
        if all(
            (log.kind == value if key == "kind" else log.new_shape.get(key) == value)
            for key, value in match.items()
        ):
            return log
    return None


def _saves(trace, model):
    return [log for log in trace.saves.all().order_by("pk") if log.model == model]


def _created_before(obj, trace):
    """Whether *obj* existed when *trace* ran (live-snapshot filtering)."""
    if obj is None:
        return False
    created = getattr(obj, "created_at", None)
    return created is None or created <= trace.created_at


def build_session(trace) -> dict | None:
    """Reconstruct the wizard session state for *trace*, if it uses one."""
    kind = SESSION_KINDS.get(trace.action)
    if kind == "project_setup":
        return {"kind": kind, "project": None, "data": _project_setup_draft(trace)}
    if kind in {"invoice_purchase", "invoice_sale"}:
        return _invoice_session(trace, kind)
    return None


def _project_setup_draft(trace) -> dict:
    """Rebuild the ``project_setup_wizard`` session draft.

    Category relations and stakeholder links are journaled by the setup itself,
    so they are read back from the trace's own ``create`` saves — exactly the
    rows this action made, no later additions. The template assignment lives in
    an auto-created M2M table that the journal does not see, so it is read from
    the live relation and filtered to templates that already existed when the
    trace ran.
    """
    from apps.app_entity.models import Entity
    from apps.app_entity.models.category import FinancialCategoriesEntitiesRelations

    entity_log = _save(trace, "entity", kind="create")
    if entity_log is None:
        raise ValueError("project_setup trace has no entity create row")
    entity = Entity.all_objects.filter(pk=int(entity_log.object_id)).first()
    if entity is None:
        raise ValueError(f"project {entity_log.object_id} no longer exists")

    categories = []
    for log in _saves(trace, "financialcategoriesentitiesrelations"):
        relation = FinancialCategoriesEntitiesRelations.all_objects.filter(
            pk=int(log.object_id)
        ).first()
        if relation is not None:
            categories.append(relation.category_id)

    templates = [
        template.pk
        for template in entity.product_templates.all()
        if _created_before(template, trace)
    ]

    roles = {"workers": "worker", "vendors": "vendor", "shareholders": "shareholder"}
    stakeholders = {section: [] for section in roles}
    for log in _saves(trace, "stakeholder"):
        role = log.new_shape.get("role")
        target = (log.new_shape.get("target") or {}).get("pk")
        for section, role_name in roles.items():
            if role == role_name and target is not None:
                stakeholders[section].append(int(target))

    return {
        "info": {
            "name": entity.name,
            "description": entity.description,
            "is_internal": bool(entity.is_internal),
            "is_vendor": bool(entity.is_vendor),
            "is_client": bool(entity.is_client),
            "active": bool(entity.active),
            "start_date": (
                entity.start_date.date().isoformat() if entity.start_date else None
            ),
        },
        "categories": sorted(set(categories)),
        "templates": sorted(set(templates)),
        **{key: sorted(set(values)) for key, values in stakeholders.items()},
    }


def _invoice_session(trace, kind: str) -> dict:
    """Rebuild a purchase/sale wizard session from operation + line saves."""
    direction = "purchase" if kind == "invoice_purchase" else "sale"
    op_log = _save(trace, "operation", kind="create")
    if op_log is None:
        raise ValueError(f"{direction}_submit trace has no operation create row")
    shape = op_log.new_shape
    project_field = "source" if direction == "purchase" else "destination"
    counterpart_field = "destination" if direction == "purchase" else "source"
    project_pk = (shape.get(project_field) or {}).get("pk")
    counterpart_pk = (shape.get(counterpart_field) or {}).get("pk")

    items: list[dict] = []
    for index, item in enumerate(_saves(trace, "invoiceitem")):
        item_shape = item.new_shape
        items.append(
            {
                "idx": index,
                "product_template_id": (item_shape.get("product_template") or {}).get("pk"),
                "description": item_shape.get("description", ""),
                "quantity": item_shape.get("quantity"),
                "unit_price": item_shape.get("unit_price"),
            }
        )

    # Received quantities and (for sales) the concrete product come from the
    # movement lines, which link back to their invoice item.
    by_item: dict[int, list[dict]] = {}
    for line in _saves(trace, "inventorymovementline"):
        link = (line.new_shape.get("invoice_item") or {}).get("pk")
        if link is not None:
            by_item.setdefault(int(link), []).append(line.new_shape)

    source_item_pks = [int(item.object_id) for item in _saves(trace, "invoiceitem")]
    for item, source_pk in zip(items, source_item_pks):
        lines = by_item.get(source_pk, [])
        if direction == "purchase":
            total = sum(float(line.get("quantity") or 0) for line in lines)
            item["received_qty"] = f"{total:g}" if total else "0"
            item["unique_id"] = ""
        else:
            product = next(
                (
                    (line.get("product") or {}).get("pk")
                    for line in lines
                    if (line.get("product") or {}).get("pk")
                ),
                None,
            )
            item["product_id"] = product

    paid = "0"
    for txn in _saves(trace, "transaction"):
        if txn.role == "PAYMENT_TXN":
            paid = txn.new_shape.get("amount") or "0"
            break

    session = {
        "date": shape.get("date"),
        "description": shape.get("description", ""),
        "total_amount": shape.get("amount"),
        "amount_paid": paid,
        "items": items,
    }
    if direction == "purchase":
        session["vendor_id"] = counterpart_pk
    else:
        session["client_id"] = counterpart_pk
    return {"kind": kind, "project": project_pk, "data": session}


# --------------------------------------------------------------------------- #
# Session remapping (replay side)
# --------------------------------------------------------------------------- #
class MissingReference(Exception):
    """A source id in a session/payload could not be mapped to the target."""


def _mapped(mapping: dict, label: str, source_pk) -> int:
    if source_pk in (None, ""):
        return None
    try:
        return mapping[label][int(source_pk)]
    except KeyError:
        raise MissingReference(
            f"{label} #{source_pk} was never created during replay"
        ) from None


def remap_session(session: dict, mapping: dict) -> tuple[str, dict]:
    """Translate a reconstructed session into target ids.

    Returns ``(session_key, data)`` ready for ``request.session[key] = data``.
    """
    kind = session["kind"]
    data = session["data"]
    if kind == "project_setup":
        return (
            "project_setup_wizard",
            {
                "info": dict(data["info"]),
                "categories": [
                    _mapped(mapping, "app_entity.financialcategory", pk)
                    for pk in data.get("categories", [])
                ],
                "templates": [
                    _mapped(mapping, "app_inventory.producttemplate", pk)
                    for pk in data.get("templates", [])
                ],
                "workers": [
                    _mapped(mapping, "app_entity.entity", pk)
                    for pk in data.get("workers", [])
                ],
                "vendors": [
                    _mapped(mapping, "app_entity.entity", pk)
                    for pk in data.get("vendors", [])
                ],
                "shareholders": [
                    _mapped(mapping, "app_entity.entity", pk)
                    for pk in data.get("shareholders", [])
                ],
            },
        )

    direction = "purchase" if kind == "invoice_purchase" else "sale"
    prefix = "purchase_wizard" if direction == "purchase" else "sale_wizard"
    project = _mapped(mapping, "app_entity.entity", session.get("project"))
    session_key = f"{prefix}_{project}"
    counterpart_field = "vendor_id" if direction == "purchase" else "client_id"
    remapped = {
        "date": data["date"],
        "description": data.get("description", ""),
        "total_amount": data["total_amount"],
        "amount_paid": data.get("amount_paid", "0"),
        "items": [],
    }
    remapped[counterpart_field] = _mapped(
        mapping, "app_entity.entity", data.get(counterpart_field)
    )
    for item in data.get("items", []):
        entry = {
            "idx": item["idx"],
            "description": item.get("description", ""),
            "quantity": item.get("quantity"),
            "unit_price": item.get("unit_price"),
        }
        if direction == "purchase":
            entry["product_template_id"] = _mapped(
                mapping, "app_inventory.producttemplate", item.get("product_template_id")
            )
            entry["received_qty"] = item.get("received_qty", "0")
            entry["unique_id"] = item.get("unique_id", "")
        else:
            entry["product_id"] = _mapped(
                mapping, "app_inventory.product", item.get("product_id")
            )
        remapped["items"].append(entry)
    return session_key, remapped


__all__ = [
    "KWARG_MODELS",
    "PAYLOAD_MODELS",
    "SESSION_KINDS",
    "FILE_VIEWS",
    "MissingReference",
    "build_session",
    "payload_model",
    "remap_session",
]
