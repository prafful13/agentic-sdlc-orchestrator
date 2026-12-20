"""DevAgent: autonomous bug-fix loop, human-in-the-loop feature gate, and PR reconciler."""

from __future__ import annotations

import asyncio
import logging
import re
import shlex
import textwrap
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_

from agentic_sdlc.audit import AuditLogger
from agentic_sdlc.base_agent import BaseAgent
from agentic_sdlc.config import OrchestratorConfig, RepoConfig
from agentic_sdlc.db import Database
from agentic_sdlc.github_client import GitHubClient
from agentic_sdlc.guardrails import (
    PathContainmentError,
    ToolACLViolationError,
    ensure_within_repo,
    requires_dual_review,
)
from agentic_sdlc.models import Decision, Task
from agentic_sdlc.notifier import Notifier

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """\
You are the Dev Agent inside an autonomous SDLC orchestrator.
Your job is to write production-quality code that fixes bugs or implements approved features.

Rules:
- Follow repository coding standards and add deterministic unit tests for every change.
- Never force-push. All changes go through pull requests.
- Always run the test suite before calling task_done.
- If you are blocked or requirements are ambiguous, call task_done with
  pr_title="[BLOCKED] <reason>" and explain what you tried and what is unclear.
"""

_RECOVERY_TOKEN_THRESHOLD = 15_000
_MAX_RESULT_CHARS = 20_000
_MAX_TOOL_ROUNDS = 20

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "read_file",
        "description": "Read a file inside the repository mount.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write or overwrite a file inside the repository mount.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "run_shell",
        "description": "Run an ACL-permitted shell command inside the repository.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "cwd": {"type": "string"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "task_done",
        "description": "Complete the task and supply PR metadata.",
        "input_schema": {
            "type": "object",
            "properties": {
                "pr_title": {"type": "string"},
                "pr_body": {"type": "string"},
                "branch": {"type": "string"},
                "changed_files": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "memory_updates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "key": {"type": "string"},
                            "value": {"type": "string"},
                        },
                        "required": ["key", "value"],
                    },
                },
            },
            "required": ["pr_title", "pr_body", "branch"],
        },
    },
]


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower())[:40].strip("-")


