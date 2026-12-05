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
]
