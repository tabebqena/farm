"""View for editing an existing Person entity.

:class:`PersonEditView` loads the entity, verifies it is actually a Person, and
updates it through :class:`~apps.app_entity.forms.PersonForm`.
"""

from django.utils.translation import gettext_lazy as _

from apps.app_entity.forms import PersonForm
from apps.app_entity.models import EntityType

from .entity_edit_base import EntityEditView


class PersonEditView(EntityEditView):
    """Edit an existing Person entity."""

    entity_type = EntityType.PERSON
    form_class = PersonForm
    template_name = "app_entity/person_form.html"
    entity_slug = "person"
    entity_label = "Person"
    form_name = "PersonForm"
    not_found_message = _("Person not found or has been deleted.")
    invalid_type_message = _("This entity is not a Person.")
    success_message = _("Identity for %(name)s updated successfully.")
