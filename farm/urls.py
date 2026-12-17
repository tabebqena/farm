"""
URL configuration for farm project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf.urls.i18n import i18n_patterns
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path, reverse_lazy
from django.views.generic import RedirectView
from apps.app_base.admin_export import export_markdown_view
from apps.app_base.views import LoginView

from . import views as error_views

urlpatterns = [
    # Language-switching endpoint (not wrapped in i18n_patterns)
    path("i18n/", include("django.conf.urls.i18n")),
    # Unauthenticated liveness probe for the load balancer / orchestrator.
    path("healthz/", error_views.healthz, name="healthz"),
    # Public privacy policy (Google OAuth branding for the backup remote);
    # outside i18n_patterns so its URL never carries a language prefix.
    path("privacy/", error_views.privacy_policy, name="privacy_policy"),
]

urlpatterns += i18n_patterns(
    # Must precede ``admin/`` so the admin URLconf does not swallow it.
    path(
        "admin/export-markdown/",
        export_markdown_view,
        name="admin_export_markdown",
    ),
    path("admin/", admin.site.urls),
    path("entities/", include("apps.app_entity.urls")),
    path("entities/operations/", include("apps.app_operation.urls")),
    path("operations/", include("apps.app_operation.urls_all")),
    path("transactions/", include("apps.app_transaction.urls")),
    path("inventory/", include("apps.app_inventory.urls")),
    path("reports/", include("apps.app_report.urls")),
    path("audit/", include("apps.app_audit.urls")),
    path("notes/", include("apps.app_note.urls")),
    path("auth/", include("apps.app_base.urls")),
    path(
        "auth/password/change/",
        auth_views.PasswordChangeView.as_view(
            template_name="registration/password_change_form.html",
            success_url=reverse_lazy("password_change_done"),
        ),
        name="password_change",
    ),
    path(
        "auth/password/change/done/",
        auth_views.PasswordChangeDoneView.as_view(
            template_name="registration/password_change_done.html"
        ),
        name="password_change_done",
    ),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    # Todo: dashboard view
    path("", RedirectView.as_view(pattern_name="entity_list", permanent=False)),
    prefix_default_language=True,
)

# Custom error handlers
handler404 = error_views.handler404
handler500 = error_views.handler500
handler403 = error_views.handler403
handler400 = error_views.handler400
