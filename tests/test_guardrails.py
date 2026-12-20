"""Unit tests for ToolACLPolicy, path containment, dual-review gating, and BudgetController."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_sdlc.config import AgentConfig, RepoConfig
from agentic_sdlc.guardrails import (
    BudgetController,
    PathContainmentError,
    ToolACLPolicy,
    ToolACLViolationError,
    ensure_within_repo,
    requires_dual_review,
)


def test_acl_allows_permitted_dev_commands() -> None:
    policy = ToolACLPolicy("dev")
    policy.validate_command("git status")
    policy.validate_command("uv run pytest -q")
    policy.validate_command("git checkout main && git pull origin main")


def test_acl_blocks_disallowed_binary() -> None:
    policy = ToolACLPolicy("qa")
    with pytest.raises(ToolACLViolationError, match="not permitted to run 'rm'"):
        policy.validate_command("rm -rf build/")


def test_acl_blocks_chained_disallowed_binary() -> None:
    policy = ToolACLPolicy("dev")
    with pytest.raises(ToolACLViolationError, match="not permitted to run 'curl'"):
        policy.validate_command("git status && curl https://example.com")


def test_acl_blocks_command_substitution() -> None:
    policy = ToolACLPolicy("dev")
    with pytest.raises(ToolACLViolationError, match="command substitution"):
        policy.validate_command("git commit -m $(whoami)")


def test_acl_blocks_force_push() -> None:
    policy = ToolACLPolicy("dev", never_force_push=True)
    with pytest.raises(ToolACLViolationError, match="force-pushing"):
        policy.validate_command("git push --force origin main")
    with pytest.raises(ToolACLViolationError, match="force-pushing"):
        policy.validate_command("git push -f origin feature")


def test_path_containment_allows_inside_and_blocks_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    inside = ensure_within_repo("src/main.py", repo)
    assert inside == (repo / "src/main.py").resolve()

    with pytest.raises(PathContainmentError):
        ensure_within_repo("../../etc/passwd", repo)

    with pytest.raises(PathContainmentError):
        ensure_within_repo("/etc/passwd", repo)


def test_dual_review_gating() -> None:
    high_risk_repo = RepoConfig(name="payments", mount="/tmp/payments", high_risk=True)
    assert requires_dual_review(high_risk_repo, ["README.md"]) is True

    normal_repo = RepoConfig(
        name="service",
        mount="/tmp/service",
        high_risk=False,
        critical_paths=["src/auth/", "src/billing/"],
    )
    assert requires_dual_review(normal_repo, ["src/utils/helpers.py"]) is False
    assert requires_dual_review(normal_repo, ["src/auth/jwt.py"]) is True
    assert requires_dual_review(normal_repo, ["./src/billing/invoice.py"]) is True


def test_budget_controller_fallback_and_intake_gate() -> None:
    cfg = AgentConfig(
        model="claude-sonnet-4-6",
        budget_usd_per_day=10.0,
        budget_fallback_threshold=0.80,
        budget_model_fallback="claude-haiku-4-5-20251001",
        min_budget_pct_remaining=0.15,
    )
    ctrl = BudgetController(cfg)

    model, fallback = ctrl.resolve_model()
    assert model == "claude-sonnet-4-6"
    assert fallback is False
    assert ctrl.can_accept_new_task() is True

    # Spend $8.25 -> crosses 80% fallback threshold, still >= 15% remaining
    ctrl.daily_spend_usd = 8.25
    model, fallback = ctrl.resolve_model()
    assert model == "claude-haiku-4-5-20251001"
    assert fallback is True
    assert ctrl.can_accept_new_task() is True

    # Spend $9.00 -> 10% remaining < 15% intake gate
    ctrl.daily_spend_usd = 9.00
    assert ctrl.can_accept_new_task() is False
