"""Minimal CLI entrypoint for initializing storage, verifying audit chains, and running ticks."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from agentic_sdlc.audit import AuditLogger
from agentic_sdlc.config import load_config
from agentic_sdlc.db import Database
from agentic_sdlc.dev_agent import DevAgent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sdlc-orchestrator",
        description="Guardrailed multi-agent AI-SDLC orchestrator.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to YAML config file (defaults to SDLC_CONFIG or ./config.yaml).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="Initialize database schema.")
    sub.add_parser("verify-audit", help="Verify SHA-256 hash chain integrity of audit logs.")
    sub.add_parser("tick", help="Run a single DevAgent orchestration tick.")
    sub.add_parser("run", help="Run the continuous DevAgent orchestration loop.")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = build_parser().parse_args(argv)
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
