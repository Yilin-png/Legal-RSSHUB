"""Base interface and UTF-8 safe formatting helpers for Webhook notifiers."""

from __future__ import annotations

from abc import ABC, abstractmethod

import httpx
from pydantic import BaseModel

from legal_digest.models import DailyDigest


class NotificationResult(BaseModel):
    """Outcome of sending a digest notification to a single Webhook channel."""

    channel: str
    success: bool
    detail: str = ""


def truncate_utf8_bytes(text: str, max_bytes: int, suffix: str = "\n\n…（内容已截断，请查看完整日报）") -> str:
    """Truncate text so its UTF-8 encoded byte length never exceeds `max_bytes`."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text

    suffix_bytes = suffix.encode("utf-8")
    if len(suffix_bytes) >= max_bytes:
        return suffix_bytes[:max_bytes].decode("utf-8", errors="ignore")

    budget = max_bytes - len(suffix_bytes)
    truncated = encoded[:budget].decode("utf-8", errors="ignore").rstrip()
    return truncated + suffix


class BaseNotifier(ABC):
    """Abstract base class for Webhook notification channels."""

    channel_name: str = "base"

    @abstractmethod
    async def send(self, digest: DailyDigest, client: httpx.AsyncClient) -> NotificationResult:
        """Send `digest` via HTTP webhook using `client`."""
