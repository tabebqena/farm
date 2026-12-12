"""Internal-transfer operation proxy.

:class:`InternalTransferOperation` moves funds between two entities that belong
to the same owner, posting a one-shot transaction between their funds.
"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from apps.app_entity.models import EntityType
from apps.app_operation.models.operation import OneShotTransactionMixin, Operation
from apps.app_transaction.transaction_type import TransactionType


class InternalTransferOperation(OneShotTransactionMixin, Operation):
    """Concrete operation proxy for an internal transfer.

    Moves funds between two entities that belong to the same owner via a one-shot
    transaction between their funds.
    """

    _issuance_transaction_type = TransactionType.INTERNAL_TRANSFER_ISSUANCE
    _payment_transaction_type = TransactionType.INTERNAL_TRANSFER_PAYMENT

    url_str = "internal-transfer"
    label = _("Internal Transfer")
    _source_role = "url"
    _dest_role = "post"

    class Meta:
        proxy = True
        verbose_name = _("Internal Transfer")

    @property
    def payment_source_fund(self):
        """The internal entity fund being debited."""
        return self.source  # clean ensures this is an internal entity

    @property
    def payment_target_fund(self):
        """The internal entity fund being credited."""
        return self.destination  # clean ensures this is an internal entity

    @classmethod
    def get_related_entities(cls, url_entity, config):
        """Other internal person entities available as transfer partners."""
        from apps.app_entity.models import Entity

        return (
            Entity.objects.filter(entity_type=EntityType.PERSON)
            .exclude(pk=url_entity.pk)
            .all()
        )

    def clean(self):
        """Require internal, non-system/world entities and sufficient source funds."""
        if not self.source.is_internal:
            raise ValidationError(
                _("Internal Transfer source must be an internal entity.")
            )
        if not self.destination.is_internal:
            raise ValidationError(
                _("Internal Transfer destination must be an internal entity.")
            )
        if self.source.is_system or self.source.is_world:
            raise ValidationError(
                _("Internal Transfer source cannot be a system or world entity.")
            )
        if self.destination.is_system or self.destination.is_world:
            raise ValidationError(
                _(
                    "Internal Transfer destination cannot be a system or world "
                    "entity."
                )
            )
        return super().clean()

    def clean_on_create(self):
        """Check the source fund can cover the transfer amount on create."""
        super().clean_on_create()
        source_fund = self.source
        # Route through can_pay so the virtual (system/world) exemption and the
        # active-entity rule stay centralized on the Entity model. Check the
        # operation date so a backdated transfer cannot spend later inflows.
        if not source_fund.can_pay(self.amount, as_of=self.date):
            raise ValidationError(
                _(
                    "Insufficient funds: source fund balance "
                    "(%(balance)s) as of %(date)s "
                    "is less than transfer amount (%(amount)s)."
                )
                % {
                    "balance": source_fund.balance_at(self.date),
                    "date": self.date,
                    "amount": self.amount,
                }
            )
