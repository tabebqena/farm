"""Project-refund operation proxy.

:class:`ProjectRefundOperation` records funds returned from a project back to an
external source as a one-shot transaction.
"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_base.money import quantize_money
from apps.app_entity.models import EntityType
from apps.app_operation.models.operation import OneShotTransactionMixin, Operation
from apps.app_transaction.transaction_type import TransactionType


class ProjectRefundOperation(OneShotTransactionMixin, Operation):
    """Concrete operation proxy for a project refund.

    Records funds returned from a project back to an external source as a one-shot
    transaction.
    """

    _issuance_transaction_type = TransactionType.PROJECT_REFUND_ISSUANCE
    _payment_transaction_type = TransactionType.PROJECT_REFUND_PAYMENT

    url_str = "project-refunding"
    label = _("Project Refund")
    _source_role = "post"
    _dest_role = "url"
    theme_color = "success"
    theme_icon = "bi-box-arrow-in-down"

    class Meta:
        proxy = True
        verbose_name = _("Project Refund")

    @property
    def payment_source_fund(self):
        """The project fund returning the money."""
        return self.source  # clean_source ensures this is a project

    @property
    def payment_target_fund(self):
        """The funder (person/shareholder) fund receiving the refund."""
        return self.destination  # funder (person/shareholder)

    @property
    def project(self):
        """The project refunding the money (the source entity)."""
        return self.source

    @property
    def funder(self):
        """The person receiving the refund."""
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
        """Require the refund source to be a Project entity."""
        if not self.source.is_project:
            raise ValidationError(_("Project Refund source must be a Project entity."))

    def clean_destination(self):
        """Require the refund destination to be a Person entity."""
        if not self.destination.is_person:
            raise ValidationError(
                _("Project Refund destination must be a Person entity.")
            )

    def clean(self):
        """Require the refundee to be a shareholder; check balance/investment on create."""
        super().clean()
        # Shareholder check
        try:
            if self.source.is_project and self.destination.is_person:
                from apps.app_entity.models import StakeholderRole

                if not self.source.stakeholders.filter(
                    target=self.destination,
                    role=StakeholderRole.SHAREHOLDER,
                    active=True,
                ).exists():
                    raise ValidationError(
                        _(
                            "The refund destination must be a registered "
                            "shareholder of the project."
                        )
                    )
        except ValidationError:
            raise
        except Exception:
            pass  # type errors handled by clean_source / clean_destination

    def clean_on_create(self):
        """Check the project can pay the refund and the shareholder's net funded
        amount is not exceeded (create only; reversals bypass these)."""
        super().clean_on_create()
        try:
            fund = self.payment_source_fund
        except Exception:
            return
        if not fund.can_pay(self.amount, as_of=self.date):
            raise ValidationError(
                _(
                    "Insufficient project funds: balance is %(balance)s as "
                    "of %(date)s, cannot refund %(amount)s."
                )
                % {
                    "balance": fund.balance_at(self.date),
                    "date": self.date,
                    "amount": self.amount,
                }
            )
        # Refund must not exceed the net amount the shareholder has funded this project
        try:
            if (
                self.source_id
                and self.destination_id
                and self.source.is_project
                and self.destination.is_person
            ):
                from decimal import Decimal as D

                from django.db.models import Sum

                from apps.app_operation.models.operation_type import OperationType

                total_funded = quantize_money(
                    Operation.objects.filter(
                        operation_type=OperationType.PROJECT_FUNDING,
                        source=self.destination,
                        destination=self.source,
                        reversal_of__isnull=True,
                        reversed_by__isnull=True,
                    ).aggregate(total=Sum("amount"))["total"]
                ) or D("0.00")
                total_refunded = quantize_money(
                    Operation.objects.filter(
                        operation_type=OperationType.PROJECT_REFUND,
                        source=self.source,
                        destination=self.destination,
                        reversal_of__isnull=True,
                        reversed_by__isnull=True,
                    ).aggregate(total=Sum("amount"))["total"]
                ) or D("0.00")
                net_refundable = total_funded - total_refunded
                if self.amount > net_refundable:
                    raise ValidationError(
                        _(
                            "Refund amount %(amount)s exceeds the net amount "
                            "funded (%(net)s) by this shareholder."
                        )
                        % {"amount": self.amount, "net": net_refundable}
                    )
        except ValidationError:
            raise
        except Exception:
            pass
