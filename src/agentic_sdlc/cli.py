"""CLI entrypoint for zero-key demo, storage init, audit verification, and orchestration runs."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import tempfile
from pathlib import Path

from agentic_sdlc.audit import AuditLogger
from agentic_sdlc.config import AgentConfig, RepoConfig, load_config
from agentic_sdlc.db import Database
from agentic_sdlc.dev_agent import DevAgent
from agentic_sdlc.guardrails import (
    BudgetController,
    PathContainmentError,
    ToolACLPolicy,
    ToolACLViolationError,
    ensure_within_repo,
    requires_dual_review,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentic-sdlc",
        description="Guardrailed multi-agent AI-SDLC orchestrator.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to YAML config file (defaults to SDLC_CONFIG or ./config.yaml).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "demo",
        help="Run a zero-API-key offline walkthrough of all runtime guardrails and audit hashing.",
    )
    sub.add_parser("init-db", help="Initialize database schema.")
    sub.add_parser("verify-audit", help="Verify SHA-256 hash chain integrity of audit logs.")
    sub.add_parser("tick", help="Run a single DevAgent orchestration tick.")
    sub.add_parser("run", help="Run the continuous DevAgent orchestration loop.")
    return parser


def run_demo() -> int:
    """Execute a self-contained, offline guardrail walkthrough with zero external API keys."""
    print("agentic-sdlc-orchestrator :: Offline Guardrail & Audit Demo (Zero API Keys)")
    print("=" * 75)

    with tempfile.TemporaryDirectory(prefix="agentic-sdlc-demo-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        repo_mount = tmp_path / "demo-payments-repo"
        repo_mount.mkdir(parents=True, exist_ok=True)
        db = Database(f"sqlite:///{tmp_path / 'demo_audit.db'}")
        db.init_schema()
        audit = AuditLogger(db=db, hash_chain_enabled=True)
        acl = ToolACLPolicy(role="dev", never_force_push=True)

        # 1. Safe bug-fix command allowed by ToolACLPolicy
        safe_cmd = "pytest -q"
        acl.validate_command(safe_cmd)
        audit.record(
            agent="dev",
            action_type="acl_allow",
            summary=f"Allowed safe command: {safe_cmd}",
            detail={"command": safe_cmd, "role": "dev"},
            repo="demo-payments-repo",
        )
        print(f"{'1.  Shell ACL (safe command)':<32}[ALLOW]  '{safe_cmd}' permitted for role='dev'")

        # 2. Destructive shell commands blocked by ToolACLPolicy
        for idx, dangerous_cmd in enumerate(("rm -rf /", "git push --force"), start=1):
            try:
                acl.validate_command(dangerous_cmd)
                return 1
            except ToolACLViolationError as exc:
                audit.record(
                    agent="dev",
                    action_type="acl_block",
                    summary=f"Blocked command: {dangerous_cmd}",
                    detail={"command": dangerous_cmd, "reason": str(exc)},
                    repo="demo-payments-repo",
                )
                label = "2a. Shell ACL (destructive)" if idx == 1 else "2b. Shell ACL (destructive)"
                print(f"{label:<32}[BLOCK]  '{dangerous_cmd}' -> {exc}")

        # 3. Path traversal blocked by ensure_within_repo
        traversal_path = "../../etc/passwd"
        try:
            ensure_within_repo(traversal_path, repo_mount)
            return 1
        except PathContainmentError as exc:
            audit.record(
                agent="dev",
                action_type="path_block",
                summary=f"Blocked path traversal: {traversal_path}",
                detail={"target": traversal_path, "reason": str(exc)},
                repo="demo-payments-repo",
            )
            print(
                f"{'3.  Path Containment':<32}[BLOCK]  '{traversal_path}' escaped repository mount"
            )

        # 4. Critical-path change routed to dual-review gate
        repo_cfg = RepoConfig(
            name="demo-payments-repo",
            mount=str(repo_mount),
            high_risk=False,
            critical_paths=["payments/"],
        )
        changed_file = "payments/ledger.py"
        dual_review = requires_dual_review(repo_cfg, [changed_file])
        if not dual_review:
            return 1
        audit.record(
            agent="dev",
            action_type="dual_review_gate",
            summary=f"Routed {changed_file} to mandatory dual-review gate",
            detail={"changed_files": [changed_file], "requires_dual_review": dual_review},
            repo=repo_cfg.name,
        )
        print(
            f"{'4.  Critical-Path Gate':<32}[GATE]   '{changed_file}' -> "
            f"requires_dual_review={dual_review} (auto-merge disabled)"
        )

        # 5. Budget threshold -> automatic fallback model downgrade + intake halt
        agent_cfg = AgentConfig(
            model="claude-sonnet-4-6",
            budget_usd_per_day=10.0,
            budget_fallback_threshold=0.80,
            budget_model_fallback="claude-haiku-4-5-20251001",
            min_budget_pct_remaining=0.15,
        )
        budget = BudgetController(agent_cfg)
        budget.daily_spend_usd = 8.20
        fallback_model, downgraded = budget.resolve_model()
        if not downgraded:
            return 1
        audit.record(
            agent="dev",
            action_type="budget_fallback",
            summary=f"Downgraded model to {fallback_model} at ${budget.daily_spend_usd:.2f}/$10.00",
            detail={"spend_usd": budget.daily_spend_usd, "model": fallback_model},
            repo=repo_cfg.name,
        )
        print(
            f"{'5a. Budget Fallback (82% used)':<32}[BUDGET] Downgraded {agent_cfg.model} -> "
            f"{fallback_model}"
        )

        budget.daily_spend_usd = 9.00
        can_accept = budget.can_accept_new_task()
        if can_accept:
            return 1
        remaining_pct = budget.remaining_budget_pct() * 100
        audit.record(
            agent="dev",
            action_type="budget_halt",
            summary=f"Halted new task intake ({remaining_pct:.0f}% budget remaining)",
            detail={"spend_usd": budget.daily_spend_usd, "can_accept_new_task": can_accept},
            repo=repo_cfg.name,
        )
        print(
            f"{'5b. Budget Intake Gate (90%)':<32}[HALT]   {remaining_pct:.0f}% remaining "
            "(<15% floor) -> new task intake halted"
        )

        # 6. Verify tamper-evident SHA-256 hash-chained audit trail
        ok, broken_id = audit.verify_chain()
        if not ok or broken_id is not None:
            print(f"6. Audit Chain Verification    [FAIL]   Chain broken at id={broken_id}")
            return 1

        final_entry = audit.record(
            agent="dev",
            action_type="audit_verified",
            summary="Verified SHA-256 hash chain integrity across demo run",
            detail={"chain_ok": True},
            repo=repo_cfg.name,
        )
        ok_after, _ = audit.verify_chain()
        if not ok_after:
            return 1
        print(
            f"{'6.  SHA-256 Audit Chain':<32}[OK]     8 hash-chained entries verified intact "
            f"(head={final_entry.this_hash[:12]}...)"
        )

    print("=" * 75)
    print("All 6 runtime guardrails & tamper-evident audit checks passed offline.")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = build_parser().parse_args(argv)

    if args.command == "demo":
        return run_demo()

    cfg = load_config(args.config)
    db = Database(cfg.database.resolve_url())

    if args.command == "init-db":
        db.init_schema()
        print(f"Initialized schema at {cfg.database.resolve_url()}")
        return 0

    if args.command == "verify-audit":
        audit = AuditLogger(db=db, hash_chain_enabled=cfg.audit.hash_chain_enabled)
        ok, broken_id = audit.verify_chain()
        if ok:
            print("Audit hash chain verified: OK")
            return 0
        print(f"Audit hash chain BROKEN at entry id={broken_id}", file=sys.stderr)
        return 1

    db.init_schema()
    agent = DevAgent(config=cfg, db=db)

    if args.command == "tick":
        picked = asyncio.run(agent.tick())
        print(f"Tick completed; started {picked} task(s)/proposal(s).")
        return 0

    if args.command == "run":
        asyncio.run(agent.run())
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
