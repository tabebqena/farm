"""Models for the animal-health app.

Defines :class:`MedicalRecord`, a veterinary / health record linked to an
individual animal (an inventory :class:`~apps.app_inventory.models.Product`
whose template has an ANIMAL nature). Records track check-ups, vaccinations,
treatments and diagnoses together with the animal's health status at the time.
"""

from datetime import date as today_date

from django.conf import settings
from django.db import models
from apps.app_base.fields import BusinessDateTimeField
from django.utils.translation import gettext_lazy as _

from apps.app_base.models import BaseModel


class MedicalRecord(BaseModel):
    """
    A health/veterinary record linked to an individual animal (a Product with an
    ANIMAL product template).

    Health state is captured per record via ``status`` (there is no single
    ``health_status`` field on Product).
    """

    _hard_delete_allowed = True

    class RecordType(models.TextChoices):
        """Kind of health/veterinary record."""

        CHECKUP = "CHECKUP", _("Check-up")
        VACCINATION = "VACCINATION", _("Vaccination")
        TREATMENT = "TREATMENT", _("Treatment")
        DIAGNOSIS = "DIAGNOSIS", _("Diagnosis")
        OTHER = "OTHER", _("Other")

    class HealthStatus(models.TextChoices):
        """Animal health state recorded on a medical record."""

        HEALTHY = "HEALTHY", _("Healthy")
        SICK = "SICK", _("Sick")
        UNDER_TREATMENT = "UNDER_TREATMENT", _("Under treatment")
        RECOVERED = "RECOVERED", _("Recovered")
        UNKNOWN = "UNKNOWN", _("Unknown")

    product = models.ForeignKey(
        "app_inventory.Product",
        on_delete=models.PROTECT,
        related_name="medical_records",
        verbose_name=_("product"),
        help_text=_("The animal this medical record belongs to."),
    )
    date = BusinessDateTimeField(_("date"), default=today_date.today)
    record_type = models.CharField(
        _("record type"), choices=RecordType.choices, max_length=20
    )
    status = models.CharField(
        _("status"),
        choices=HealthStatus.choices,
        max_length=20,
        default=HealthStatus.UNKNOWN,
        help_text=_("Health status at the time this record was made."),
    )
    next_due_date = BusinessDateTimeField(
        _("next due date"), null=True, blank=True, help_text=_("e.g. next vaccination.")
    )
    notes = models.TextField(_("notes"), blank=True)
    officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        # PROTECT, not SET_NULL: delete() never hard-deletes or nulls, so a
        # record's officer link is a protected dependency.
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("officer"),
    )

    class Meta:
        verbose_name = _("medical record")
        verbose_name_plural = _("medical records")
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.product} – {self.get_record_type_display()} ({self.date})"
