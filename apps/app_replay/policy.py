"""Per-model audit/export policy.

Why a registry instead of a base class on the models themselves: the policy
describes models this app does not own — ``auth.User``, join tables, proxy
targets — and putting it on the model would make every business app depend on
export concerns. Keeping it here preserves the one-way dependency
(``app_replay`` -> ``app_audit``).

``mode`` values:

``content``
    The row's data is replayed by the action that created it.
``identity``
    The row is created once from an explicit section (users) and then only
    mapped; it is never re-created from an action.
``derived``
    The row is produced by business code during replay (ledger transactions,
    financial periods, products). It has no natural key and is only mapped.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Policy:
    """How one model participates in export/replay."""

    label: str
    natural: tuple[str, ...] = ()
    mode: str = "content"
    #: Models whose rows ``manage.py seed`` owns. Used to build the seed
    #: fingerprint from orphan ``SaveLog`` rows (``trace IS NULL``).
    seeded: bool = False


POLICIES: dict[str, Policy] = {
    "auth.user": Policy(
        label="auth.user",
        natural=("username",),
        mode="identity",
    ),
    "app_entity.entity": Policy(
        label="app_entity.entity",
        natural=("entity_type", "name"),
        mode="content",
        seeded=True,
    ),
    "app_entity.financialcategory": Policy(
        label="app_entity.financialcategory",
        natural=("name",),
        mode="content",
        seeded=True,
    ),
    "app_entity.stakeholder": Policy(
        label="app_entity.stakeholder",
        natural=("parent", "target", "role"),
        mode="content",
    ),
    "app_entity.financialcategoriesentitiesrelations": Policy(
        label="app_entity.financialcategoriesentitiesrelations",
        natural=("entity", "category"),
        mode="content",
    ),
    "app_inventory.producttemplate": Policy(
        label="app_inventory.producttemplate",
        natural=(
            "name",
            "nature",
            "sub_category",
            "default_unit",
            "tracking_mode",
            "has_tag",
        ),
        mode="content",
        seeded=True,
    ),
    "app_operation.financialperiod": Policy(
        label="app_operation.financialperiod",
        natural=("entity", "start_date"),
        mode="derived",
    ),
    "app_inventory.product": Policy(
        label="app_inventory.product",
        natural=("entity", "unique_id"),
        mode="derived",
    ),
}


def policy_for(label: str) -> Policy | None:
    """Return the policy for a model label (``app_label.model``), if any."""
    return POLICIES.get(label.lower())


def seeded_labels() -> tuple[str, ...]:
    """Model labels whose rows are owned by ``manage.py seed``."""
    return tuple(
        sorted(label for label, policy in POLICIES.items() if policy.seeded)
    )
