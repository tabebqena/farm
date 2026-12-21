"""Shared helpers for user file uploads.

Provides the extension whitelist, size limit and the validation helper used by
the entity-file and operation-attachment upload views.
"""

from pathlib import Path

from django.utils.translation import gettext as _

ALLOWED_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".bmp",
    ".pdf",
    ".txt",
    ".csv",
    ".md",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
}

MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10 MB

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def validate_uploaded_file(uploaded) -> str | None:
    """Return a user-facing error message, or ``None`` when the file is valid."""
    if not uploaded:
        return _("No file selected.")
    if uploaded.size > MAX_UPLOAD_SIZE:
        return _(
            "File is too large (%(size)d bytes); the maximum allowed size is %(max)d bytes."
        ) % {"size": uploaded.size, "max": MAX_UPLOAD_SIZE}
    extension = Path(uploaded.name).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        return _(
            "Unsupported file type '%(ext)s'. Allowed: %(allowed)s."
        ) % {"ext": extension, "allowed": ", ".join(sorted(ALLOWED_EXTENSIONS))}
    return None


def is_image_name(name: str) -> bool:
    """Whether a file name has an image extension browsers can render inline."""
    return Path(name).suffix.lower() in IMAGE_EXTENSIONS


def is_image_file(uploaded) -> bool:
    """Whether the upload is an image that browsers can render inline."""
    return is_image_name(uploaded.name)


class ImageFileMixin:
    """Property mixin for uploaded files rendered inline when images."""

    @property
    def is_image(self) -> bool:
        """Whether the file is an image browsers can render inline."""
        return is_image_name(self.file.name)
