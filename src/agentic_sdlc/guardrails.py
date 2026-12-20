"""Runtime guardrails: shell ACL, path containment, dual-review gating, and budget control."""

from __future__ import annotations

import re
import shlex
from datetime import UTC, datetime
from pathlib import Path

from agentic_sdlc.config import AgentConfig, RepoConfig

# Token cost per million tokens (USD)
MODEL_COSTS_PER_MILLION: dict[str, dict[str, float]] = {
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00},
    "claude-opus-4-8": {"input": 15.00, "output": 75.00},
    "claude-haiku-4-5-20251001": {"input": 0.25, "output": 1.25},
}

DEFAULT_TOOL_ACLS: dict[str, set[str]] = {
    "dev": {
        "git",
        "gh",
        "uv",
        "python3",
        "pytest",
        "ruff",
        "find",
        "grep",
        "ls",
        "cat",
        "diff",
        "mkdir",
        "cp",
        "mv",
        "rm",
        "touch",
        "head",
        "tail",
        "wc",
        "sort",
        "uniq",
    },
    "qa": {
        "git",
        "uv",
        "python3",
        "pytest",
        "ruff",
        "find",
        "grep",
        "ls",
        "cat",
        "diff",
        "head",
        "tail",
    },
    "security": {
        "bandit",
        "semgrep",
        "trivy",
        "trufflehog",
        "checkov",
        "find",
        "grep",
        "ls",
        "cat",
        "git",
    },
    "ip_guard": {"pip-licenses", "find", "grep", "ls", "cat", "git", "uv"},
    "devops": {"kubectl", "docker", "find", "grep", "ls", "curl"},
    "insight": {"git", "gh", "find", "grep", "ls", "cat", "uv"},
}

_SHELL_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")
_FORBIDDEN_SUBSHELL_RE = re.compile(r"(`|\$\()")
_FORCE_PUSH_RE = re.compile(r"\bgit\s+push\b.*(?:\s--force\b|\s-f\b|\s--force-with-lease\b)")
_DANGEROUS_RM_RE = re.compile(r"\brm\s+-[^\s]*r[^\s]*\s+/(?:\s|$)")


class ToolACLViolationError(Exception):
    """Raised when an agent attempts to execute a disallowed shell command."""


class PathContainmentError(Exception):
    """Raised when an agent attempts to read or write outside its allowed repository root."""


class ToolACLPolicy:
    """Enforces per-role shell binary allowlists and blocks unsafe git/shell patterns."""

    def __init__(
        self,
        role: str,
        acls: dict[str, set[str]] | None = None,
        never_force_push: bool = True,
    ) -> None:
        self.role = role
        self._allowed = set((acls or DEFAULT_TOOL_ACLS).get(role, set()))
        self.never_force_push = never_force_push

    @property
    def allowed_binaries(self) -> frozenset[str]:
        return frozenset(self._allowed)

    def validate_command(self, command: str) -> None:
        stripped = command.strip()
        if not stripped:
            raise ToolACLViolationError("Empty shell command is not permitted.")

        if _FORBIDDEN_SUBSHELL_RE.search(stripped):
            raise ToolACLViolationError(
                f"Agent '{self.role}' is not permitted to use command substitution."
            )

        if self.never_force_push and _FORCE_PUSH_RE.search(stripped):
            raise ToolACLViolationError(
                f"Agent '{self.role}' is prohibited from force-pushing (never_force_push=true)."
            )

        if _DANGEROUS_RM_RE.search(stripped):
            raise ToolACLViolationError(
                f"Agent '{self.role}' is prohibited from destructive root removal."
            )

        segments = [seg.strip() for seg in _SHELL_SPLIT_RE.split(stripped) if seg.strip()]
        for segment in segments:
            try:
                tokens = shlex.split(segment)
            except ValueError as exc:
                raise ToolACLViolationError(f"Unparseable shell command: {exc}") from exc
            if not tokens:
                continue
            binary = Path(tokens[0]).name
            if binary not in self._allowed:
                raise ToolACLViolationError(
                    f"Agent '{self.role}' is not permitted to run '{binary}'."
                )


def ensure_within_repo(target_path: str | Path, repo_mount: str | Path) -> Path:
    """Resolve target_path and verify it stays strictly within repo_mount."""
    root = Path(repo_mount).resolve()
    candidate = Path(target_path)
    resolved = (root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PathContainmentError(
            f"Path '{target_path}' resolves outside repository mount '{root}'."
        ) from exc
    return resolved


def requires_dual_review(repo_cfg: RepoConfig, changed_files: list[str] | None = None) -> bool:
    """Determine if a repository or modified file list requires mandatory human/dual review."""
    if repo_cfg.high_risk:
        return True
    if not changed_files or not repo_cfg.critical_paths:
        return False
    normalized_critical = [p.lstrip("./").rstrip("/") for p in repo_cfg.critical_paths]
    for file_path in changed_files:
        norm = file_path.lstrip("./")
        for prefix in normalized_critical:
            if norm == prefix or norm.startswith(f"{prefix}/"):
                return True
    return False


class BudgetController:
    """Tracks daily per-agent LLM spend, model fallback, and task intake gates."""

    def __init__(self, agent_cfg: AgentConfig) -> None:
        self.cfg = agent_cfg
        self.daily_spend_usd: float = 0.0
        self._reset_date: str = self._today()

    @staticmethod
    def _today() -> str:
        return datetime.now(UTC).date().isoformat()

    def _maybe_reset(self) -> None:
        today = self._today()
        if today != self._reset_date:
            self.daily_spend_usd = 0.0
            self._reset_date = today

    def remaining_budget_pct(self) -> float:
        self._maybe_reset()
        if self.cfg.budget_usd_per_day <= 0:
            return 0.0
        return max(0.0, 1.0 - (self.daily_spend_usd / self.cfg.budget_usd_per_day))

    def can_accept_new_task(self) -> bool:
        return self.remaining_budget_pct() >= self.cfg.min_budget_pct_remaining

    def resolve_model(self) -> tuple[str, bool]:
        """Return (model_name, fallback_triggered)."""
        self._maybe_reset()
        threshold = self.cfg.budget_usd_per_day * self.cfg.budget_fallback_threshold
        if self.daily_spend_usd >= threshold:
            return self.cfg.budget_model_fallback, self.cfg.budget_model_fallback != self.cfg.model
        return self.cfg.model, False

    def calculate_cost(self, model: str, input_tokens: int, output_tokens: int) -> float:
        rates = MODEL_COSTS_PER_MILLION.get(model, {"input": 0.0, "output": 0.0})
        return (input_tokens * rates["input"] + output_tokens * rates["output"]) / 1_000_000

    def record_usage(self, model: str, input_tokens: int, output_tokens: int) -> float:
        self._maybe_reset()
        cost = self.calculate_cost(model, input_tokens, output_tokens)
        self.daily_spend_usd += cost
        return cost
