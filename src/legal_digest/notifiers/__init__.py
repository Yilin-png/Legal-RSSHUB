"""Webhook notifier factory and fault-isolated dispatcher."""

from __future__ import annotations

import asyncio
import logging

import httpx

from legal_digest.config import RuntimeConfig
from legal_digest.models import DailyDigest
from legal_digest.notifiers.base import BaseNotifier, NotificationResult
from legal_digest.notifiers.dingtalk import DingTalkNotifier
from legal_digest.notifiers.feishu import FeishuNotifier
from legal_digest.notifiers.wecom import WeComNotifier

logger = logging.getLogger(__name__)

__all__ = [
    "BaseNotifier",
    "DingTalkNotifier",
    "FeishuNotifier",
    "NotificationResult",
    "WeComNotifier",
    "build_notifiers",
    "dispatch_notifications",
]


def build_notifiers(runtime: RuntimeConfig) -> list[BaseNotifier]:
    """Instantiate all notifiers whose Webhook URL secret is configured."""
    notifiers: list[BaseNotifier] = []
    if runtime.feishu_webhook_url:
        notifiers.append(
            FeishuNotifier(
                webhook_url=runtime.feishu_webhook_url,
                secret=runtime.feishu_webhook_secret,
            )
        )
    if runtime.dingtalk_webhook_url:
        notifiers.append(
            DingTalkNotifier(
                webhook_url=runtime.dingtalk_webhook_url,
                secret=runtime.dingtalk_webhook_secret,
            )
        )
    if runtime.wecom_webhook_url:
        notifiers.append(WeComNotifier(webhook_url=runtime.wecom_webhook_url))
    return notifiers


async def dispatch_notifications(
    notifiers: list[BaseNotifier],
    digest: DailyDigest,
    timeout_seconds: int = 20,
    client: httpx.AsyncClient | None = None,
) -> list[NotificationResult]:
    """Send notifications to every enabled channel concurrently with per-channel error isolation."""
    if not notifiers:
        logger.info("No webhook notifiers configured; skipping push notifications.")
        return []

    async def _send_safe(active_client: httpx.AsyncClient, notifier: BaseNotifier) -> NotificationResult:
        try:
            result = await notifier.send(digest, active_client)
            if result.success:
                logger.info("Notification sent successfully via %s.", notifier.channel_name)
            else:
                logger.error("Notification failed via %s: %s", notifier.channel_name, result.detail)
            return result
        except Exception as exc:
            logger.exception("Unhandled error pushing notification via %s", notifier.channel_name)
            return NotificationResult(
                channel=notifier.channel_name,
                success=False,
                detail=f"{type(exc).__name__}: {exc}",
            )

    if client is not None:
        return list(await asyncio.gather(*(_send_safe(client, n) for n in notifiers)))

    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds)) as managed_client:
        return list(await asyncio.gather(*(_send_safe(managed_client, n) for n in notifiers)))
