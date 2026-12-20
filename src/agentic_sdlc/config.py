"""Typed configuration models and YAML loader."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class OrchestratorMetaConfig(BaseModel):
    service_name: str = "agentic-sdlc-orchestrator"
    github_owner: str
    git_author_name: str = "sdlc-agent-bot"
    git_author_email: str = "sdlc-bot@example.com"
    branch_prefix: str = "agent"
    max_retries: int = Field(default=3, ge=1)
    stuck_task_timeout_minutes: int = Field(default=60, ge=5)
    dashboard_url: str = "http://localhost:8080"


class RepoConfig(BaseModel):
    name: str
    mount: str
    high_risk: bool = False
    default_branch: str = "main"
    critical_paths: list[str] = Field(default_factory=list)


class AgentConfig(BaseModel):
    model: str = "claude-sonnet-4-6"
    poll_interval_seconds: int = Field(default=120, ge=1)
    task_classes: list[str] = Field(default_factory=lambda: ["bug_fix", "feature"])
    autonomous: list[str] = Field(default_factory=lambda: ["bug_fix"])
    validated: list[str] = Field(default_factory=lambda: ["feature"])
    budget_usd_per_day: float = Field(default=10.0, gt=0)
    budget_fallback_threshold: float = Field(default=0.80, gt=0, le=1.0)
    budget_model_fallback: str = "claude-haiku-4-5-20251001"
    max_concurrent_tasks: int = Field(default=2, ge=1)
    min_budget_pct_remaining: float = Field(default=0.15, ge=0.0, lt=1.0)


class GitHubLabelsConfig(BaseModel):
    owned: str = "agent-ready"
    priority_p0: str = "priority-p0"
    priority_p1: str = "priority-p1"
    priority_p2: str = "priority-p2"
    feature: str = "enhancement"
    bug: str = "bug"
    security: str = "security"


class GitHubPRConfig(BaseModel):
    auto_merge: bool = True
    require_passing_checks: bool = True
    never_force_push: bool = True
    dual_review_on_high_risk: bool = True


class GitHubConfig(BaseModel):
    labels: GitHubLabelsConfig = Field(default_factory=GitHubLabelsConfig)
    pr: GitHubPRConfig = Field(default_factory=GitHubPRConfig)


class NotificationsConfig(BaseModel):
    enabled: bool = False
    ntfy_url: str = "http://localhost:8085"
    ntfy_topic: str = "sdlc-orchestrator-alerts"


class DatabaseConfig(BaseModel):
    url_env: str = "DATABASE_URL"
    default_url: str = "sqlite:///sdlc_orchestrator.db"

    def resolve_url(self) -> str:
        return os.environ.get(self.url_env) or self.default_url


class AuditConfig(BaseModel):
    webhook_url: str = ""
    hash_chain_enabled: bool = True


class OrchestratorConfig(BaseModel):
    orchestrator: OrchestratorMetaConfig
    repos: list[RepoConfig] = Field(default_factory=list)
    agents: dict[str, AgentConfig] = Field(default_factory=dict)
    github: GitHubConfig = Field(default_factory=GitHubConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)

    def repo_map(self) -> dict[str, RepoConfig]:
        return {r.name: r for r in self.repos}


def load_config(path: str | Path | None = None) -> OrchestratorConfig:
    """Load and validate orchestrator configuration from YAML."""
    resolved = Path(path or os.environ.get("SDLC_CONFIG", "config.yaml"))
    if not resolved.exists():
        raise FileNotFoundError(
            f"Configuration file not found: {resolved}. "
            "Copy config.example.yaml to config.yaml or set SDLC_CONFIG."
        )
    with resolved.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return OrchestratorConfig.model_validate(raw)
