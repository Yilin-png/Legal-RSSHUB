"""Tests for Feishu, DingTalk, and WeCom webhook signing, payload limits, and fault isolation."""

from __future__ import annotations

import base64
import hashlib
import hmac
from urllib.parse import quote_plus

import httpx
import respx

from legal_digest.config import RuntimeConfig
from legal_digest.models import DailyDigest, EnrichedRegulation
from legal_digest.notifiers import (
    DingTalkNotifier,
    FeishuNotifier,
    WeComNotifier,
    build_notifiers,
    dispatch_notifications,
)
from legal_digest.notifiers.base import truncate_utf8_bytes
from legal_digest.notifiers.dingtalk import compute_dingtalk_sign
from legal_digest.notifiers.feishu import compute_feishu_sign
from legal_digest.notifiers.wecom import WECOM_MAX_BYTES


def _sample_digest(num_items: int = 2, long_summary: bool = False) -> DailyDigest:
    items = [
        EnrichedRegulation(
            item_id=f"ITEM-{i:03d}",
            importance="高" if i == 1 else "中",
            category="证券与资本市场",
            title=f"关于规范金融市场合规经营的第{i}号监管公告" + ("长标题测试" * 15 if long_summary else ""),
            summary="核心摘要内容" * (40 if long_summary else 3),
            compliance_impact="合规影响说明",
            tags=["监管"],
            link=f"https://example.gov.cn/doc/{i}",
            agency="中国证监会",
            feed_name="证监会公告",
            published_date="2026-12-08",
        )
        for i in range(1, num_items + 1)
    ]
    return DailyDigest(
        digest_date="2026-12-08",
        generated_at="2026-12-08 08:30 CST",
        model_name="gemini-4-hydrogen",
        executive_summary="综述内容" * (120 if long_summary else 5),
        key_highlights=["重点一" * (30 if long_summary else 2)],
        items=items,
        github_digest_url="https://github.com/Yilin-png/Legal-RSSHUB/blob/main/digests/2026-12-08.md",
    )


def test_feishu_sign_and_card_payload() -> None:
    ts = "1733617800"
    secret = "test_feishu_secret"
    expected = base64.b64encode(
        hmac.new(f"{ts}\n{secret}".encode(), digestmod=hashlib.sha256).digest()
    ).decode("utf-8")
    assert compute_feishu_sign(ts, secret) == expected

    notifier = FeishuNotifier("https://open.feishu.cn/open-apis/bot/v2/hook/abc", secret=secret)
    payload = notifier.build_payload(_sample_digest(), timestamp=ts)
    assert payload["msg_type"] == "interactive"
    assert payload["timestamp"] == ts
    assert payload["sign"] == expected
    assert payload["card"]["header"]["template"] == "red"


def test_dingtalk_sign_and_url() -> None:
    ts_ms = "1733617800000"
    secret = "SEC_test_secret"
    expected = quote_plus(
        base64.b64encode(
            hmac.new(
                secret.encode("utf-8"),
                f"{ts_ms}\n{secret}".encode(),
                digestmod=hashlib.sha256,
            ).digest()
        ).decode("utf-8")
    )
    assert compute_dingtalk_sign(ts_ms, secret) == expected

    notifier = DingTalkNotifier("https://oapi.dingtalk.com/robot/send?access_token=xyz", secret=secret)
    signed_url = notifier.build_signed_url(timestamp_ms=ts_ms)
    assert f"&timestamp={ts_ms}&sign={expected}" in signed_url


def test_wecom_enforces_4096_utf8_byte_limit_without_corrupting_chinese() -> None:
    notifier = WeComNotifier("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test")
    payload = notifier.build_payload(_sample_digest(num_items=10, long_summary=True))
    content = payload["markdown"]["content"]
    encoded = content.encode("utf-8")
    assert len(encoded) <= WECOM_MAX_BYTES
    # Ensure valid UTF-8 roundtrip and footer link preserved.
    assert encoded.decode("utf-8") == content
    assert "digests/2026-12-08.md" in content


def test_truncate_utf8_bytes_boundary() -> None:
    chinese = "法" * 100  # 300 bytes
    out = truncate_utf8_bytes(chinese, max_bytes=20, suffix="…")
    assert len(out.encode("utf-8")) <= 20
    assert out.endswith("…")


async def test_dispatch_notifications_isolates_channel_errors() -> None:
    runtime = RuntimeConfig(
        feishu_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/ok",
        dingtalk_webhook_url="https://oapi.dingtalk.com/robot/send?access_token=fail",
        wecom_webhook_url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=ok",
    )
    notifiers = build_notifiers(runtime)
    assert len(notifiers) == 3

    with respx.mock:
        respx.post("https://open.feishu.cn/open-apis/bot/v2/hook/ok").mock(
            return_value=httpx.Response(200, json={"code": 0, "msg": "success"})
        )
        respx.post("https://oapi.dingtalk.com/robot/send?access_token=fail").mock(
            return_value=httpx.Response(200, json={"errcode": 310000, "errmsg": "sign mismatch"})
        )
        respx.post("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=ok").mock(
            return_value=httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})
        )

        async with httpx.AsyncClient() as client:
            results = await dispatch_notifications(notifiers, _sample_digest(), client=client)

    by_channel = {r.channel: r for r in results}
    assert by_channel["feishu"].success is True
    assert by_channel["dingtalk"].success is False
    assert "310000" in by_channel["dingtalk"].detail
    assert by_channel["wecom"].success is True
