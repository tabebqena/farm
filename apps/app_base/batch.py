"""Shared ``origin`` choice for rows written automatically alongside a parent.

A "batch" is one write event: every row a single action creates for the same
parent (an operation, or an adjustment for adjustment-written rows) shares a
sequential batch number (1, 2, 3, ...) scoped to that parent. ``origin``
records how the row was written:

* ``AUTO`` — the row was created by the same action that created its parent
  (an operation's issuance/payment transactions, its invoice items, expense
  lines and movements; an adjustment's transactions and lines);
* ``MANUAL`` — the row was created by a later action (repayments, deferred
  movements, later payments, reversals, ...).

Both values are assigned by the creating code (or defaulted in
``full_clean()``), never typed by users, so they are deterministic across a
replay and match the journal-based backfill of existing rows.
"""

from django.db import models
from django.utils.translation import gettext_lazy as _


class Origin(models.TextChoices):
    """How a row was written relative to its parent record."""

    AUTO = "AUTO", _("automatic — same action as the parent")
    MANUAL = "MANUAL", _("manual — a later action")
