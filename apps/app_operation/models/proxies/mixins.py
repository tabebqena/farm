"""Shared behavior for concrete operation proxies."""


class ShareholderRelatedEntitiesMixin:
    """Related-entity lookup for proxies whose URL entity is a shareholder."""

    @classmethod
    def get_related_entities(cls, url_entity, config):
        """Projects that list *url_entity* as an active shareholder."""
        from apps.app_entity.models import Entity, EntityType, StakeholderRole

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


class VariantConfigMixin:
    """Per-operation-type configuration dispatch for multi-type proxies.

    Subclasses define ``_VARIANT_CONFIG`` keyed by operation type.
    """

    _VARIANT_CONFIG: dict = {}

    @classmethod
    def operation_type_for_url(cls, url_str):
        """Return the operation type for a URL slug, or None if unknown."""
        for op_type, cfg in cls._VARIANT_CONFIG.items():
            if cfg["url_str"] == url_str:
                return op_type
        return None

    @classmethod
    def _type_config(cls, operation_type):
        """Per-type config dict used by ``Operation.resolve_request``."""
        return cls._VARIANT_CONFIG.get(operation_type, {})

    def _variant(self):
        """Per-type config dict for this row's operation type."""
        return self._VARIANT_CONFIG[self.operation_type]

    @property
    def label(self):
        """Display label for this variant."""
        return self._variant()["label"]

    @property
    def _source_role(self):
        """How the source entity is resolved for this variant."""
        return self._variant()["_source_role"]

    @property
    def _dest_role(self):
        """How the destination entity is resolved for this variant."""
        return self._variant()["_dest_role"]
