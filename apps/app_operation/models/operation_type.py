"""Canonical operation-type enumeration.

Defines :class:`OperationType`, a ``TextChoices`` catalog of every operation the
farm can record (cash injection/withdrawal, project funding/refund, internal
transfer, loan, purchase, sale, expense, birth, death, consumption, capital
valuation and corrections).
"""

from django.db import models


class OperationType(models.TextChoices):
    """Canonical catalog of every recordable farm operation."""

    CASH_INJECTION = "CASH_INJECTION", "Cash Injection"
    CASH_WITHDRAWAL = "CASH_WITHDRAWAL", "Cash Withdrawal"
    PROJECT_FUNDING = "PROJECT_FUNDING", "Project Funding"
    PROJECT_REFUND = "PROJECT_REFUND", "Project Refund"
    INTERNAL_TRANSFER = "INTERNAL_TRANSFER", "Internal Transfer"
    LOAN = "LOAN", "Loan"
    PURCHASE = "PURCHASE", "Purchase"
    SALE = "SALE", "Sale"
    EXPENSE = "EXPENSE", "EXPENSE"
    CAPITAL_GAIN = "CAPITAL_GAIN", "CAPITAL_GAIN"
    CAPITAL_LOSS = "CAPITAL_LOSS", "CAPITAL_LOSS"
    WORKER_ADVANCE = "WORKER_ADVANCE", "WORKER_ADVANCE"
    CORRECTION_CREDIT = "CORRECTION_CREDIT", "Correction Credit"
    CORRECTION_DEBIT = "CORRECTION_DEBIT", "Correction Debit"
    BIRTH = "BIRTH", "Birth"
    DEATH = "DEATH", "Death"
    CONSUMPTION = "CONSUMPTION", "Consumption"
    STOCK_TRANSFER = "STOCK_TRANSFER", "Stock Transfer"
