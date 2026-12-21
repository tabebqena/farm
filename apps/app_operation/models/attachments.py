"""Operation attachment model.

:class:`OperationAttachment` attaches a document or image (invoice scans,
receipts, contracts, …) to an operation. Images are displayed inline in the
app; every attachment can be downloaded.
"""

from datetime import date as today_date

from django.conf import settings
from django.db import models
from apps.app_base.fields import BusinessDateTimeField
from django.utils.translation import gettext_lazy as _

from apps.app_base.models import BaseModel


class OperationAttachment(BaseModel):
    """A file attached to an :class:`Operation`."""

    operation = models.ForeignKey(
        "app_operation.Operation",
        on_delete=models.PROTECT,
        related_name="attachments",
        verbose_name=_("operation"),
    )
    title = models.CharField(_("title"), max_length=200, blank=True)
    date = BusinessDateTimeField(_("date"), default=today_date.today)
    file = models.FileField(_("file"), upload_to="operation_files/%Y/%m/")
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="operation_attachments_uploaded",
        verbose_name=_("officer"),
        null=True,
        blank=True,
    )

    @property
    def is_image(self) -> bool:
        """Whether the file is an image browsers can render inline."""
        from pathlib import Path

        from apps.app_base.uploads import IMAGE_EXTENSIONS

        return Path(self.file.name).suffix.lower() in IMAGE_EXTENSIONS

    def __str__(self):
        return f"{self.title or self.file.name} (Operation {self.operation_id})"

    class Meta:
        verbose_name = _("operation attachment")
        verbose_name_plural = _("operation attachments")
        ordering = ["-date", "-created_at"]
