"""Admin download endpoint for the NotebookLLM Markdown export.

The management command ``export_markdown`` writes the file to disk; this view
serves the same document as a download from the Django admin index, so a staff
user can grab the current database snapshot without shell access.
"""

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

from .management.commands.export_markdown import build_markdown_document


@require_GET
@staff_member_required
def export_markdown_view(request: HttpRequest) -> HttpResponse:
    """Stream the database as a ``.md`` attachment.

    ``staff_member_required`` sends anonymous users to the admin login and
    rejects active non-staff accounts, matching the admin's own access rule.
    """
    document = build_markdown_document()
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    response = HttpResponse(
        document, content_type="text/markdown; charset=utf-8"
    )
    response["Content-Disposition"] = (
        f'attachment; filename="farm-database-{stamp}.md"'
    )
    return response
