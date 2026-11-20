"""Audit-driven export/replay engine.

This package turns the provenance journal (:mod:`apps.app_audit`) into a
portable JSON *bundle* and replays that bundle into a fresh database through
the real HTTP stack, so derived rows (ledger transactions, financial periods,
inventory movements) are recomputed by current code instead of trusted from a
dump.

The dependency direction is one-way: ``app_replay`` imports ``app_audit``;
``app_audit`` must never import ``app_replay``.
"""
