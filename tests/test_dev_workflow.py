"""End-to-end offline workflow tests for DevAgent orchestration and guardrails."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from agentic_sdlc.audit import AuditLogger
from agentic_sdlc.config import OrchestratorConfig
from agentic_sdlc.db import Database
from agentic_sdlc.dev_agent import DevAgent
from agentic_sdlc.models import Decision, Task
from tests.conftest import (
    FakeGitHubClient,
    FakeLLMClient,
    FakeLLMResponse,
    FakeNotifier,
    FakeTextBlock,
    FakeToolUseBlock,
    ok_process,
)


def _issue(number: int, title: str, labels: list[str], body: str = "Fix me") -> dict:
    return {
        "number": number,
        "title": title,
        "body": body,
        "labels": [{"name": lbl} for lbl in labels],
        "html_url": f"https://github.com/example-org/example-service/issues/{number}",
    }


@pytest.mark.asyncio
async def test_autonomous_bug_fix_and_green_ci_automerge(
    sample_config: OrchestratorConfig,
    db: Database,
    audit_logger: AuditLogger,
    temp_repos: tuple[Path, Path],
) -> None:
    std_repo, _ = temp_repos
    gh = FakeGitHubClient()
    gh.issues["example-service"] = [
        _issue(10, "Fix addition bug", ["agent-ready", "bug", "priority-p1"])
    ]
    notifier = FakeNotifier()
    llm = FakeLLMClient(
        [
            FakeLLMResponse(
                content=[
                    FakeTextBlock("Updating app.py to add instead of subtract."),
                    FakeToolUseBlock(
                        id="call_1",
                        name="write_file",
                        input={"path": "app.py", "content": "def add(a, b):\n    return a + b\n"},
                    ),
                ]
            ),
            FakeLLMResponse(
                content=[
                    FakeToolUseBlock(
                        id="call_2",
                        name="task_done",
                        input={
                            "pr_title": "Fix add() arithmetic",
                            "pr_body": "Replaced subtraction with addition.",
                            "branch": "agent/10-fix-addition-bug",
                            "changed_files": ["app.py"],
                            "memory_updates": [{"key": "tests", "value": "use pytest"}],
                        },
                    )
                ]
            ),
        ]
    )

    agent = DevAgent(
        config=sample_config,
        db=db,
        github=gh,
        notifier=notifier,
        audit=audit_logger,
        llm_client=llm,
    )

    with patch("subprocess.run", return_value=ok_process()):
        picked = await agent.tick()

    assert picked == 1
    assert (std_repo / "app.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"
    assert "use pytest" in agent.load_memory("example-service")

    with db.session() as sess:
        task = sess.query(Task).one()
        assert task.status == "in_progress"
        assert task.priority == "P1"
        assert task.pr_number == 101
        assert task.requires_dual_review is False

    # Simulate passing CI checks on next tick -> PR auto-merged and issue closed
    gh.checks[("example-service", "sha-101")] = [{"status": "completed", "conclusion": "success"}]
    with patch("subprocess.run", return_value=ok_process()):
        await agent.reconcile_stale_tasks()

    assert ("example-service", 101) in gh.merged_prs
    assert ("example-service", 10) in gh.closed_issues
    with db.session() as sess:
        task = sess.query(Task).one()
        assert task.status == "completed"

    ok, _ = audit_logger.verify_chain()
    assert ok is True


@pytest.mark.asyncio
async def test_high_risk_repo_disables_automerge_for_dual_review(
    sample_config: OrchestratorConfig,
    db: Database,
    audit_logger: AuditLogger,
) -> None:
    gh = FakeGitHubClient()
    gh.issues["example-payments-api"] = [_issue(20, "Fix billing rounding", ["agent-ready", "bug"])]
    llm = FakeLLMClient(
        [
            FakeLLMResponse(
                content=[
                    FakeToolUseBlock(
                        id="call_1",
                        name="task_done",
                        input={
                            "pr_title": "Fix billing rounding",
                            "pr_body": "Use Decimal for currency math.",
                            "branch": "agent/20-fix-billing-rounding",
                            "changed_files": ["src/billing/charge.py"],
                        },
                    )
                ]
            )
        ]
    )
    agent = DevAgent(
        config=sample_config,
        db=db,
        github=gh,
        notifier=FakeNotifier(),
        audit=audit_logger,
        llm_client=llm,
    )

    with patch("subprocess.run", return_value=ok_process()):
        await agent.tick()

    gh.checks[("example-payments-api", "sha-101")] = [
        {"status": "completed", "conclusion": "success"}
    ]
    await agent.reconcile_stale_tasks()

    # Must NOT auto-merge because high_risk=True requires dual review
    assert gh.merged_prs == []
    assert "Dual Review Required" in gh.prs[("example-payments-api", 101)]["body"]


@pytest.mark.asyncio
async def test_feature_requires_human_decision_approval(
    sample_config: OrchestratorConfig,
    db: Database,
    audit_logger: AuditLogger,
) -> None:
    gh = FakeGitHubClient()
    gh.issues["example-service"] = [
        _issue(30, "Add export endpoint", ["agent-ready", "enhancement"])
    ]
    notifier = FakeNotifier()
    llm = FakeLLMClient(
        [
            FakeLLMResponse(
                content=[FakeTextBlock("Proposal: add CSV export endpoint. Scope: S, Risk: low.")],
                stop_reason="end_turn",
            ),
            FakeLLMResponse(
                content=[
                    FakeToolUseBlock(
                        id="call_impl",
                        name="task_done",
                        input={
                            "pr_title": "Add CSV export endpoint",
                            "pr_body": "Implemented CSV export.",
                            "branch": "agent/30-add-export-endpoint",
                        },
                    )
                ]
            ),
        ]
    )
    agent = DevAgent(
        config=sample_config,
        db=db,
        github=gh,
        notifier=notifier,
        audit=audit_logger,
        llm_client=llm,
    )

    # Tick 1: creates pending Decision, does NOT open PR
    picked = await agent.tick()
    assert picked == 1
    assert gh.prs == {}
    assert len(notifier.sent) == 1

    with db.session() as sess:
        decision = sess.query(Decision).one()
        assert decision.status == "pending"
        decision.status = "approved"

    # Tick 2: executes approved Decision and opens PR
    with patch("subprocess.run", return_value=ok_process()):
        picked_after_approval = await agent.tick()

    assert picked_after_approval == 1
    assert ("example-service", 101) in gh.prs


@pytest.mark.asyncio
async def test_retry_cap_blocks_repeatedly_failing_issue(
    sample_config: OrchestratorConfig,
    db: Database,
    audit_logger: AuditLogger,
) -> None:
    issue = _issue(40, "Flaky failure", ["agent-ready", "bug"])
    agent = DevAgent(
        config=sample_config,
        db=db,
        github=FakeGitHubClient(),
        notifier=FakeNotifier(),
        audit=audit_logger,
        llm_client=FakeLLMClient(),
    )

    # Initial attempt + 3 retries = allowed; 4th retry exceeds max_retries=3 -> blocked
    task_id = agent.create_or_retry_task("example-service", issue, "bug_fix")
    assert task_id is not None

    for expected_retry in (1, 2, 3):
        agent.update_task(task_id, "failed", failure_reason="test failure")
        retried_id = agent.create_or_retry_task("example-service", issue, "bug_fix")
        assert retried_id == task_id
        with db.session() as sess:
            t = sess.get(Task, task_id)
            assert t is not None and t.retry_count == expected_retry

    agent.update_task(task_id, "failed", failure_reason="final failure")
    blocked = agent.create_or_retry_task("example-service", issue, "bug_fix")
    assert blocked is None

    with db.session() as sess:
        t = sess.get(Task, task_id)
        assert t is not None and t.status == "blocked"


@pytest.mark.asyncio
async def test_rate_limit_and_budget_gate_prevent_new_intake(
    sample_config: OrchestratorConfig,
    db: Database,
    audit_logger: AuditLogger,
) -> None:
    gh = FakeGitHubClient()
    gh.issues["example-service"] = [_issue(50, "New bug", ["agent-ready", "bug"])]
    agent = DevAgent(
        config=sample_config,
        db=db,
        github=gh,
        notifier=FakeNotifier(),
        audit=audit_logger,
        llm_client=FakeLLMClient(),
    )

    # Exhaust budget below 15% remaining
    agent.budget.daily_spend_usd = 9.0
    assert await agent.tick() == 0

    # Restore budget, fill concurrency slots (max_concurrent_tasks=2)
    agent.budget.daily_spend_usd = 0.0
    with db.session() as sess:
        sess.add(
            Task(
                repo="example-service",
                title="Active 1",
                task_class="bug_fix",
                status="in_progress",
                assigned_agent="dev",
            )
        )
        sess.add(
            Task(
                repo="example-service",
                title="Active 2",
                task_class="bug_fix",
                status="in_progress",
                assigned_agent="dev",
            )
        )

    assert await agent.tick() == 0
