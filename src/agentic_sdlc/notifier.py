"""Non-fatal async notification client (ntfy-compatible HTTP push)."""

from __future__ import annotations

import logging

import httpx

from agentic_sdlc.config import NotificationsConfig

logger = logging.getLogger(__name__)

_PRIORITY_MAP = {
    "P0": "urgent",
    "P1": "high",
    "P2": "default",
    "decision": "high",
}


class Notifier:
    """Sends operational and decision-gate notifications; failures never crash agents."""

    def __init__(
        self,
        config: NotificationsConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._cfg = config
        self._http = http_client or httpx.AsyncClient(timeout=10.0)
        self._owns_client = http_client is None

    async def send(
        self,
        title: str,
        message: str,
        priority: str = "P2",
        tags: list[str] | None = None,
        click_url: str | None = None,
    ) -> bool:
        if not self._cfg.enabled:
            return False
        headers: dict[str, str] = {
            "Title": title,
            "Priority": _PRIORITY_MAP.get(priority, "default"),
        }
        if tags:
            headers["Tags"] = ",".join(tags)
        if click_url:
            headers["Click"] = click_url
        try:
            url = f"{self._cfg.ntfy_url.rstrip('/')}/{self._cfg.ntfy_topic}"
            await self._http.post(url, content=message.encode("utf-8"), headers=headers)
            return True
        except Exception as exc:
            logger.debug("Notification delivery failed (non-fatal): %s", exc)
            return False

    async def decision_request(
        self, title: str, summary: str, decision_id: int, dashboard_url: str
    ) -> bool:
        return await self.send(
            title=f"Decision needed: {title}",
            message=summary,
            priority="decision",
            tags=["memo", "sdlc"],
            click_url=f"{dashboard_url.rstrip('/')}/decisions/{decision_id}",
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._http.aclose()
