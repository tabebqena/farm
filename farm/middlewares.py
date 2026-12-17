"""Custom middleware for the farm project.

:class:`LoginRequiredMiddleware` redirects unauthenticated visitors to the login
page (keeping the ``next`` URL), exempting the login page, the admin index,
the public endpoints (health probe, privacy policy) and the ``/i18n/``
language-switching endpoint.

:class:`ReadOnlyMiddleware` turns every authenticated non-staff account into a
read-only account: unsafe HTTP methods are rejected unless the target view is
one of the small set of self-service writes in
:data:`READONLY_ALLOWED_VIEW_NAMES`. Staff (the ledger operators) are never
blocked.
"""

from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse
from django.utils.translation import gettext_lazy as _

#: Views a read-only account may still call with an unsafe HTTP method.
#:
#: ``view_name`` is the namespace-qualified name Django resolves (so the admin's
#: own ``login`` is ``admin:login`` and is *not* covered by ``login`` here).
#: These are self-service writes that do not touch the ledger: signing in and
#: out, changing the language, editing the account, and writing notes (the note
#: view still limits edits to the author or staff).
READONLY_ALLOWED_VIEW_NAMES = frozenset(
    {
        "login",
        "logout",
        "set_language",
        "profile_edit",
        "password_change",
        "password_change_done",
        "note_create",
        "project_note_create",
        "note_edit",
    }
)

#: HTTP methods that cannot change server state.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class LoginRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        # Cache exempt URL patterns
        self._exempt_patterns = None

    def get_exempt_patterns(self):
        if self._exempt_patterns is None:
            self._exempt_patterns = [
                reverse("login"),
                reverse("admin:index"),
                reverse("healthz"),
                # Public privacy policy page (Google OAuth branding).
                reverse("privacy_policy"),
                "/i18n/",  # Language switching endpoint
            ]
        return self._exempt_patterns

    def __call__(self, request):
        if not request.user.is_authenticated:
            exempt_patterns = self.get_exempt_patterns()

            # Check if the current path matches any exempt pattern
            is_exempt = any(
                request.path == pattern or
                request.path.startswith(pattern)
                for pattern in exempt_patterns
            )

            if not is_exempt:
                return redirect(f"{reverse('login')}?next={request.path}")

        return self.get_response(request)


class ReadOnlyMiddleware:
    """Reject writes from authenticated non-staff (read-only) accounts.

    This is the server-side backstop for read-only access: it does not depend on
    every mutating view remembering to check ``request.user.is_staff``. Requests
    that do not resolve to a view are left to Django's normal 404 handling.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.method not in SAFE_METHODS
            and request.user.is_authenticated
            and not request.user.can_write
        ):
            try:
                match = resolve(request.path_info)
            except Resolver404:
                # Not a real URL: let Django answer with its normal 404.
                return self.get_response(request)
            if match.view_name not in READONLY_ALLOWED_VIEW_NAMES:
                raise PermissionDenied(
                    _("Your account has read-only access to this system.")
                )
        return self.get_response(request)
