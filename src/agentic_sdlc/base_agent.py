"""Base agent: ACL shell proxy, memory, budget control, LLM calls, and audit logging."""

from __future__ import annotations

import logging
import os
import subprocess
from datetime import UTC, datetime
from typing import Any

import anthropic
from sqlalchemy import and_

from agentic_sdlc.audit import AuditLogger
from agentic_sdlc.config import AgentConfig, OrchestratorConfig
from agentic_sdlc.db import Database
from agentic_sdlc.guardrails import BudgetController, ToolACLPolicy
from agentic_sdlc.models import AgentMemory, ApiCostLog

logger = logging.getLogger(__name__)


class BaseAgent:
    """Shared foundation for all specialized SDLC agents."""

    def __init__(
        self,
        role: str,
        config: OrchestratorConfig,
        db: Database,
        audit: AuditLogger | None = None,
        llm_client: Any | None = None,
    ) -> None:
        if role not in config.agents:
            raise ValueError(f"Agent role '{role}' not defined in configuration.")
        self.role = role
        self.config = config
        self.agent_cfg: AgentConfig = config.agents[role]
        self.db = db
        self.audit = audit or AuditLogger(
            db=db,
            webhook_url=config.audit.webhook_url,
            hash_chain_enabled=config.audit.hash_chain_enabled,
        )
        self.acl = ToolACLPolicy(
            role=role,
            never_force_push=config.github.pr.never_force_push,
        )
        self.budget = BudgetController(self.agent_cfg)
        self._llm_client = llm_client

    def _get_llm_client(self) -> Any:
        if self._llm_client is not None:
            return self._llm_client
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY environment variable is required.")
        self._llm_client = anthropic.AsyncAnthropic(api_key=api_key)
        return self._llm_client

    # ── Guardrailed Shell Execution ───────────────────────────────────────────

    def run_shell(
        self,
        command: str,
        cwd: str | None = None,
        capture: bool = True,
        timeout: int = 120,
    ) -> subprocess.CompletedProcess[str]:
        self.acl.validate_command(command)
        self.audit.record(
            agent=self.role,
            action_type="bash_exec",
            summary=command[:200],
            detail={"command": command, "cwd": cwd},
        )
        return subprocess.run(
            command,
            shell=True,
            cwd=cwd,
            capture_output=capture,
            text=True,
            timeout=timeout,
        )

    # ── Agent Memory ──────────────────────────────────────────────────────────

    def load_memory(self, repo: str, limit: int = 50) -> str:
        with self.db.session() as sess:
            rows = (
                sess.query(AgentMemory)
                .filter(and_(AgentMemory.agent == self.role, AgentMemory.repo == repo))
                .order_by(AgentMemory.updated_at.desc())
                .limit(limit)
                .all()
            )
        if not rows:
            return ""
        return "\n".join(f"- **{r.key}**: {r.value}" for r in rows)

    def save_memory(self, repo: str, key: str, value: str) -> None:
        with self.db.session() as sess:
            existing = (
                sess.query(AgentMemory)
                .filter(
                    and_(
                        AgentMemory.agent == self.role,
                        AgentMemory.repo == repo,
                        AgentMemory.key == key,
                    )
                )
                .first()
            )
            if existing is not None:
                existing.value = value
                existing.updated_at = datetime.now(UTC)
            else:
                sess.add(AgentMemory(agent=self.role, repo=repo, key=key, value=value))

    # ── LLM Invocation + Cost Tracking ────────────────────────────────────────

    async def call_llm(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        repo: str | None = None,
        task_id: int | None = None,
    ) -> Any:
        model, fallback_triggered = self.budget.resolve_model()
        if fallback_triggered:
            logger.info("[%s] Budget threshold reached — using fallback model %s", self.role, model)

        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": 8192,
            "system": system,
            "messages": messages,
        }
        if tools:
            kwargs["tools"] = tools

        client = self._get_llm_client()
        response = await client.messages.create(**kwargs)

        input_tokens = getattr(response.usage, "input_tokens", 0)
        output_tokens = getattr(response.usage, "output_tokens", 0)
        cost = self.budget.record_usage(model, input_tokens, output_tokens)

        with self.db.session() as sess:
            sess.add(
                ApiCostLog(
                    agent=self.role,
                    repo=repo,
                    task_id=task_id,
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost,
                    budget_triggered_fallback=fallback_triggered,
                )
            )

        self.audit.record(
            agent=self.role,
            action_type="api_call",
            summary=f"LLM {model} — {input_tokens}in/{output_tokens}out (${cost:.4f})",
            repo=repo,
            task_id=task_id,
        )
        return response

    def heartbeat(self, status: str = "idle", detail: dict[str, Any] | None = None) -> None:
        self.audit.record(
            agent=self.role,
            action_type="heartbeat",
            summary=f"{self.role} agent {status}",
            detail=detail or {"status": status},
        )
