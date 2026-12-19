"""Custom model managers and querysets used by the farm models.

:class:`SafeQuerySet` blocks bulk ``update`` / ``bulk_create`` /
``bulk_update`` so rows only change through validated, individual ``save()``
calls. Its ``delete()`` plans the whole selected set through the guarded
hard-delete path in :mod:`apps.app_base.models` (blockers -> auto-collected
owned rows -> one Collector inside one atomic block); there is no bare bulk
hard delete.
"""

from django import conf
from django.db import models
from django.utils.translation import gettext_lazy as _

# TODO use database level constrains for dataintegrity.
# TODO add finiancial period closing


# -----------------------------
# Custom Managers
# -----------------------------
class SafeQuerySet(models.QuerySet):
    """QuerySet that blocks bulk writes and guards deletes.

    ``update()`` / ``bulk_create()`` / ``bulk_update()`` raise so rows only
    change through validated individual saves. ``delete()`` delegates to the
    whole-set guarded hard-delete planner (see
    :func:`apps.app_base.models.execute_guarded_hard_delete`), honouring this
    queryset's database alias. Returns the Django-style
    ``(count, {model_label: count})`` tuple.
    """

    def update(self, **kwargs):
        """Block direct bulk updates; require validated individual saves."""
        raise NotImplementedError(
            _("Direct .update() is blocked. Use individual .save() for validation.")
        )

    def bulk_create(self, objs, **kwargs):
        """Block bulk creation; require validated individual saves."""
        raise NotImplementedError(
            _("Direct .bulk_create() is blocked. Save objects individually.")
        )

    def bulk_update(self, objs, fields, **kwargs):
        """Block bulk updates outside ``DEBUG``; require validated individual saves."""
        if conf.settings.DEBUG:
            return super().bulk_update(objs, fields, **kwargs)
        raise NotImplementedError(
            _("Direct .bulk_update() is blocked. Save objects individually.")
        )

    def delete(self):
        """Guarded hard delete of every row in the queryset, as one set.

        Lazily imports the planner: ``apps.app_base.models`` imports this
        module, so the import must wait until a delete actually runs.
        """
        from apps.app_base.models import execute_guarded_hard_delete

        return execute_guarded_hard_delete(list(self), using=self.db)


DefaultManager = SafeQuerySet.as_manager()
