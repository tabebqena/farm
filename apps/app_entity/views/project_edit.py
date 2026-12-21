"""View for editing an existing Project entity.

:class:`ProjectEditView` loads the entity, verifies it is actually a Project,
and updates it through :class:`~apps.app_entity.forms.ProjectForm`.
"""

from django.utils.translation import gettext_lazy as _

from apps.app_entity.forms import ProjectForm
from apps.app_entity.models import EntityType

from .entity_edit_base import EntityEditView


class ProjectEditView(EntityEditView):
    """Edit an existing Project entity."""

    entity_type = EntityType.PROJECT
    form_class = ProjectForm
    template_name = "app_entity/project_form.html"
    entity_slug = "project"
    entity_label = "Project"
    form_name = "ProjectForm"
    not_found_message = _("Project not found or has been deleted.")
    invalid_type_message = _("This entity is not a Project.")
    success_message = _("Project '%(name)s' updated successfully.")
