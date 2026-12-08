"""Tests for Markdown daily digest rendering and idempotent README.md index updates."""

from __future__ import annotations

from pathlib import Path

from legal_digest.models import DailyDigest, EnrichedRegulation, FeedFetchResult
from legal_digest.renderer import (
    INDEX_END_MARKER,
    INDEX_START_MARKER,
    render_digest_markdown,
    update_readme_index,
)


def _sample_digest(digest_date: str = "2026-12-08") -> DailyDigest:
    return DailyDigest(
        digest_date=digest_date,
        generated_at=f"{digest_date} 08:30 CST",
        model_name="gemini-4-hydrogen",
        executive_summary="今日证监会、中基协与红圈律所分别聚焦私募合规检查与新规解读。",
        key_highlights=["中基协公开谴责两家私募管理人", "君合发布金融资管合规评析"],
        items=[
            EnrichedRegulation(
                item_id="ITEM-001",
                importance="高",
                category="基金自律与纪律处分",
                title="纪律处分决定书（示例私募基金管理有限公司）",
                summary="因关联交易未披露及内控缺失，被中基协撤销管理人登记。",
                compliance_impact="私募管理人需完善关联交易披露及内控台账。",
                tags=["中基协", "纪律处分"],
                link="https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P020261204.pdf",
                agency="中国证券投资基金业协会",
                feed_name="中基协纪律处分（受处分机构）",
                published_date="2026-12-04",
                is_pdf=True,
            ),
            EnrichedRegulation(
                item_id="ITEM-002",
                importance="中",
                category="律所实务解读",
                title="私募基金退出清算僵局的司法救济路径",
                summary="系统梳理合伙型私募基金清算僵局下的法院强制清算实务要点。",
                compliance_impact="管理人可在合伙协议中提前完善清算表决兜底机制。",
                tags=["私募基金", "强制清算"],
                link="https://www.zhonglun.com/research/articles/123",
                agency="中伦律师事务所",
                feed_name="中伦专业文章",
                published_date="2026-12-07",
                is_pdf=False,
            ),
        ],
        filtered_out_count=1,
        total_new_items=3,
        fetch_results=[
            FeedFetchResult(
                feed_id="amac_disciplinary_orgs",
                feed_name="中基协纪律处分（受处分机构）",
                agency="中国证券投资基金业协会",
                source_type="html_list",
                status="ok",
                fetched_count=5,
                new_count=1,
                duration_ms=420,
            ),
            FeedFetchResult(
                feed_id="wechat_kwm",
                feed_name="金杜研究院",
                agency="金杜律师事务所",
                source_type="rsshub",
                status="error",
                fetched_count=0,
                duration_ms=1200,
                error="HTTPStatusError: 503",
            ),
        ],
    )


def test_render_digest_markdown_sections_and_health_table() -> None:
    md = render_digest_markdown(_sample_digest())
    assert "# 法规与合规动态日报（2026-12-08）" in md
    assert "## 🚨 重点关注（高优先级）" in md
    assert "### 基金自律与纪律处分（1）" in md
    assert "### 律所实务解读（1）" in md
    assert "`[PDF]`" in md
    assert "<details>" in md
    assert "HTTPStatusError: 503" in md


def test_update_readme_index_is_idempotent_and_sorted(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text(
        f"# Demo\n\n{INDEX_START_MARKER}\n| 日期 | 动态统计 | 今日监管风向速览 |\n| --- | :---: | --- |\n{INDEX_END_MARKER}\n",
        encoding="utf-8",
    )

    update_readme_index(readme, _sample_digest("2026-12-07"), max_entries=2)
    update_readme_index(readme, _sample_digest("2026-12-08"), max_entries=2)
    # Re-running for the same date must not duplicate the row.
    updated = update_readme_index(readme, _sample_digest("2026-12-08"), max_entries=2)

    assert updated.count("[2026-12-08]") == 1
    assert updated.index("[2026-12-08]") < updated.index("[2026-12-07]")

    # Adding a third date respects max_entries=2.
    updated2 = update_readme_index(readme, _sample_digest("2026-12-09"), max_entries=2)
    assert "[2026-12-09]" in updated2
    assert "[2026-12-08]" in updated2
    assert "[2026-12-07]" not in updated2
