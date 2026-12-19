"""Admin delete ban: no model may be deleted from Django admin.

Deletion happens only through code paths — the guarded ``BaseModel.delete()``
in a shell session (master data) and the grace-window
``Operation.hard_delete`` Undo UI. :class:`NoDeleteModelAdminMixin` is applied
to every ``ModelAdmin`` and every inline admin, and the dashboard system check
:func:`check_admin_delete_ban` (registered in ``AppBaseConfig.ready``) fails if
any registered admin or inline still allows deletion, so a future admin class
cannot silently reopen the admin delete surface.
"""

from django.contrib import admin
from django.core.checks import Error


class NoDeleteModelAdminMixin:
    """Ban delete permission on a ModelAdmin or an InlineModelAdmin."""

    def has_delete_permission(self, request, obj=None):
        return False


def check_admin_delete_ban(app_configs, **kwargs):
    """System check: every registered admin/inline must deny delete permission."""
    errors = []
    for model, model_admin in admin.site._registry.items():
        # has_delete_permission needs a request for custom overrides that
        # inspect it; a permissive override that only looks at the request
        # type is still caught because our banned admins ignore the request.
        try:
            allowed = model_admin.has_delete_permission(None, None)
        except Exception:
            allowed = True
        if allowed:
            errors.append(
                Error(
                    f"Admin for {model._meta.label} allows deletion; "
                    "apply NoDeleteModelAdminMixin (hard delete is code-path only).",
                    id="app_base.admin_delete_allowed",
                )
            )
        for inline in getattr(model_admin, "inlines", []) or []:
            try:
                inline_allowed = inline.has_delete_permission(None, None)
            except Exception:
                inline_allowed = True
            if inline_allowed:
                errors.append(
                    Error(
                        f"Inline {inline.__name__} on {model._meta.label} allows "
                        "deletion; apply NoDeleteModelAdminMixin.",
                        id="app_base.admin_inline_delete_allowed",
                    )
                )
    return errors
