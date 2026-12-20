"""Tamper-evident SHA-256 hash-chained audit logger."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import httpx

from agentic_sdlc.db import Database
from agentic_sdlc.models import AuditLog

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64


def compute_entry_hash(
    prev_hash: str,
    agent: str,
    action_type: str,
    summary: str,
    repo: str | None,
    task_id: int | None,
    detail_json: dict[str, Any],
) -> str:
    """Compute deterministic SHA-256 hash linking an audit record to prev_hash."""
    canonical = json.dumps(
        {
            "prev_hash": prev_hash,
            "agent": agent,
            "action_type": action_type,
            "summary": summary,
            "repo": repo,
            "task_id": task_id,
            "detail_json": detail_json,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditLogger:
    """Writes hash-chained audit rows to the database and optionally forwards to a webhook."""

    def __init__(
        self,
        db: Database,
        webhook_url: str = "",
        hash_chain_enabled: bool = True,
    ) -> None:
        self._db = db
        self._webhook_url = webhook_url.strip()
        self._hash_chain_enabled = hash_chain_enabled

    def record(
        self,
        agent: str,
        action_type: str,
        summary: str,
        detail: dict[str, Any] | None = None,
        repo: str | None = None,
        task_id: int | None = None,
    ) -> AuditLog:
        detail_payload = detail or {}
        with self._db.session() as sess:
            prev_hash = GENESIS_HASH
            if self._hash_chain_enabled:
                last = sess.query(AuditLog).order_by(AuditLog.id.desc()).first()
                if last is not None:
                    prev_hash = last.this_hash
                this_hash = compute_entry_hash(
                    prev_hash=prev_hash,
                    agent=agent,
                    action_type=action_type,
                    summary=summary,
                    repo=repo,
                    task_id=task_id,
                    detail_json=detail_payload,
                )
            else:
                this_hash = GENESIS_HASH

            entry = AuditLog(
                agent=agent,
                repo=repo,
                task_id=task_id,
                action_type=action_type,
                summary=summary[:500],
                detail_json=detail_payload,
                prev_hash=prev_hash,
                this_hash=this_hash,
            )
            sess.add(entry)
            sess.flush()

        if self._webhook_url:
            self._forward_webhook(entry)

        return entry

    def _forward_webhook(self, entry: AuditLog) -> None:
        payload = {
            "agent": entry.agent,
            "repo": entry.repo,
            "task_id": entry.task_id,
            "action_type": entry.action_type,
            "summary": entry.summary,
            "detail_json": entry.detail_json or {},
            "prev_hash": entry.prev_hash,
            "this_hash": entry.this_hash,
        }
        try:
            httpx.post(f"{self._webhook_url.rstrip('/')}/audit", json=payload, timeout=5.0)
        except Exception:
            logger.debug("Audit webhook unreachable; entry persisted locally.")

    def verify_chain(self) -> tuple[bool, int | None]:
        """Verify integrity of the entire audit log chain.

        Returns (True, None) if intact, or (False, broken_entry_id) on mismatch.
        """
        with self._db.session() as sess:
            rows = sess.query(AuditLog).order_by(AuditLog.id.asc()).all()

        expected_prev = GENESIS_HASH
        for row in rows:
            if row.prev_hash != expected_prev:
                return False, row.id
            recomputed = compute_entry_hash(
                prev_hash=row.prev_hash,
                agent=row.agent,
                action_type=row.action_type,
                summary=row.summary,
                repo=row.repo,
                task_id=row.task_id,
                detail_json=row.detail_json or {},
            )
            if row.this_hash != recomputed:
                return False, row.id
            expected_prev = row.this_hash
        return True, None
