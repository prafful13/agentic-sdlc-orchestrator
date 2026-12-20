"""Offline tests for GitHubClient using httpx.MockTransport."""

from __future__ import annotations

import httpx
import pytest

from agentic_sdlc.github_client import GitHubClient


@pytest.mark.asyncio
async def test_list_issues_filters_out_pull_requests() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/example-org/example-service/issues"
        assert request.url.params.get("labels") == "agent-ready"
        return httpx.Response(
            200,
            json=[
                {"number": 1, "title": "Real bug"},
                {"number": 2, "title": "PR disguised as issue", "pull_request": {"url": "..."}},
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GitHubClient(owner="example-org", http_client=http)
        issues = await client.list_issues("example-service", labels=["agent-ready"])

    assert len(issues) == 1
    assert issues[0]["number"] == 1


@pytest.mark.asyncio
async def test_create_and_merge_pr() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(201, json={"number": 42, "html_url": "https://example.com/pr/42"})
        if request.method == "PUT":
            return httpx.Response(200, json={"merged": True})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GitHubClient(owner="example-org", http_client=http)
        pr = await client.create_pr("example-service", "Fix bug", "Body", head="agent/1-fix")
        merged = await client.merge_pr("example-service", pr["number"])

    assert pr["number"] == 42
    assert merged["merged"] is True
    assert calls == [
        ("POST", "/repos/example-org/example-service/pulls"),
        ("PUT", "/repos/example-org/example-service/pulls/42/merge"),
    ]
