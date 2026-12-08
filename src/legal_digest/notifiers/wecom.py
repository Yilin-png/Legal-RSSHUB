"""WeCom (Enterprise WeChat) group bot Webhook notifier with strict 4096-byte UTF-8 enforcement."""

from __future__ import annotations

from typing import Any

import httpx

from legal_digest.models import DailyDigest
from legal_digest.notifiers.base import BaseNotifier, NotificationResult, truncate_utf8_bytes

WECOM_MAX_BYTES = 4096  # Hard API limit for WeCom markdown.content (UTF-8 bytes)


class WeComNotifier(BaseNotifier):
    """Send Markdown digest notifications to a WeCom group webhook robot."""

    channel_name = "wecom"

    def __init__(self, webhook_url: str) -> None:
        self.webhook_url = webhook_url

    def build_payload(self, digest: DailyDigest) -> dict[str, Any]:
        """Build WeCom `markdown` payload guaranteed <= 4096 UTF-8 bytes."""
        lines = [
            f"### ⚖️ 法规与合规日报（{digest.digest_date}）",
            f"> 有效动态 <font color=\"info\">{len(digest.items)}</font> 条，重点 <font color=\"warning\">{len(digest.high_importance_items)}</font> 条",
            "",
            f"**📌 今日风向**：{digest.executive_summary}",
            "",
        ]

        if digest.key_highlights:
            lines.append("**🔥 必读要点**")
            for idx, hl in enumerate(digest.key_highlights[:4], start=1):
                lines.append(f"{idx}. {hl}")
            lines.append("")

        if digest.items:
            lines.append("**📚 重点速览**")
            for item in digest.items[:8]:
                icon = "🔴" if item.importance == "高" else ("🟠" if item.importance == "中" else "🟢")
                lines.append(f"- {icon} [{item.agency}] [{item.title}]({item.link})")

        footer = (
            f"\n\n> [📖 查看完整 Markdown 日报]({digest.github_digest_url})"
            if digest.github_digest_url
            else ""
        )

        body = "\n".join(lines).strip()
        if footer:
            footer_bytes = len(footer.encode("utf-8"))
            truncated_body = truncate_utf8_bytes(
                body,
                max_bytes=WECOM_MAX_BYTES - footer_bytes,
                suffix="\n…",
            )
            content = truncated_body + footer
        else:
            content = truncate_utf8_bytes(body, max_bytes=WECOM_MAX_BYTES)

        # Final defensive guarantee
        if len(content.encode("utf-8")) > WECOM_MAX_BYTES:
            content = truncate_utf8_bytes(content, max_bytes=WECOM_MAX_BYTES, suffix="…")

        return {
            "msgtype": "markdown",
            "markdown": {"content": content},
        }

    async def send(self, digest: DailyDigest, client: httpx.AsyncClient) -> NotificationResult:
        payload = self.build_payload(digest)
        resp = await client.post(self.webhook_url, json=payload)
        resp.raise_for_status()
        body = resp.json()
        errcode = body.get("errcode", 0)
        if errcode != 0:
            return NotificationResult(
                channel=self.channel_name,
                success=False,
                detail=f"WeCom API error errcode={errcode}: {body.get('errmsg')}",
            )
        return NotificationResult(channel=self.channel_name, success=True, detail="ok")
