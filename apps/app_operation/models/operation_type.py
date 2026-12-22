"""Canonical operation-type enumeration.

Defines :class:`OperationType`, a ``TextChoices`` catalog of every operation the
farm can record (cash injection/withdrawal, project funding/refund, internal
transfer, loan, purchase, sale, expense, birth, death, consumption, capital
valuation and corrections).
"""

from django.db import models
from django.utils.translation import gettext_lazy as _


class OperationType(models.TextChoices):
    """Canonical catalog of every recordable farm operation."""

    CASH_INJECTION = "CASH_INJECTION", _("Cash Injection")
    CASH_WITHDRAWAL = "CASH_WITHDRAWAL", _("Cash Withdrawal")
    PROJECT_FUNDING = "PROJECT_FUNDING", _("Project Funding")
    PROJECT_REFUND = "PROJECT_REFUND", _("Project Refund")
    INTERNAL_TRANSFER = "INTERNAL_TRANSFER", _("Internal Transfer")
    LOAN = "LOAN", _("Loan")
    LOAN_REPAYMENT = "LOAN_REPAYMENT", _("Loan Repayment")
    PURCHASE = "PURCHASE", _("Purchase")
    SALE = "SALE", _("Sale")
    EXPENSE = "EXPENSE", _("Expense")
    CAPITAL_GAIN = "CAPITAL_GAIN", _("Capital Gain")
    CAPITAL_LOSS = "CAPITAL_LOSS", _("Capital Loss")
    WORKER_ADVANCE = "WORKER_ADVANCE", _("Worker Advance")
    WORKER_ADVANCE_REPAYMENT = (
        "WORKER_ADVANCE_REPAYMENT",
        _("Worker Advance Repayment"),
    )
    CORRECTION_CREDIT = "CORRECTION_CREDIT", _("Correction Credit")
    CORRECTION_DEBIT = "CORRECTION_DEBIT", _("Correction Debit")
    BIRTH = "BIRTH", _("Birth")
    DEATH = "DEATH", _("Death")
    CONSUMPTION = "CONSUMPTION", _("Consumption")
    STOCK_TRANSFER = "STOCK_TRANSFER", _("Stock Transfer")
