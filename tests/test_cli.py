"""End-to-end CLI integration tests (validate-config, run, export-json, notify)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import respx

from legal_digest.cli import main
from legal_digest.models import AnalyzedRegulation, DailyDigestSynthesis

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>中国证监会 - 证监会令</title>
    <item>
      <title>中国证券监督管理委员会令第231号</title>
      <link>https://www.csrc.gov.cn/csrc/c101953/c888888/content.shtml</link>
      <pubDate>Tue, 08 Dec 2026 01:00:00 +0800</pubDate>
      <description><![CDATA[<p>关于强化私募及公募合规风控的新规正式发布。</p>]]></description>
    </item>
  </channel>
</rss>
"""


def _write_test_config(path: Path) -> None:
    path.write_text(
        """
settings:
  timezone: Asia/Shanghai
  default_lookback_hours: 168
  first_run_max_items: 10
feeds:
  - id: csrc_orders
    name: 证监会令
    agency: 中国证监会
    category: 证券与资本市场
    source_type: rsshub
    rsshub_route: /gov/csrc/zfxxgk_zdgk/c101953
    priority: high
    enabled: true
""",
        encoding="utf-8",
    )


def test_cli_validate_config_on_repo_config() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    rc = main(["validate-config", "--config", str(repo_root / "config" / "feeds.yaml")])
    assert rc == 0


def test_cli_full_run_archive_and_deferred_notify(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "feeds.yaml"
    state = tmp_path / "seen_items.json"
    digests_dir = tmp_path / "digests"
    readme = tmp_path / "README.md"
    export_json = tmp_path / "digest.json"

    _write_test_config(cfg)
    readme.write_text(
        "# Legal-RSSHUB\n\n<!-- DIGEST_INDEX_START -->\n<!-- DIGEST_INDEX_END -->\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")
    monkeypatch.setenv("GITHUB_REPOSITORY", "Yilin-png/Legal-RSSHUB")
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://open.feishu.cn/open-apis/bot/v2/hook/test")

    fake_synthesis = DailyDigestSynthesis(
        executive_summary="证监会发布第231号令强化基金合规风控要求。",
        key_highlights=["第231号令明确私募及公募风控底线"],
        items=[
            AnalyzedRegulation(
                item_id="ITEM-001",
                is_relevant=True,
                importance="高",
                category="证券与资本市场",
                title="中国证券监督管理委员会令第231号",
                summary="明确私募及公募合规风控新要求。",
                compliance_impact="基金管理人需在生效前完成内控制度修订。",
                tags=["证监会令", "合规风控"],
            )
        ],
    )

    with respx.mock:
        respx.get("http://127.0.0.1:1200/gov/csrc/zfxxgk_zdgk/c101953").mock(
            return_value=httpx.Response(200, text=SAMPLE_RSS)
        )
        feishu_route = respx.post("https://open.feishu.cn/open-apis/bot/v2/hook/test").mock(
            return_value=httpx.Response(200, json={"code": 0, "msg": "ok"})
        )

        with patch(
            "legal_digest.summarizer.GeminiSummarizer._call_structured",
            return_value=fake_synthesis,
        ):
            rc = main(
                [
                    "run",
                    "--config",
                    str(cfg),
                    "--state-file",
                    str(state),
                    "--digests-dir",
                    str(digests_dir),
                    "--readme",
                    str(readme),
                    "--date",
                    "2026-12-08",
                    "--lookback-hours",
                    "8760",
                    "--skip-notify",
                    "--export-json",
                    str(export_json),
                ]
            )
            assert rc == 0

        # Verify archive, README index, state store, and exported JSON.
        digest_md = (digests_dir / "2026-12-08.md").read_text(encoding="utf-8")
        assert "中国证券监督管理委员会令第231号" in digest_md
        assert "https://www.csrc.gov.cn/csrc/c101953/c888888/content.shtml" in digest_md

        readme_text = readme.read_text(encoding="utf-8")
        assert "[2026-12-08](digests/2026-12-08.md)" in readme_text

        saved_state = json.loads(state.read_text(encoding="utf-8"))
        assert len(saved_state["seen"]) == 1
        assert export_json.exists()
        assert not feishu_route.called

        # Now run deferred notify step (simulating post-git-push notification).
        rc_notify = main(["notify", "--digest-json", str(export_json), "--strict"])
        assert rc_notify == 0
        assert feishu_route.called
