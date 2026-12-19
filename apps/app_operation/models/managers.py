"""Custom querysets and managers for operations.

Provides :class:`OperationQuerySet` (which blocks bulk ``update`` /
``bulk_create`` so operations only change through validated saves) together
with the default manager used by :class:`Operation`. ``delete()`` runs the
whole-set guarded hard-delete planner, which always refuses operations
(they are reversal-only, plus the grace-window ``hard_delete`` path).
"""

from django.db import models
from django.utils.translation import gettext_lazy as _


class OperationQuerySet(models.QuerySet):
    """QuerySet that blocks bulk writes and can re-cast rows to proxies.

    Bulk ``update`` / ``bulk_create`` raise; ``delete`` delegates to the
    guarded hard-delete planner (operations are restricted, so it raises
    naming reversal / grace Undo and deletes nothing); :meth:`cast` re-types
    each result into its operation proxy subclass.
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

    def delete(self):
        """Guarded delete attempt for every operation in the queryset.

        Operations are not ``_hard_delete_allowed``, so this raises the
        restricted-path ``ValidationError`` with nothing deleted. Returns the
        Django-style ``(count, {model_label: count})`` tuple when it runs.
        """
        from apps.app_base.models import execute_guarded_hard_delete

        return execute_guarded_hard_delete(list(self), using=self.db)

    def cast(self):
        """
        Re-casts each Operation instance in the queryset to its correct proxy subclass.
        Call this when you need type-specific behavior on query results.
        Usage: Operation.objects.filter(...).cast()
        """
        from apps.app_operation.models.proxies import PROXY_MAP

        results = list(self)
        for obj in results:
            proxy_cls = PROXY_MAP.get(obj.operation_type)
            if proxy_cls:
                obj.__class__ = proxy_cls
        return results


class OperationManager(models.Manager):
    """Default manager for operations, with proxy casting."""

    def get_queryset(self):
        """Return all operations."""
        return OperationQuerySet(self.model, using=self._db)

    def cast(self, instance):
        """Cast a single Operation instance to its proxy subclass."""
        from apps.app_operation.models.proxies import PROXY_MAP

        proxy_cls = PROXY_MAP.get(instance.operation_type)
        if proxy_cls:
            instance.__class__ = proxy_cls
        return instance
