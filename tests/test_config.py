"""Tests for YAML configuration loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_sdlc.config import load_config


def test_load_example_config() -> None:
    example_path = Path(__file__).resolve().parent.parent / "config.example.yaml"
    cfg = load_config(example_path)

    assert cfg.orchestrator.service_name == "agentic-sdlc-orchestrator"
    assert cfg.orchestrator.github_owner == "your-github-org-or-user"
    assert "dev" in cfg.agents
    assert cfg.github.pr.never_force_push is True
    assert len(cfg.repos) == 2
    assert cfg.repo_map()["example-payments-api"].high_risk is True


def test_load_missing_config_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "does-not-exist.yaml")
