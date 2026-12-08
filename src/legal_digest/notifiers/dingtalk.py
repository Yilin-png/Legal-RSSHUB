"""DingTalk custom robot Webhook notifier with Markdown formatting and optional HMAC signing."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any
from urllib.parse import quote_plus

import httpx

from legal_digest.models import DailyDigest
from legal_digest.notifiers.base import BaseNotifier, NotificationResult, truncate_utf8_bytes

DINGTALK_MAX_BYTES = 18_000  # Leave headroom below DingTalk's 20KB payload ceiling


def compute_dingtalk_sign(timestamp_ms: str, secret: str) -> str:
    """Compute URL-encoded DingTalk custom bot HMAC-SHA256 signature."""
    string_to_sign = f"{timestamp_ms}\n{secret}".encode()
    hmac_code = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    return quote_plus(base64.b64encode(hmac_code).decode("utf-8"))


class DingTalkNotifier(BaseNotifier):
    """Send Markdown digest notifications to a DingTalk group robot."""

    channel_name = "dingtalk"

    def __init__(self, webhook_url: str, secret: str | None = None) -> None:
        self.webhook_url = webhook_url
        self.secret = secret

    def build_signed_url(self, timestamp_ms: str | None = None) -> str:
        """Append `timestamp` and `sign` query params when a signing secret is configured."""
        if not self.secret:
            return self.webhook_url
        ts = timestamp_ms or str(int(time.time() * 1000))
        sign = compute_dingtalk_sign(ts, self.secret)
        sep = "&" if "?" in self.webhook_url else "?"
        return f"{self.webhook_url}{sep}timestamp={ts}&sign={sign}"

    def build_payload(self, digest: DailyDigest) -> dict[str, Any]:
        """Build DingTalk `markdown` message body."""
        title = f"法规与合规日报（{digest.digest_date}）"
        lines = [
            f"### ⚖️ {title}",
            f"> 新增有效动态 **{len(digest.items)}** 条（重点 **{len(digest.high_importance_items)}** 条）",
            "",
            f"**📌 今日监管风向**\n\n{digest.executive_summary}",
            "",
        ]

        if digest.key_highlights:
            lines.append("**🔥 今日必读要点**")
            for idx, hl in enumerate(digest.key_highlights[:5], start=1):
                lines.append(f"{idx}. {hl}")
            lines.append("")

        if digest.items:
            lines.append("**📚 重点动态速览**")
            for item in digest.items[:10]:
                icon = "🔴" if item.importance == "高" else ("🟠" if item.importance == "中" else "🟢")
                lines.append(f"- {icon} **[{item.agency}]** [{item.title}]({item.link})")
            lines.append("")

        footer = ""
        if digest.github_digest_url:
            footer = f"\n\n---\n[📖 点击查看完整 Markdown 日报]({digest.github_digest_url})"

        body = "\n".join(lines).strip()
        if footer:
            max_body_bytes = DINGTALK_MAX_BYTES - len(footer.encode("utf-8"))
            body = truncate_utf8_bytes(body, max_body_bytes, suffix="\n…") + footer
        else:
            body = truncate_utf8_bytes(body, DINGTALK_MAX_BYTES)

        return {
            "msgtype": "markdown",
            "markdown": {
                "title": title,
                "text": body,
            },
        }

    async def send(self, digest: DailyDigest, client: httpx.AsyncClient) -> NotificationResult:
        url = self.build_signed_url()
        payload = self.build_payload(digest)
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        body = resp.json()
        errcode = body.get("errcode", 0)
        if errcode != 0:
            return NotificationResult(
                channel=self.channel_name,
                success=False,
                detail=f"DingTalk API error errcode={errcode}: {body.get('errmsg')}",
            )
        return NotificationResult(channel=self.channel_name, success=True, detail="ok")
