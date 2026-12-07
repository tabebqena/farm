"""Top-level URL routing for the all-entity operation views.

Mounted at ``/operations/`` by the project URLconf. The entity-scoped operation
flows remain under ``/entities/operations/`` in
:mod:`apps.app_operation.urls`.
"""

from django.urls import path

from . import views

urlpatterns = [
    path(
        "",
        views.AllOperationsListView.as_view(),
        name="all_operations_list_view",
    ),
    path(
        "export/csv/",
        views.AllOperationsExportCsvView.as_view(),
        name="all_operations_export_csv_view",
    ),
    path(
        "export/pdf/",
        views.AllOperationsExportPdfView.as_view(),
        name="all_operations_export_pdf_view",
    ),
]
