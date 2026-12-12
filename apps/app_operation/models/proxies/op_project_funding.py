"""Project-funding operation proxy.

:class:`ProjectFundingOperation` records funds injected into a project from an
external source as a one-shot transaction.
"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_entity.models import EntityType
from apps.app_operation.models.operation import OneShotTransactionMixin, Operation
from apps.app_transaction.transaction_type import TransactionType


class ProjectFundingOperation(OneShotTransactionMixin, Operation):
    """Concrete operation proxy for project funding.

    Records funds injected into a project from an external source as a one-shot
    transaction.
    """

    _issuance_transaction_type = TransactionType.PROJECT_FUNDING_ISSUANCE
    _payment_transaction_type = TransactionType.PROJECT_FUNDING_PAYMENT

    url_str = "project-funding"
    label = _("Project Funding")
    _source_role = "url"
    _dest_role = "post"

    class Meta:
        proxy = True
        verbose_name = _("Project Funding")

    @property
    def payment_source_fund(self):
        """The funder (person/shareholder) fund providing the funds."""
        return self.source  # funder (person/shareholder)

    @property
    def payment_target_fund(self):
        """The project fund receiving the funding."""
        return self.destination  # clean_destination ensures this is a project

    @property
    def funder(self):
        """The person injecting the funds."""
        return self.source

    @property
    def project(self):
        """The project being funded (the destination entity)."""
        return self.destination

    @classmethod
    def get_related_entities(cls, url_entity, config):
        """Projects that list *url_entity* as an active shareholder."""
        from apps.app_entity.models import Entity, StakeholderRole

        return (
            Entity.objects.filter(
                entity_type=EntityType.PROJECT,
                stakeholders__target=url_entity,
                stakeholders__active=True,
                stakeholders__role=StakeholderRole.SHAREHOLDER,
            )
            .distinct()
            .all()
        )

    def clean_source(self):
        """Require the funding source to be a Person entity."""
        if not self.source.is_person:
            raise ValidationError(_("Project Funding source must be a Person entity."))

    def clean_destination(self):
        """Require the funding destination to be a Project entity."""
        if not self.destination.is_project:
            raise ValidationError(
                _("Project Funding destination must be a Project entity.")
            )

    def clean(self):
        """Require the funder to be a shareholder; check the balance on create."""
        super().clean()
        # Shareholder check
        try:
            if self.source.is_person and self.destination.is_project:
                from apps.app_entity.models import StakeholderRole

                if not self.destination.stakeholders.filter(
                    target=self.source,
                    role=StakeholderRole.SHAREHOLDER,
                    active=True,
                ).exists():
                    raise ValidationError(
                        _(
                            "The funding source must be a registered shareholder "
                            "of the project."
                        )
                    )
        except ValidationError:
            raise
        except Exception:
            pass  # type errors handled by clean_source / clean_destination

    def clean_on_create(self):
        """Check the funder can cover the funding amount on create."""
        super().clean_on_create()
        try:
            fund = self.payment_source_fund
        except Exception:
            return
        if not fund.can_pay(self.amount, as_of=self.date):
            raise ValidationError(
                _(
                    "Insufficient funds: balance is %(balance)s as of "
                    "%(date)s, cannot fund %(amount)s."
                )
                % {
                    "balance": fund.balance_at(self.date),
                    "date": self.date,
                    "amount": self.amount,
                }
            )
