"""Feishu / Lark custom bot Webhook notifier with interactive card and optional HMAC signing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any

import httpx

from legal_digest.models import DailyDigest
from legal_digest.notifiers.base import BaseNotifier, NotificationResult


def compute_feishu_sign(timestamp: str, secret: str) -> str:
    """Compute Feishu custom bot HMAC-SHA256 signature.

    Per Feishu docs, `f"{timestamp}\\n{secret}"` is used as the HMAC key with empty message.
    """
    string_to_sign = f"{timestamp}\n{secret}".encode()
    hmac_code = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


class FeishuNotifier(BaseNotifier):
    """Send rich interactive cards to a Feishu group custom bot."""

    channel_name = "feishu"

    def __init__(self, webhook_url: str, secret: str | None = None) -> None:
        self.webhook_url = webhook_url
        self.secret = secret

    def build_payload(self, digest: DailyDigest, timestamp: str | None = None) -> dict[str, Any]:
        """Construct the Feishu interactive card payload (<= 20KB limit)."""
        header_color = "red" if digest.has_high_importance else "blue"
        elements: list[dict[str, Any]] = [
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": f"**📌 今日监管风向综述**\n{digest.executive_summary}",
                },
            }
        ]

        if digest.key_highlights:
            hl_lines = "\n".join(f"{i}. {h}" for i, h in enumerate(digest.key_highlights[:5], start=1))
            elements.append({"tag": "hr"})
            elements.append(
                {
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": f"**🔥 今日必读要点**\n{hl_lines}"},
                }
            )

        top_items = digest.items[:8]
        if top_items:
            item_lines = []
            for item in top_items:
                icon = "🔴" if item.importance == "高" else ("🟠" if item.importance == "中" else "🟢")
                item_lines.append(
                    f"{icon} **[{item.agency}]** [{item.title}]({item.link})\n"
                    f"   {item.summary[:100]}{'…' if len(item.summary) > 100 else ''}"
                )
            elements.append({"tag": "hr"})
            elements.append(
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": f"**📚 重点动态速览（共 {len(digest.items)} 条）**\n" + "\n".join(item_lines),
                    },
                }
            )

        if digest.github_digest_url:
            elements.append({"tag": "hr"})
            elements.append(
                {
                    "tag": "action",
                    "actions": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "📖 查看完整 Markdown 日报"},
                            "type": "primary",
                            "url": digest.github_digest_url,
                        }
                    ],
                }
            )

        elements.append(
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": f"生成时间：{digest.generated_at} | 模型：{digest.model_name}",
                    }
                ],
            }
        )

        payload: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "template": header_color,
                    "title": {
                        "tag": "plain_text",
                        "content": f"⚖️ 法规与合规日报 · {digest.digest_date}（{len(digest.items)} 条）",
                    },
                },
                "elements": elements,
            },
        }

        if self.secret:
            ts = timestamp or str(int(time.time()))
            payload["timestamp"] = ts
            payload["sign"] = compute_feishu_sign(ts, self.secret)

        return payload

    async def send(self, digest: DailyDigest, client: httpx.AsyncClient) -> NotificationResult:
        payload = self.build_payload(digest)
        resp = await client.post(self.webhook_url, json=payload)
        resp.raise_for_status()
        body = resp.json()
        code = body.get("code", body.get("StatusCode", 0))
        if code != 0:
            return NotificationResult(
                channel=self.channel_name,
                success=False,
                detail=f"Feishu API error code={code}: {body.get('msg') or body.get('StatusMessage')}",
            )
        return NotificationResult(channel=self.channel_name, success=True, detail="ok")
