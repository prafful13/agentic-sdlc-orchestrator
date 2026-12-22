# Contributing to Agentic SDLC Orchestrator

Thank you for your interest in contributing to `agentic-sdlc-orchestrator`!

## Development Setup

### Prerequisites
- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)

### Install & Run Offline Checks
```bash
git clone https://github.com/prafful13/agentic-sdlc-orchestrator.git
cd agentic-sdlc-orchestrator
uv sync --all-groups
make check
```

Run the zero-API-key guardrail demo to verify your local CLI installation:
```bash
uv run agentic-sdlc demo
```

## Coding Standards
- **Formatting & Linting:** All code must pass `uv run ruff check src tests` and `uv run ruff format --check src tests`.
- **Type Hints:** Maintain strict type annotations across `src/` and `tests/`.
- **Offline Deterministic Tests:** Mock external GitHub/LLM network boundaries so `uv run pytest -v` runs fast and deterministically with zero external credentials.
- **No Plaintext Secrets:** Never commit `config.yaml`, API keys, tokens, or real repository paths/identities.

## Pull Request Process
1. Open an issue (or comment on an existing one) for significant guardrail or architecture changes.
2. Create a feature branch from `main` (e.g., `feat/my-change` or `fix/my-bug`).
3. Add or update unit tests covering your changes.
4. Run `make check` locally and ensure all checks pass.
5. Open a pull request with a concise summary of the change and test results.

## Reporting Bugs & Requesting Features
Please use the GitHub [Bug Report](https://github.com/prafful13/agentic-sdlc-orchestrator/issues/new?template=bug_report.yml) or [Feature Request](https://github.com/prafful13/agentic-sdlc-orchestrator/issues/new?template=feature_request.yml) issue templates.
