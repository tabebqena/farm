"""Entity detail view.

:class:`EntityDetailView` shows a single entity together with its financial
summary — current payables, receivables and inventory value.
"""

from datetime import date

from django.conf import settings
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import logger
from farm.shortcuts import get_object_or_404
from apps.app_entity.models import Entity, EntityType
from apps.app_inventory.stock import inventory_value
from apps.app_note.forms import ProjectNoteForm
from apps.app_note.models import Note


class EntityDetailView(View):
    """Display entity detail page."""

    def get(self, request, *args, **kwargs):
        """Render an entity's detail page with its financial summary."""
        pk = kwargs["pk"]
        logger.debug(
            f"Fetching entity details | entity_pk={pk} | user={request.user.username}"
        )
        entity = get_object_or_404(
            Entity,
            pk=pk,
            error_message=_("Entity not found or has been deleted."),
        )
        logger.debug(
            f"Entity loaded | entity_id={entity.id} | entity_type={entity.entity_type} | "
            f"entity_name={entity.name}"
        )

        edit_view = 'project_edit' if entity.entity_type == EntityType.PROJECT else 'person_edit'
        request.navigation_overrides = {
            'related_urls': {
                'edit': reverse(edit_view, kwargs={'pk': entity.pk}),
            }
        }

        logger.debug(f"Computing entity financial summary | entity_id={entity.id}")
        payables = entity.payables
        receivables = entity.receivables
        stock_value = inventory_value(entity, date.today())
        logger.debug(
            f"Financial summary computed | payables={payables} | receivables={receivables} | "
            f"stock_value={stock_value}"
        )

        # Split the project's stakeholder links so the UI can show active links
        # by default and inactive ones on a separate tab.
        active_stakeholders = []
        inactive_stakeholders = []
        if entity.is_project:
            for stakeholder in entity.stakeholders.select_related("target"):
                if stakeholder.active:
                    active_stakeholders.append(stakeholder)
                else:
                    inactive_stakeholders.append(stakeholder)

        context = {
            "entity": entity,
            "payables": payables,
            "receivables": receivables,
            "stock_value": stock_value,
            "active_stakeholders": active_stakeholders,
            "inactive_stakeholders": inactive_stakeholders,
            "files": entity.files.all(),
            "notes": (
                Note.objects.visible_to(request.user)
                .filter(project=entity)
                .select_related("author")[:10]
                if entity.is_project
                else Note.objects.none()
            ),
            "note_form": ProjectNoteForm(),
            "currency": getattr(settings, "CURRENCY_SYMBOL", "$"),
            "notebook_export": entity.get_notebook_export_state(),
        }

        return render(request, "app_entity/entity_detail.html", context)
