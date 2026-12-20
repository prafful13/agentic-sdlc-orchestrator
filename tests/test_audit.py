"""Tests for tamper-evident SHA-256 hash-chained audit logging."""

from __future__ import annotations

from agentic_sdlc.audit import GENESIS_HASH, AuditLogger
from agentic_sdlc.db import Database
from agentic_sdlc.models import AuditLog


def test_audit_chain_links_entries_and_verifies(db: Database, audit_logger: AuditLogger) -> None:
    first = audit_logger.record("dev", "task_start", "Started issue #1", repo="example-service")
    second = audit_logger.record(
        "dev", "pr_opened", "Opened PR #101", detail={"pr": 101}, repo="example-service", task_id=1
    )

    assert first.prev_hash == GENESIS_HASH
    assert second.prev_hash == first.this_hash
    assert first.this_hash != second.this_hash

    ok, broken_id = audit_logger.verify_chain()
    assert ok is True
    assert broken_id is None


def test_audit_chain_detects_tampering(db: Database, audit_logger: AuditLogger) -> None:
    audit_logger.record("dev", "task_start", "Started issue #1", repo="example-service")
    second = audit_logger.record("dev", "file_write", "Modified app.py", repo="example-service")
    audit_logger.record("dev", "pr_opened", "Opened PR #101", repo="example-service")

    # Tamper with the second row directly in the database
    with db.session() as sess:
        row = sess.get(AuditLog, second.id)
        assert row is not None
        row.summary = "Tampered summary"

    ok, broken_id = audit_logger.verify_chain()
    assert ok is False
    assert broken_id == second.id
