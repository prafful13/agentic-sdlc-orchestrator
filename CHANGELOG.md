# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Zero-API-key `agentic-sdlc demo` CLI subcommand exercising Shell ACLs, repo path containment, critical-path dual-review gating, budget fallback/intake halt, and SHA-256 audit chain verification completely offline.
- `agentic-sdlc` console script entrypoint (alongside `sdlc-orchestrator`).
- `CONTRIBUTING.md`, `CHANGELOG.md`, and GitHub YAML issue templates (`bug_report.yml`, `feature_request.yml`).
- Project URLs metadata in `pyproject.toml`.

### Changed
- Lowered minimum supported Python version from `>=3.13` to `>=3.11` for broader ecosystem compatibility.

## [0.1.0] - 2025-12-19

### Added
- Initial open-source release of `agentic-sdlc-orchestrator`.
- **Runtime Guardrails (`guardrails.py`):**
  - `ToolACLPolicy` with per-role shell binary allowlists, chained command inspection, subshell substitution blocking, destructive `rm -rf /` protection, and `never_force_push` enforcement.
  - `ensure_within_repo()` symlink-aware repository path containment.
  - `requires_dual_review()` gating for high-risk repositories and configured `critical_paths`.
  - `BudgetController` tracking daily per-agent USD token spend with automatic fallback model downgrade and intake floor halt.
- **Tamper-Evident Audit Trail (`audit.py`):** SHA-256 hash-chained `AuditLogger` with `verify_chain()` integrity verification and optional webhook forwarding.
- **Orchestration Engine (`dev_agent.py`, `base_agent.py`, `github_client.py`):**
  - Autonomous bounded tool-use loop for bug fixes and human-in-the-loop `Decision` queue for feature proposals.
  - Pull request reconciliation, retry caps, and stale task recovery backed by SQLAlchemy (SQLite / PostgreSQL).
- **CLI & CI:** `init-db`, `tick`, `run`, and `verify-audit` commands, Pydantic YAML configuration (`config.example.yaml`), and offline `pytest` + `ruff` GitHub Actions CI.
