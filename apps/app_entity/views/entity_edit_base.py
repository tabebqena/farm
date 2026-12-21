"""Shared edit view for Person and Project entities."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _
from django.views import View

from apps.app_base.logging_utils import audit_logger, build_error_details, logger
from apps.app_entity.models import Entity
from farm.shortcuts import get_object_or_404


class EntityEditView(View):
    """Shared GET/POST flow for editing an existing entity of one type."""

    entity_type = None
    form_class = None
    template_name = None
    entity_slug = ""
    entity_label = ""
    form_name = ""
    not_found_message = ""
    invalid_type_message = ""
    success_message = ""

    def _setup(self, pk):
        """Load and validate the entity. Returns ``(entity, response)``."""
        logger.debug(f"Fetching {self.entity_slug} entity | entity_pk={pk}")
        entity = get_object_or_404(
            Entity,
            pk=pk,
            error_message=self.not_found_message,
        )
        logger.debug(
            f"Entity loaded | entity_id={entity.id} | entity_name={entity.name} | "
            f"entity_type={entity.entity_type}"
        )

        if entity.entity_type != self.entity_type:
            error_msg = (
                f"Entity {entity.id} is not a {self.entity_label} "
                f"(type: {entity.entity_type})"
            )
            logger.warning(error_msg)
            audit_logger.info(
                f"invalid_entity_type_for_{self.entity_slug}_edit | "
                f"Entity:{entity.id} | user={self.request.user.username} | "
                f"actual_type={entity.entity_type} | "
                f"expected_type={self.entity_label.upper()}"
            )
            messages.error(self.request, self.invalid_type_message)
            return None, redirect("entity_list")

        self.entity = entity
        return entity, None

    def get(self, request, *args, **kwargs):
        """Render the entity-edit form."""
        entity, response = self._setup(kwargs["pk"])
        if response is not None:
            return response
        assert entity is not None
        logger.debug(
            f"GET request - initializing {self.entity_slug} form for editing | "
            f"entity_id={entity.id} | entity_name={entity.name}"
        )
        form = self.form_class(instance=entity, user=request.user)
        context = {"form": form, "entity": entity, "is_edit": True}
        return render(request, self.template_name, context)

    def post(self, request, *args, **kwargs):
        """Update the entity from a valid form submission."""
        entity, response = self._setup(kwargs["pk"])
        if response is not None:
            return response
        assert entity is not None
        logger.debug(
            f"Processing {self.entity_slug} update | entity_id={entity.id} | "
            f"user={request.user.username}"
        )
        form = self.form_class(request.POST, instance=entity, user=request.user)
        logger.debug(
            f"{self.form_name} instantiated with POST data for update | "
            f"fields_submitted={list(request.POST.keys())}"
        )

        if form.is_valid():
            logger.debug("Form validation passed")
            try:
                with transaction.atomic():
                    form.save()
                    logger.debug(
                        f"{self.entity_label} updated successfully | "
                        f"entity_id={entity.id} | entity_name={entity.name}"
                    )
                    audit_logger.info(
                        f"{self.entity_slug}_updated | Entity:{entity.id} | "
                        f"user={request.user.username} | name={entity.name}"
                    )
                    messages.success(
                        request,
                        str(self.success_message) % {"name": entity.name},
                    )
                    return redirect("entity_detail", pk=entity.pk)
            except Exception as e:
                error_details = build_error_details(
                    e,
                    extra={"entity_id": entity.id},
                    user=request.user,
                )
                logger.error(
                    f"{self.entity_label} update failed | "
                    f"exception_type={error_details['exception_type']} | "
                    f"error_message={error_details['error_message']} | "
                    f"entity_id={entity.id}"
                )
                audit_logger.error(
                    f"{self.entity_slug}_update_failed | Entity:{entity.id} | "
                    f"user={request.user.username} | error={error_details}"
                )
                messages.error(
                    request, _("Update failed: %(error)s") % {"error": str(e)}
                )
        else:
            error_details = {
                "field_errors": {f: list(msgs) for f, msgs in form.errors.items()},
                "entity_id": entity.id,
                "fields_submitted": list(request.POST.keys()),
            }
            logger.warning(f"Form validation failed | {error_details}")
            audit_logger.info(
                f"{self.entity_slug}_form_validation_failed | "
                f"Entity:{entity.id} | user={request.user.username} | "
                f"{error_details}"
            )

        context = {"form": form, "entity": entity, "is_edit": True}
        return render(request, self.template_name, context)
