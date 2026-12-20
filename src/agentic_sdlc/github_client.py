"""Thin async GitHub REST API client powered by httpx."""

from __future__ import annotations

import os
from typing import Any

import httpx

GITHUB_API_BASE = "https://api.github.com"


class GitHubClient:
    """Async GitHub REST API v3 client using Bearer token authentication."""

    def __init__(
        self,
        owner: str,
        token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        base_url: str = GITHUB_API_BASE,
    ) -> None:
        self.owner = owner
        self._base_url = base_url.rstrip("/")
        if http_client is not None:
            self._http = http_client
            self._owns_client = False
        else:
            resolved_token = token or os.environ.get("GITHUB_TOKEN")
            if not resolved_token:
                raise RuntimeError("GITHUB_TOKEN environment variable is required.")
            headers = {
                "Authorization": f"Bearer {resolved_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            self._http = httpx.AsyncClient(headers=headers, timeout=30.0)
            self._owns_client = True

    async def list_issues(
        self, repo: str, labels: list[str] | None = None, state: str = "open"
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"state": state, "per_page": 100}
        if labels:
            params["labels"] = ",".join(labels)
        resp = await self._http.get(
            f"{self._base_url}/repos/{self.owner}/{repo}/issues", params=params
        )
        resp.raise_for_status()
        # GitHub's issues endpoint also returns PRs; filter them out.
        return [item for item in resp.json() if "pull_request" not in item]

    async def get_issue(self, repo: str, number: int) -> dict[str, Any]:
        resp = await self._http.get(f"{self._base_url}/repos/{self.owner}/{repo}/issues/{number}")
        resp.raise_for_status()
        return resp.json()

    async def add_comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        resp = await self._http.post(
            f"{self._base_url}/repos/{self.owner}/{repo}/issues/{number}/comments",
            json={"body": body},
        )
        resp.raise_for_status()
        return resp.json()

    async def close_issue(self, repo: str, number: int) -> None:
        resp = await self._http.patch(
            f"{self._base_url}/repos/{self.owner}/{repo}/issues/{number}",
            json={"state": "closed"},
        )
        resp.raise_for_status()

    async def get_pr(self, repo: str, pr_number: int) -> dict[str, Any]:
        resp = await self._http.get(f"{self._base_url}/repos/{self.owner}/{repo}/pulls/{pr_number}")
        resp.raise_for_status()
        return resp.json()

    async def create_pr(
        self, repo: str, title: str, body: str, head: str, base: str = "main"
    ) -> dict[str, Any]:
        resp = await self._http.post(
            f"{self._base_url}/repos/{self.owner}/{repo}/pulls",
            json={"title": title, "body": body, "head": head, "base": base},
        )
        resp.raise_for_status()
        return resp.json()

    async def merge_pr(
        self, repo: str, pr_number: int, merge_method: str = "squash"
    ) -> dict[str, Any]:
        resp = await self._http.put(
            f"{self._base_url}/repos/{self.owner}/{repo}/pulls/{pr_number}/merge",
            json={"merge_method": merge_method},
        )
        resp.raise_for_status()
        return resp.json()

    async def get_pr_checks(self, repo: str, ref: str) -> list[dict[str, Any]]:
        resp = await self._http.get(
            f"{self._base_url}/repos/{self.owner}/{repo}/commits/{ref}/check-runs"
        )
        resp.raise_for_status()
        return resp.json().get("check_runs", [])

    async def create_issue(
        self, repo: str, title: str, body: str, labels: list[str] | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        resp = await self._http.post(
            f"{self._base_url}/repos/{self.owner}/{repo}/issues", json=payload
        )
        resp.raise_for_status()
        return resp.json()

    async def close(self) -> None:
        if self._owns_client:
            await self._http.aclose()