class DevAgent(BaseAgent):
    """Orchestrates autonomous bug fixes, feature approval workflows, and PR reconciliation."""

    def __init__(
        self,
        config: OrchestratorConfig,
        db: Database,
        github: GitHubClient | None = None,
        notifier: Notifier | None = None,
        audit: AuditLogger | None = None,
        llm_client: Any | None = None,
    ) -> None:
        super().__init__(role="dev", config=config, db=db, audit=audit, llm_client=llm_client)
        self.github = github or GitHubClient(owner=config.orchestrator.github_owner)
        self.notifier = notifier or Notifier(config=config.notifications)
        self._repos = config.repo_map()

    # ── Run Loop ──────────────────────────────────────────────────────────────

    async def run(self) -> None:
        logger.info("DevAgent started")
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("DevAgent tick error")
            self.heartbeat()
            await asyncio.sleep(self.agent_cfg.poll_interval_seconds)

    async def tick(self) -> int:
        """Execute a single orchestration cycle. Returns count of newly started tasks/proposals."""
        await self.reconcile_stale_tasks()

        with self.db.session() as sess:
            in_progress_count = (
                sess.query(Task).filter_by(status="in_progress", assigned_agent=self.role).count()
            )

        max_concurrent = self.agent_cfg.max_concurrent_tasks
        if in_progress_count >= max_concurrent:
            logger.info("Rate limit reached (%d/%d in progress)", in_progress_count, max_concurrent)
            return 0

        if not self.budget.can_accept_new_task():
            logger.warning(
                "Budget gate active (%.0f%% remaining)",
                self.budget.remaining_budget_pct() * 100,
            )
            return 0

        tick_cap = max_concurrent - in_progress_count
        picked = 0

        # Phase 1: execute human-approved feature decisions
        with self.db.session() as sess:
            approved = (
                sess.query(Decision).filter_by(status="approved").order_by(Decision.id.asc()).all()
            )

        for decision in approved:
            if picked >= tick_cap:
                break
            issue_num = (decision.detail or {}).get("github_issue_number")
            if not issue_num:
                continue
            if self._has_active_or_terminal_task(decision.repo, int(issue_num)):
                continue
            await self.execute_approved_feature(decision.id)
            picked += 1

        # Phase 2: poll configured repositories for owned issues
        owned_label = self.config.github.labels.owned
        for repo_name, repo_cfg in self._repos.items():
            if picked >= tick_cap:
                break
            issues = await self.github.list_issues(repo_name, labels=[owned_label])
            for issue in issues:
                if picked >= tick_cap:
                    break
                if self.task_exists(repo_name, issue["number"]):
                    continue
                labels = [lbl["name"] for lbl in issue.get("labels", [])]
                task_class = self.classify_issue(labels)
                if task_class == "bug_fix":
                    await self.handle_bug_fix(repo_name, repo_cfg, issue)
                    picked += 1
                elif task_class == "feature":
                    await self.handle_feature_proposal(repo_name, issue)
                    picked += 1

        return picked

    # ── PR & Stale Task Reconciliation ────────────────────────────────────────

    async def reconcile_stale_tasks(self) -> None:
        auto_merge = self.config.github.pr.auto_merge
        require_checks = self.config.github.pr.require_passing_checks
        dual_review_enabled = self.config.github.pr.dual_review_on_high_risk
        stuck_delta = timedelta(minutes=self.config.orchestrator.stuck_task_timeout_minutes)
        now = datetime.now(UTC)

        with self.db.session() as sess:
            tasks = sess.query(Task).filter_by(status="in_progress", assigned_agent=self.role).all()
            for task in tasks:
                if task.pr_number:
                    pr = await self.github.get_pr(task.repo, task.pr_number)
                    pr_state = pr.get("state", "open")
                    merged = bool(
                        pr.get("merged") or (pr_state == "closed" and pr.get("merged_at"))
                    )

                    if merged:
                        task.status = "completed"
                        task.completed_at = now
                        task.updated_at = now
                        self.audit.record(
                            self.role,
                            "task_completed",
                            f"PR #{task.pr_number} merged",
                            repo=task.repo,
                            task_id=task.id,
                        )
                        if task.github_issue_number:
                            await self.github.close_issue(task.repo, task.github_issue_number)
                    elif pr_state == "closed":
                        task.status = "failed"
                        task.failure_reason = f"PR #{task.pr_number} closed without merge."
                        task.updated_at = now
                        self.audit.record(
                            self.role,
                            "task_failed",
                            f"PR #{task.pr_number} closed without merge",
                            repo=task.repo,
                            task_id=task.id,
                        )
                    elif auto_merge and not (dual_review_enabled and task.requires_dual_review):
                        head_sha = pr.get("head", {}).get("sha", "")
                        if not head_sha:
                            continue
                        checks = await self.github.get_pr_checks(task.repo, head_sha)
                        has_pending = any(
                            c.get("status") in {"queued", "in_progress"} for c in checks
                        )
                        has_failed = any(
                            c.get("conclusion")
                            in {"failure", "timed_out", "cancelled", "action_required"}
                            for c in checks
                        )
                        if require_checks and has_failed:
                            task.status = "blocked"
                            task.failure_reason = f"PR #{task.pr_number} CI checks failed."
                            task.updated_at = now
                            self.audit.record(
                                self.role,
                                "task_blocked",
                                f"PR #{task.pr_number} CI checks failed",
                                repo=task.repo,
                                task_id=task.id,
                            )
                        elif not has_pending and not has_failed:
                            await self.github.merge_pr(task.repo, task.pr_number)
                            task.status = "completed"
                            task.completed_at = now
                            task.updated_at = now
                            self.audit.record(
                                self.role,
                                "pr_merged",
                                f"PR #{task.pr_number} auto-merged",
                                repo=task.repo,
                                task_id=task.id,
                            )
                            if task.github_issue_number:
                                await self.github.close_issue(task.repo, task.github_issue_number)
                elif task.started_at is not None:
                    started = (
                        task.started_at
                        if task.started_at.tzinfo is not None
                        else task.started_at.replace(tzinfo=UTC)
                    )
                    if now - started > stuck_delta:
                        task.status = "failed"
                        task.failure_reason = "Task timed out without opening a PR."
                        task.updated_at = now
                        self.audit.record(
                            self.role,
                            "task_timeout",
                            f"Task #{task.id} timed out after {stuck_delta}",
                            repo=task.repo,
                            task_id=task.id,
                        )

    # ── Task & Decision State Helpers ─────────────────────────────────────────

    def _has_active_or_terminal_task(self, repo: str, issue_number: int) -> bool:
        with self.db.session() as sess:
            existing = (
                sess.query(Task)
                .filter(
                    and_(
                        Task.repo == repo,
                        Task.github_issue_number == issue_number,
                        Task.status.in_({"in_progress", "completed", "blocked", "failed"}),
                    )
                )
                .first()
            )
            return existing is not None

    def task_exists(self, repo: str, issue_number: int) -> bool:
        skip_task_statuses = {"in_progress", "completed", "blocked"}
        skip_decision_statuses = {"pending", "approved"}
        with self.db.session() as sess:
            blocking = (
                sess.query(Task)
                .filter(
                    and_(
                        Task.repo == repo,
                        Task.github_issue_number == issue_number,
                        Task.status.in_(skip_task_statuses),
                    )
                )
                .first()
            )
            if blocking is not None:
                return True
            decisions = (
                sess.query(Decision)
                .filter(
                    and_(
                        Decision.repo == repo,
                        Decision.status.in_(skip_decision_statuses),
                    )
                )
                .all()
            )
            return any(
                str((d.detail or {}).get("github_issue_number")) == str(issue_number)
                for d in decisions
            )

    def create_or_retry_task(
        self, repo: str, issue: dict[str, Any], task_class: str, high_risk: bool = False
    ) -> int | None:
        max_retries = self.config.orchestrator.max_retries
        now = datetime.now(UTC)
        with self.db.session() as sess:
            existing = (
                sess.query(Task)
                .filter(
                    and_(
                        Task.repo == repo,
                        Task.github_issue_number == issue["number"],
                        Task.status == "failed",
                    )
                )
                .order_by(Task.id.desc())
                .first()
            )
            if existing is not None:
                next_retry = (existing.retry_count or 0) + 1
                if next_retry > max_retries:
                    existing.status = "blocked"
                    existing.failure_reason = (
                        f"Exceeded max retries ({max_retries}). Human review required."
                    )
                    existing.updated_at = now
                    sess.flush()
                    self.audit.record(
                        self.role,
                        "task_blocked",
                        f"Issue #{issue['number']} hit retry cap ({max_retries})",
                        repo=repo,
                        task_id=existing.id,
                    )
                    return None
                existing.status = "in_progress"
                existing.retry_count = next_retry
                existing.started_at = now
                existing.failure_reason = None
                existing.updated_at = now
                sess.flush()
                return existing.id

            task = Task(
                repo=repo,
                github_issue_number=issue["number"],
                title=issue["title"][:500],
                description=(issue.get("body") or "")[:2000],
                task_class=task_class,
                priority=self.extract_priority(issue),
                status="in_progress",
                assigned_agent=self.role,
                requires_dual_review=high_risk,
                started_at=now,
            )
            sess.add(task)
            sess.flush()
            return task.id

    def update_task(
        self,
        task_id: int | None,
        status: str,
        pr_number: int | None = None,
        pr_url: str | None = None,
        failure_reason: str | None = None,
        progress: str | None = None,
        requires_dual_review_flag: bool | None = None,
    ) -> None:
        if task_id is None:
            return
        with self.db.session() as sess:
            task = sess.get(Task, task_id)
            if task is None:
                return
            task.status = status
            task.updated_at = datetime.now(UTC)
            if pr_number is not None:
                task.pr_number = pr_number
            if pr_url is not None:
                task.pr_url = pr_url
            if failure_reason is not None:
                task.failure_reason = failure_reason[:2000]
            if progress is not None:
                task.progress = progress[:1000]
            if requires_dual_review_flag is not None:
                task.requires_dual_review = requires_dual_review_flag
            if status in {"completed", "failed"}:
                task.completed_at = datetime.now(UTC)

    # ── Autonomous Bug Fix Execution ──────────────────────────────────────────

    async def handle_bug_fix(
        self, repo: str, repo_cfg: RepoConfig, issue: dict[str, Any]
    ) -> int | None:
        number = issue["number"]
        title = issue["title"]
        body = issue.get("body") or ""

        task_id = self.create_or_retry_task(repo, issue, "bug_fix", high_risk=repo_cfg.high_risk)
        if task_id is None:
            return None

        self.audit.record(
            self.role, "task_start", f"Bug fix #{number} in {repo}", repo=repo, task_id=task_id
        )
        await self.github.add_comment(
            repo, number, "SDLC Orchestrator has picked up this issue and started work."
        )

        prefix = self.config.orchestrator.branch_prefix
        branch = f"{prefix}/{number}-{slugify(title)}"
        author_name = shlex.quote(self.config.orchestrator.git_author_name)
        author_email = shlex.quote(self.config.orchestrator.git_author_email)
        default_branch = shlex.quote(repo_cfg.default_branch)

        self.run_shell(f"git config user.name {author_name}", cwd=repo_cfg.mount)
        self.run_shell(f"git config user.email {author_email}", cwd=repo_cfg.mount)
        self.run_shell("git stash && git clean -fd", cwd=repo_cfg.mount)

        setup = self.run_shell(
            f"git checkout {default_branch} && git pull origin {default_branch} && "
            f"git checkout -B {shlex.quote(branch)}",
            cwd=repo_cfg.mount,
        )
        if setup.returncode != 0:
            self.update_task(
                task_id, "failed", failure_reason=f"Git branch setup failed: {setup.stderr}"
            )
            return task_id

        memory_ctx = self.load_memory(repo)
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": textwrap.dedent(
                    f"""\
                    Repo: {repo}
                    Issue #{number}: {title}

                    Description:
                    {body}

                    Existing memory:
                    {memory_ctx or "(none yet)"}

                    Branch: {branch}
                    Repo mount: {repo_cfg.mount}

                    Fix this issue, add tests, and call task_done when ready.
                    {"NOTE: High-risk repository — dual review will be required." if repo_cfg.high_risk else ""}
                    """
                ),
            }
        ]

        await self._agent_loop(messages, repo_cfg, number, branch, task_id)
        return task_id

    async def _agent_loop(
        self,
        messages: list[dict[str, Any]],
        repo_cfg: RepoConfig,
        issue_number: int,
        branch: str,
        task_id: int,
    ) -> None:
        recovery_injected = False
        last_text = ""

        for round_num in range(_MAX_TOOL_ROUNDS):
            if not recovery_injected:
                approx_chars = sum(len(str(m.get("content", ""))) for m in messages)
                if approx_chars > _RECOVERY_TOKEN_THRESHOLD * 4:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Context is growing large. Summarize progress in 2-3 sentences and "
                                "call task_done (or task_done with pr_title='[BLOCKED] <reason>')."
                            ),
                        }
                    )
                    recovery_injected = True

            try:
                response = await self.call_llm(
                    system=_SYSTEM_PROMPT,
                    messages=messages,
                    tools=_TOOLS,
                    repo=repo_cfg.name,
                    task_id=task_id,
                )
            except Exception as exc:
                err = str(exc)
                if "prompt is too long" in err or "context_length_exceeded" in err.lower():
                    self.update_task(
                        task_id,
                        "blocked",
                        failure_reason=f"Context limit exceeded after {round_num} rounds.",
                    )
                else:
                    self.update_task(task_id, "failed", failure_reason=f"LLM error: {err[:500]}")
                return

            text_blocks = [b.text for b in response.content if getattr(b, "text", None)]
            if text_blocks:
                last_text = " ".join(text_blocks)[:500]
                self.update_task(task_id, "in_progress", progress=last_text)

            if getattr(response, "stop_reason", None) == "end_turn":
                break

            tool_results = []
            done_payload: dict[str, Any] | None = None
            for block in response.content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                result_text = self.dispatch_tool(block.name, block.input, repo_cfg.mount)
                tool_results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": result_text}
                )
                if block.name == "task_done":
                    done_payload = block.input
                    break

            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": tool_results})

            if done_payload is not None:
                await self._finalize_pr(repo_cfg, issue_number, branch, done_payload, task_id)
                return

        reason = (
            f"Agent loop ended without task_done. Last output: {last_text}"
            if last_text
            else "Agent loop ended without task_done."
        )
        self.update_task(task_id, "failed", failure_reason=reason)

    def dispatch_tool(self, name: str, inp: dict[str, Any], repo_mount: str) -> str:
        if name == "read_file":
            try:
                safe_path = ensure_within_repo(inp["path"], repo_mount)
                content = safe_path.read_text(encoding="utf-8")
                if len(content) > _MAX_RESULT_CHARS:
                    content = (
                        content[:_MAX_RESULT_CHARS]
                        + f"\n... [truncated {len(content) - _MAX_RESULT_CHARS} chars]"
                    )
                return content
            except (PathContainmentError, OSError) as exc:
                return f"ERROR: {exc}"

        if name == "write_file":
            try:
                safe_path = ensure_within_repo(inp["path"], repo_mount)
                safe_path.parent.mkdir(parents=True, exist_ok=True)
                safe_path.write_text(inp["content"], encoding="utf-8")
                self.audit.record(self.role, "file_write", str(safe_path))
                return "OK"
            except (PathContainmentError, OSError) as exc:
                return f"ERROR: {exc}"

        if name == "run_shell":
            try:
                cwd = inp.get("cwd", repo_mount)
                safe_cwd = str(ensure_within_repo(cwd, repo_mount))
                result = self.run_shell(inp["command"], cwd=safe_cwd)
                out = result.stdout[-_MAX_RESULT_CHARS:]
                err = result.stderr[-4000:]
                return f"exit={result.returncode}\nstdout:\n{out}\nstderr:\n{err}"
            except (ToolACLViolationError, PathContainmentError) as exc:
                return f"GUARDRAIL_VIOLATION: {exc}"
            except Exception as exc:
                return f"ERROR: {exc}"

        if name == "task_done":
            return "acknowledged"

        return f"Unknown tool: {name}"

    async def _finalize_pr(
        self,
        repo_cfg: RepoConfig,
        issue_number: int,
        branch: str,
        done_payload: dict[str, Any],
        task_id: int,
    ) -> None:
        pr_title = done_payload["pr_title"]
        if pr_title.startswith("[BLOCKED]"):
            self.update_task(
                task_id,
                "blocked",
                failure_reason=done_payload.get("pr_body", pr_title),
            )
            self.audit.record(
                self.role,
                "task_blocked",
                pr_title,
                repo=repo_cfg.name,
                task_id=task_id,
            )
            return

        changed_files = done_payload.get("changed_files") or []
        dual_review = requires_dual_review(repo_cfg, changed_files)

        try:
            self.run_shell("git add -A", cwd=repo_cfg.mount)
            commit_msg = shlex.quote(f"fix: {pr_title}\n\nCloses #{issue_number}")
            self.run_shell(f"git commit -m {commit_msg}", cwd=repo_cfg.mount)
            self.run_shell(f"git push origin {shlex.quote(branch)}", cwd=repo_cfg.mount)
        except Exception as exc:
            self.update_task(task_id, "failed", failure_reason=f"Git error: {exc}")
            return

        pr_body = done_payload["pr_body"]
        if dual_review:
            pr_body += (
                "\n\n> **Dual Review Required** — high-risk repository or critical path modified. "
                "Auto-merge is disabled."
            )
        pr_body += f"\n\nCloses #{issue_number}"

        try:
            pr = await self.github.create_pr(
                repo=repo_cfg.name,
                title=pr_title,
                body=pr_body,
                head=branch,
                base=repo_cfg.default_branch,
            )
        except Exception as exc:
            self.update_task(task_id, "failed", failure_reason=f"PR creation failed: {exc}")
            return

        for update in done_payload.get("memory_updates") or []:
            self.save_memory(repo_cfg.name, update["key"], update["value"])

        await self.github.add_comment(
            repo_cfg.name, issue_number, f"PR #{pr['number']} opened: {pr['html_url']}"
        )
        self.update_task(
            task_id,
            "in_progress",
            pr_number=pr["number"],
            pr_url=pr["html_url"],
            requires_dual_review_flag=dual_review,
        )
        self.audit.record(
            self.role,
            "pr_opened",
            f"PR #{pr['number']}: {pr_title}",
            detail={"dual_review": dual_review, "changed_files": changed_files},
            repo=repo_cfg.name,
            task_id=task_id,
        )

    # ── Human-in-the-Loop Feature Proposal Gate ───────────────────────────────

    async def handle_feature_proposal(self, repo: str, issue: dict[str, Any]) -> int:
        number = issue["number"]
        title = issue["title"]
        memory_ctx = self.load_memory(repo)

        response = await self.call_llm(
            system=(
                "You are the Dev Agent. Analyze this feature request in 3-5 sentences: "
                "what it does, implementation plan, scope (S/M/L), and risk (low/medium/high)."
            ),
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Repo: {repo}\n\nIssue #{number}: {title}\n\n"
                        f"{issue.get('body', '')}\n\nMemory:\n{memory_ctx}"
                    ),
                }
            ],
            repo=repo,
        )
        reasoning = "".join(b.text for b in response.content if getattr(b, "text", None))

        with self.db.session() as sess:
            decision = Decision(
                proposal_type="feature",
                repo=repo,
                title=f"Feature: {title}",
                summary=reasoning,
                agent_reasoning=reasoning,
                risk_level="medium",
                detail={"github_issue_number": number, "issue_url": issue.get("html_url", "")},
            )
            sess.add(decision)
            sess.flush()
            decision_id = decision.id

        await self.notifier.decision_request(
            title=f"Feature proposal: {title}",
            summary=reasoning[:300],
            decision_id=decision_id,
            dashboard_url=self.config.orchestrator.dashboard_url,
        )
        self.audit.record(
            self.role,
            "decision_enqueued",
            f"Feature proposal #{decision_id} for issue #{number}",
            repo=repo,
        )
        await self.github.add_comment(
            repo,
            number,
            f"Feature proposal #{decision_id} created and awaiting human approval.",
        )
        return decision_id

    async def execute_approved_feature(self, decision_id: int) -> int | None:
        with self.db.session() as sess:
            decision = sess.get(Decision, decision_id)
            if decision is None or decision.status != "approved":
                return None
            repo = decision.repo
            issue_number = int((decision.detail or {})["github_issue_number"])

        repo_cfg = self._repos.get(repo)
        if repo_cfg is None:
            logger.warning("Approved decision #%d references unknown repo '%s'", decision_id, repo)
            return None

        issue = await self.github.get_issue(repo, issue_number)
        await self.github.add_comment(
            repo, issue_number, f"Proposal #{decision_id} approved — starting implementation."
        )
        return await self.handle_bug_fix(repo, repo_cfg, issue)

    # ── Classification & Priority Helpers ─────────────────────────────────────

    def classify_issue(self, labels: list[str]) -> str:
        normalized = {lbl.lower() for lbl in labels}
        bug_lbl = self.config.github.labels.bug.lower()
        feat_lbl = self.config.github.labels.feature.lower()
        if bug_lbl in normalized:
            return "bug_fix"
        if feat_lbl in normalized or "feature" in normalized:
            return "feature"
        return "bug_fix"

    def extract_priority(self, issue: dict[str, Any]) -> str:
        labels = {lbl["name"].lower() for lbl in issue.get("labels", [])}
        if self.config.github.labels.priority_p0.lower() in labels:
            return "P0"
        if self.config.github.labels.priority_p1.lower() in labels or "[P1]" in issue.get(
            "title", ""
        ):
            return "P1"
        return "P2"
