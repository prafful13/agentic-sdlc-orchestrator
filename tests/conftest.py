"""Shared offline test fixtures (in-memory SQLite, fake GitHub, fake Notifier, fake LLM)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agentic_sdlc.audit import AuditLogger
from agentic_sdlc.config import (
    AgentConfig,
    AuditConfig,
    DatabaseConfig,
    GitHubConfig,
    NotificationsConfig,
    OrchestratorConfig,
    OrchestratorMetaConfig,
    RepoConfig,
)
from agentic_sdlc.db import Database


@dataclass
class FakeUsage:
    input_tokens: int = 500
    output_tokens: int = 200


@dataclass
class FakeTextBlock:
    text: str
    type: str = "text"


@dataclass
class FakeToolUseBlock:
    id: str
    name: str
    input: dict[str, Any]
    type: str = "tool_use"


@dataclass
class FakeLLMResponse:
    content: list[Any]
    stop_reason: str = "tool_use"
    usage: FakeUsage = field(default_factory=FakeUsage)


class FakeLLMClient:
    """Deterministic queued fake for anthropic.AsyncAnthropic."""

    def __init__(self, responses: list[FakeLLMResponse] | None = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    async def create(self, **kwargs: Any) -> FakeLLMResponse:
        self.calls.append(kwargs)
        if not self._responses:
            return FakeLLMResponse(content=[FakeTextBlock("Done")], stop_reason="end_turn")
        return self._responses.pop(0)


class FakeGitHubClient:
    """In-memory GitHub REST client for deterministic offline workflow tests."""

    def __init__(self) -> None:
        self.issues: dict[str, list[dict[str, Any]]] = {}
        self.prs: dict[tuple[str, int], dict[str, Any]] = {}
        self.checks: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.comments: list[tuple[str, int, str]] = []
        self.closed_issues: list[tuple[str, int]] = []
        self.merged_prs: list[tuple[str, int]] = []
        self._next_pr = 100

    async def list_issues(
        self, repo: str, labels: list[str] | None = None, state: str = "open"
    ) -> list[dict[str, Any]]:
        return list(self.issues.get(repo, []))

    async def get_issue(self, repo: str, number: int) -> dict[str, Any]:
        for issue in self.issues.get(repo, []):
            if issue["number"] == number:
                return issue
        raise KeyError(f"Issue {repo}#{number} not found")

    async def add_comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        self.comments.append((repo, number, body))
        return {"body": body}

    async def close_issue(self, repo: str, number: int) -> None:
        self.closed_issues.append((repo, number))

    async def create_pr(
        self, repo: str, title: str, body: str, head: str, base: str = "main"
    ) -> dict[str, Any]:
        self._next_pr += 1
        pr_num = self._next_pr
        pr = {
            "number": pr_num,
            "title": title,
            "body": body,
            "head": {"ref": head, "sha": f"sha-{pr_num}"},
            "base": {"ref": base},
            "state": "open",
            "merged": False,
            "html_url": f"https://github.com/example-org/{repo}/pull/{pr_num}",
        }
        self.prs[(repo, pr_num)] = pr
        return pr

    async def get_pr(self, repo: str, pr_number: int) -> dict[str, Any]:
        return self.prs[(repo, pr_number)]

    async def merge_pr(
        self, repo: str, pr_number: int, merge_method: str = "squash"
    ) -> dict[str, Any]:
        self.merged_prs.append((repo, pr_number))
        pr = self.prs[(repo, pr_number)]
        pr["state"] = "closed"
        pr["merged"] = True
        return {"merged": True}

    async def get_pr_checks(self, repo: str, ref: str) -> list[dict[str, Any]]:
        return list(self.checks.get((repo, ref), []))


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, title: str, message: str, **kwargs: Any) -> bool:
        self.sent.append({"title": title, "message": message, **kwargs})
        return True

    async def decision_request(
        self, title: str, summary: str, decision_id: int, dashboard_url: str
    ) -> bool:
        self.sent.append(
            {
                "type": "decision",
                "title": title,
                "summary": summary,
                "decision_id": decision_id,
                "dashboard_url": dashboard_url,
            }
        )
        return True


@pytest.fixture()
def temp_repos(tmp_path: Path) -> tuple[Path, Path]:
    std_repo = tmp_path / "example-service"
    risk_repo = tmp_path / "example-payments-api"
    std_repo.mkdir()
    risk_repo.mkdir()
    (std_repo / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (risk_repo / "src" / "billing").mkdir(parents=True)
    (risk_repo / "src" / "billing" / "charge.py").write_text("RATE = 1.0\n", encoding="utf-8")
    return std_repo, risk_repo


@pytest.fixture()
def sample_config(temp_repos: tuple[Path, Path]) -> OrchestratorConfig:
    std_repo, risk_repo = temp_repos
    return OrchestratorConfig(
        orchestrator=OrchestratorMetaConfig(
            github_owner="example-org",
            git_author_name="test-bot",
            git_author_email="bot@example.com",
            max_retries=3,
        ),
        repos=[
            RepoConfig(
                name="example-service",
                mount=str(std_repo),
                high_risk=False,
                critical_paths=["src/auth/"],
            ),
            RepoConfig(
                name="example-payments-api",
                mount=str(risk_repo),
                high_risk=True,
                critical_paths=["src/billing/"],
            ),
        ],
        agents={
            "dev": AgentConfig(
                model="claude-sonnet-4-6",
                budget_usd_per_day=10.0,
                budget_fallback_threshold=0.80,
                budget_model_fallback="claude-haiku-4-5-20251001",
                max_concurrent_tasks=2,
                min_budget_pct_remaining=0.15,
            )
        },
        github=GitHubConfig(),
        notifications=NotificationsConfig(enabled=False),
        database=DatabaseConfig(default_url="sqlite:///:memory:"),
        audit=AuditConfig(hash_chain_enabled=True),
    )


@pytest.fixture()
def db() -> Database:
    database = Database("sqlite:///:memory:")
    database.init_schema()
    yield database
    database.dispose()


@pytest.fixture()
def audit_logger(db: Database) -> AuditLogger:
    return AuditLogger(db=db, hash_chain_enabled=True)


def ok_process(stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args="mock", returncode=0, stdout=stdout, stderr=stderr)
