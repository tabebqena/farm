"""CSV, PDF and Markdown exports for the operation lists.

All exports answer the *same* query as the page they are launched from: the
list templates submit their filter form to these views, so the active date
range and operation-type selection travel with the request. Pagination is
ignored — an export contains every matching row, and the applied query is
recorded at the top of the file.

The Markdown format is aimed at LLM notebook tools (NotebookLM and similar):
it carries a self-contained reading contract next to the operation table so a
model does not infer rows the export never contained.
"""

import csv

from django.db.models import Q
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.translation import gettext as _
from django.views import View
from weasyprint import HTML

from apps.app_base.logging_utils import audit_logger
from apps.app_operation.exporting import (
    build_export_rows,
    export_cells,
    export_columns,
    export_filename,
    export_metadata,
    export_title,
    footer_cells,
    pdf_cells,
    pdf_footer,
)
from apps.app_operation.filtering import (
    apply_filters,
    available_counterparty_choices,
    available_type_choices,
    cast_operations,
    parse_filters,
    scope_operations,
)
from apps.app_operation.markdown_export import build_markdown_document
from apps.app_operation.models.operation import Operation
from apps.app_entity.models import Entity
from farm.shortcuts import get_object_or_404


class _OperationExportView(View):
    """Shared export pipeline: resolve scope, filter, build, respond.

    Subclasses only pick the output format. Entity-scoped routes carry
    ``person_pk``; the global routes do not, and export every operation.
    """

    export_format = "csv"

    def get(self, request, *args, **kwargs):
        """Build and return the export for the submitted filters."""
        entity = None
        if "person_pk" in kwargs:
            entity = get_object_or_404(
                Entity,
                pk=kwargs["person_pk"],
                error_message="Entity not found or has been deleted.",
            )
            queryset = Operation.objects.filter(
                Q(source=entity) | Q(destination=entity)
            ).select_related("source", "destination")
        else:
            queryset = Operation.objects.select_related("source", "destination")

        choice_operations = scope_operations(request, queryset)
        available_types, _choices = available_type_choices(choice_operations)
        counterparty_choices = available_counterparty_choices(
            choice_operations, entity=entity
        )
        filters = parse_filters(request, available_types, counterparty_choices)
        filtered = apply_filters(queryset, filters)
        rows = build_export_rows(cast_operations(filtered), entity=entity)
        entity_scope = entity is not None
        scope_label = entity.name if entity_scope else _("All operations")
        metadata = export_metadata(request, filters, scope_label, len(rows))

        audit_logger.info(
            f"operations_exported | format={self.export_format} | "
            f"scope={'entity:' + str(entity.pk) if entity_scope else 'all'} | "
            f"user={request.user.get_username()} | "
            f"query={request.GET.urlencode() or '-'} | rows={len(rows)}"
        )

        if self.export_format == "csv":
            return self._csv_response(entity, entity_scope, metadata, rows)
        if self.export_format == "pdf":
            return self._pdf_response(request, entity, entity_scope, metadata, rows)
        return self._markdown_response(entity, metadata, rows)

    def _csv_response(self, entity, entity_scope, metadata, rows):
        """Render the export as a UTF-8 (BOM) CSV attachment."""
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="{export_filename(entity, "csv")}"'
        )
        # The BOM keeps Excel from mangling Arabic text.
        response.write("\ufeff")
        writer = csv.writer(response, lineterminator="\r\n")
        for label, value in metadata:
            writer.writerow([label, value])
        writer.writerow([])
        writer.writerow(export_columns(entity_scope))
        for row in rows:
            writer.writerow(export_cells(row, entity_scope))
        for footer in footer_cells(rows, entity_scope):
            writer.writerow(footer)
        return response

    def _pdf_response(self, request, entity, entity_scope, metadata, rows):
        """Render the export as a WeasyPrint PDF attachment."""
        context = {
            "title": export_title(entity),
            "metadata": metadata,
            "columns": export_columns(entity_scope),
            "rows": [pdf_cells(row, entity_scope) for row in rows],
            "footer": pdf_footer(rows, entity_scope),
        }
        html = render_to_string(
            "app_operation/operation_export_pdf.html", context, request=request
        )
        response = HttpResponse(
            HTML(string=html).write_pdf(), content_type="application/pdf"
        )
        response["Content-Disposition"] = (
            f'attachment; filename="{export_filename(entity, "pdf")}"'
        )
        return response

    def _markdown_response(self, entity, metadata, rows):
        """Render the export as a Markdown attachment for LLM notebooks."""
        document = build_markdown_document(entity, metadata, rows)
        response = HttpResponse(
            document, content_type="text/markdown; charset=utf-8"
        )
        response["Content-Disposition"] = (
            f'attachment; filename="{export_filename(entity, "md")}"'
        )
        return response


class OperationExportCsvView(_OperationExportView):
    """Export an entity's filtered operation history as CSV."""

    export_format = "csv"


class OperationExportPdfView(_OperationExportView):
    """Export an entity's filtered operation history as PDF."""

    export_format = "pdf"


class OperationExportMarkdownView(_OperationExportView):
    """Export an entity's filtered operation history as Markdown."""

    export_format = "md"


class AllOperationsExportCsvView(_OperationExportView):
    """Export the filtered global operation list as CSV."""

    export_format = "csv"


class AllOperationsExportPdfView(_OperationExportView):
    """Export the filtered global operation list as PDF."""

    export_format = "pdf"
