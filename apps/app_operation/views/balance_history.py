"""Lazy balance-history modal fragment for the entity operation list."""

from django.shortcuts import render
from django.utils.translation import gettext as _
from django.views import View

from apps.app_base.logging_utils import logger
from apps.app_entity.models import Entity
from apps.app_transaction.balance_history import (
    build_balance_chart,
    load_balance_history,
)
from farm.shortcuts import get_object_or_404


class EntityBalanceHistoryFragmentView(View):
    """Render an entity's fund-balance chart as a modal-content fragment.

    The operation list only links here; the history query and SVG geometry are
    built when the modal is opened.
    """

    def get(self, request, *args, **kwargs):
        entity_pk = kwargs["person_pk"]
        logger.debug(
            f"Fetching entity balance history fragment | entity_pk={entity_pk} | "
            f"user={request.user.username}"
        )
        entity = get_object_or_404(
            Entity,
            pk=entity_pk,
            error_message=_("Entity not found or has been deleted."),
        )
        history = load_balance_history(entity)
        chart = build_balance_chart(history)
        return render(
            request,
            "app_operation/snippets/balance_history_modal_body.html",
            {
                "entity": entity,
                "history": history,
                "chart": chart,
                "has_activity": bool(history.points),
            },
        )
