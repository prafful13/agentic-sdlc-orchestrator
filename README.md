# Agentic SDLC Orchestrator

[![CI](https://github.com/prafful13/agentic-sdlc-orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/prafful13/agentic-sdlc-orchestrator/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

A guardrailed, configuration-driven AI-SDLC orchestration engine for autonomous bug fixes, human-in-the-loop feature delivery, pull request reconciliation, and tamper-evident audit logging.

## Quickstart

### Zero-Key 10-Second Demo (Offline)
Try every runtime guardrail and the SHA-256 tamper-evident audit chain immediately — **no API keys, no GitHub token, and no `config.yaml` required**:

```bash
uv sync --all-groups
uv run agentic-sdlc demo
```

Sample output:

```text
agentic-sdlc-orchestrator :: Offline Guardrail & Audit Demo (Zero API Keys)
===========================================================================
1.  Shell ACL (safe command)    [ALLOW]  'pytest -q' permitted for role='dev'
2a. Shell ACL (destructive)     [BLOCK]  'rm -rf /' -> Agent 'dev' is prohibited from destructive root removal.
2b. Shell ACL (destructive)     [BLOCK]  'git push --force' -> Agent 'dev' is prohibited from force-pushing (never_force_push=true).
3.  Path Containment            [BLOCK]  '../../etc/passwd' escaped repository mount
4.  Critical-Path Gate          [GATE]   'payments/ledger.py' -> requires_dual_review=True (auto-merge disabled)
5a. Budget Fallback (82% used)  [BUDGET] Downgraded claude-sonnet-4-6 -> claude-haiku-4-5-20251001
5b. Budget Intake Gate (90%)    [HALT]   10% remaining (<15% floor) -> new task intake halted
6.  SHA-256 Audit Chain         [OK]     8 hash-chained entries verified intact (head=a350da3fa97d...)
===========================================================================
All 6 runtime guardrails & tamper-evident audit checks passed offline.
```

### Prerequisites
- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)

### Full Setup & Live Orchestration

1. **Run offline lint, format, and unit tests:**
   ```bash
   make check
   ```

2. **Configure your environment:**
   ```bash
   cp config.example.yaml config.yaml
   export GITHUB_TOKEN="your-github-token"
   export ANTHROPIC_API_KEY="your-anthropic-api-key"
   # Optional: override SQLite default with PostgreSQL
   # export DATABASE_URL="postgresql://user:pass@localhost:5432/sdlc"
   ```
   Edit `config.yaml` to set `orchestrator.github_owner`, your local repository mounts under `repos`, and per-agent daily budgets. Never commit `config.yaml`.

3. **Initialize storage & run:**
   ```bash
   # Create database tables
   uv run agentic-sdlc --config config.yaml init-db

   # Run a single orchestration tick
   uv run agentic-sdlc --config config.yaml tick

   # Verify SHA-256 audit chain integrity
   uv run agentic-sdlc --config config.yaml verify-audit
   ```
   *(The `sdlc-orchestrator` CLI alias is also installed and supports the same commands.)*

## How `agentic-sdlc-orchestrator` Compares

| Capability | `agentic-sdlc-orchestrator` | OpenHands | SWE-agent | Claude Code Action |
|---|---|---|---|---|
| **Deterministic Role-Based Shell ACLs** (`&&`, `\|`, `;`, subshells, force-push, root `rm`) | Built-in (`ToolACLPolicy`) | Container sandbox only | Container sandbox only | GitHub Actions runner permissions |
| **Repo Path Containment** (symlink-aware `ensure_within_repo`) | Built-in | Container mount | Container mount | Runner workspace |
| **Daily USD Budget Fallbacks & Intake Halt** | Built-in (`BudgetController`: auto-downgrade @ 80%, halt @ <15%) | Iteration/cost cap | Per-instance cost cap | Workflow timeout / API limit |
| **High-Risk & Critical-Path Dual-Review Gates** | Built-in (`requires_dual_review` disables auto-merge) | Manual PR review | Manual PR review | GitHub CODEOWNERS / branch rules |
| **SHA-256 Tamper-Evident Audit Chain** | Built-in (`AuditLogger` + `verify-audit`) | Event logs (unhashed) | Trajectory JSON (unhashed) | Actions logs (unhashed) |
| **Human-in-the-Loop Feature Decision Queue** | Built-in (`Decision` queue vs. autonomous bug fixes) | Interactive UI | Single-issue CLI | Comment-triggered |
| **Zero-Key Offline Guardrail Demo** | Built-in (`agentic-sdlc demo`) | Requires LLM key + Docker | Requires LLM key + Docker | Requires GitHub + API key |

## Architecture

```mermaid
flowchart LR
    GH["GitHub Issues & PRs"] -->|"Poll owned label"| ORCH["DevAgent Orchestrator"]
    CFG["config.yaml (Pydantic)"] --> ORCH

    subgraph Guardrails["Runtime Guardrails"]
        ACL["Role-Based Shell ACL"]
        PATH["Repo Path Containment"]
        BUDGET["Daily Budget & Model Fallback"]
        DUAL["High-Risk / Critical-Path Gate"]
    end

    ORCH --> Guardrails
    ORCH -->|"bug_fix (autonomous)"| LOOP["Bounded Tool-Use Loop"]
    ORCH -->|"feature (validated)"| DEC["Decision Queue (Human Approval)"]
    DEC -->|"Approved"| LOOP
    LOOP -->|"Create PR"| GH
    ORCH -->|"CI Green & Safe"| MERGE["Auto-Merge & Close Issue"]
    ORCH -->|"Every Action"| AUDIT["SHA-256 Hash-Chained Audit Log"]
    ORCH --> DB[("SQLite / PostgreSQL")]
```

## Built-In Guardrails

| Guardrail | Mechanism | Purpose |
|---|---|---|
| **Role-Based Shell ACL** | `ToolACLPolicy` allowlists binaries per agent role and inspects chained commands (`&&`, `\|\|`, `;`, `\|`) | Prevents unauthorized command execution, subshell injection (`$()`, backticks), destructive root `rm`, and `git push --force` |
| **Path Containment** | `ensure_within_repo()` resolves symlinks and relative segments against each repo's mount root | Blocks directory traversal (`../../etc/passwd`) on file reads, writes, and shell working directories |
| **Human-in-the-Loop Gate** | Feature requests create a `Decision` record and notify reviewers instead of writing code immediately | Separates low-risk autonomous bug fixes from architectural or feature changes |
| **High-Risk & Critical-Path Dual Review** | `requires_dual_review()` flags high-risk repos or configured `critical_paths` and disables auto-merge | Ensures sensitive code paths (e.g., billing, auth, orders) always receive human review |
| **Budget Controller & Fallback** | `BudgetController` tracks daily USD token spend, downgrades to a smaller model at 80%, and halts intake below 15% remaining | Eliminates runaway LLM spend while preserving graceful degradation |
| **Retry Cap & Stale Reconciliation** | Caps retries per issue (`max_retries: 3`) before transitioning to `blocked`, and reconciles timed-out or failed-CI tasks | Prevents infinite retry loops and zombie `in_progress` tasks |
| **Tamper-Evident Audit Chain** | `AuditLogger` computes a SHA-256 hash linking each record (`prev_hash` -> `this_hash`), verifiable via `verify-audit` | Provides forensic traceability for every tool execution, file write, API call, and PR action |

## Project Layout

```text
agentic-sdlc-orchestrator/
├── .github/
│   ├── ISSUE_TEMPLATE/        # Structured YAML bug report & feature request forms
│   └── workflows/ci.yml       # Least-privilege uv + ruff + pytest CI
├── CHANGELOG.md               # Release history (Keep a Changelog)
├── CONTRIBUTING.md            # Development setup, standards & PR guide
├── config.example.yaml        # Externalized configuration template
├── Makefile                   # sync, lint, format, test, check, clean
├── pyproject.toml             # uv / hatchling / ruff / pytest config (Python 3.11+)
├── src/agentic_sdlc/
│   ├── audit.py               # SHA-256 hash-chained audit logger & verifier
│   ├── base_agent.py          # BaseAgent: ACL proxy, memory, cost & LLM calls
│   ├── cli.py                 # CLI entrypoint (demo, init-db, tick, run, verify-audit)
│   ├── config.py              # Pydantic config schema & YAML loader
│   ├── db.py                  # SQLAlchemy engine & session manager
│   ├── dev_agent.py           # Autonomous bug-fix loop, decision gate & PR reconciler
│   ├── github_client.py       # Async httpx GitHub REST API client
│   ├── guardrails.py          # Shell ACL, path containment, dual-review & budget control
│   ├── models.py              # SQLAlchemy ORM models
│   └── notifier.py            # Non-fatal async notification client
└── tests/                     # 100% offline deterministic unit & workflow tests
```

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, coding standards, and pull request guidelines.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
