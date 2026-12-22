"""Tests for the zero-API-key `agentic-sdlc demo` CLI subcommand."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_sdlc.cli import main


def test_cli_demo_runs_offline_and_exercises_all_guardrails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`agentic-sdlc demo` exits 0 without config.yaml or API keys and covers all guardrails."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("SDLC_CONFIG", raising=False)

    exit_code = main(["demo"])
    out = capsys.readouterr().out

    assert exit_code == 0
    assert "[ALLOW]" in out and "pytest -q" in out
    assert "[BLOCK]" in out and "rm -rf /" in out
    assert "git push --force" in out
    assert "../../etc/passwd" in out
    assert "[GATE]" in out and "payments/ledger.py" in out
    assert "requires_dual_review=True" in out
    assert "[BUDGET]" in out and "claude-haiku-4-5-20251001" in out
    assert "[HALT]" in out and "intake halted" in out
    assert "[OK]" in out and "SHA-256 Audit Chain" in out
    assert "verified intact" in out
