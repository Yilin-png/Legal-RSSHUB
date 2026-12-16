"""Tests for ReaderArchiveStore rolling archive persistence and bootstrap replacement."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from legal_digest.models import DailyDigest, EnrichedRegulation, RawItem
from legal_digest.reader_archive import ArchivedArticle, ArchivedDigest, ReaderArchiveStore


def _make_digest_and_raw(date_str: str, url: str, title: str, fingerprint: str) -> tuple[DailyDigest, list[RawItem]]:
    raw = RawItem(
        item_id="ITEM-001",
        fingerprint=fingerprint,
        feed_id="amac_disciplinary_orgs",
        feed_name="中基协纪律处分决定书（受处分机构）",
        agency="中国证券投资基金业协会",
        feed_category="基金自律与纪律处分",
        priority="high",
        title=title,
        link=url,
        published_at=datetime.fromisoformat(f"{date_str}T01:00:00+00:00"),
        content="纪律处分决定书全文：经查明，该私募管理人存在未按规定备案产品及挪用基金财产等违规事实。",
        is_pdf=True,
        source_type="html_list",
    )
    digest = DailyDigest(
        digest_date=date_str,
        generated_at=f"{date_str} 08:30 CST",
        model_name="gemini-4-hydrogen",
        executive_summary="中基协发布私募机构纪律处分决定书，强化私募合规红线。",
        key_highlights=["撤销违规私募管理人登记"],
        items=[
            EnrichedRegulation(
                item_id="ITEM-001",
                importance="高",
                category="基金自律与纪律处分",
                title=title,
                summary="某私募因未备案及挪用基金财产被撤销管理人登记。",
                compliance_impact="私募管理人需严守资金托管与备案合规底线。",
                tags=["中基协", "纪律处分"],
                link=url,
                agency="中国证券投资基金业协会",
                feed_name="中基协纪律处分决定书（受处分机构）",
                published_date=date_str,
                is_pdf=True,
            )
        ],
        total_new_items=1,
    )
    return digest, [raw]


def test_reader_archive_replaces_bootstrap_and_persists_full_text(tmp_path: Path) -> None:
    archive_file = tmp_path / "reader_archive.json"
    store = ReaderArchiveStore.load(archive_file)
    store.payload.articles.append(
        ArchivedArticle(
            fingerprint="bootstrap-1",
            feed_id="csrc_orders",
            feed_name="证监会令",
            agency="中国证监会",
            category="证券与资本市场",
            title="初始化引导",
            url="https://example.com/bootstrap",
            published_at="2026-12-01T00:00:00+00:00",
            fetched_at="2026-12-01T00:00:00+00:00",
            is_bootstrap=True,
        )
    )
    store.payload.digests.append(
        ArchivedDigest(
            digest_date="2026-12-01",
            generated_at="2026-12-01 08:30 CST",
            markdown="# Bootstrap",
            is_bootstrap=True,
        )
    )
    store.save()

    reloaded = ReaderArchiveStore.load(archive_file)
    now = datetime(2026, 12, 11, 0, 30, tzinfo=UTC)
    digest, raw_items = _make_digest_and_raw(
        "2026-12-11",
        "https://www.amac.org.cn/docs/decision-1.pdf",
        "关于对某私募基金管理人作出纪律处分的决定",
        "fp-amac-1",
    )
    added, total = reloaded.merge_run(
        digest=digest,
        raw_items=raw_items,
        markdown="# 2026-12-11 法规日报\n\n正文",
        now=now,
    )
    reloaded.save()

    assert added == 1
    assert total == 1

    final_store = ReaderArchiveStore.load(archive_file)
    assert len(final_store.payload.articles) == 1
    assert len(final_store.payload.digests) == 1
    article = final_store.payload.articles[0]
    assert article.is_bootstrap is False
    assert article.is_pdf is True
    assert "挪用基金财产" in article.full_text
    assert "合规关注点" in article.summary
    assert final_store.payload.digests[0].digest_date == "2026-12-11"


def test_reader_archive_prunes_expired_articles_and_caps_size(tmp_path: Path) -> None:
    archive_file = tmp_path / "reader_archive.json"
    now = datetime(2026, 12, 11, 0, 30, tzinfo=UTC)
    old_ts = (now - timedelta(days=120)).isoformat()

    store = ReaderArchiveStore.load(archive_file)
    store.payload.articles.append(
        ArchivedArticle(
            fingerprint="old-item",
            feed_id="csrc_orders",
            feed_name="证监会令",
            agency="中国证监会",
            category="证券与资本市场",
            title="过期旧法规",
            url="https://www.csrc.gov.cn/old",
            published_at=old_ts,
            fetched_at=old_ts,
            is_bootstrap=False,
        )
    )

    digest, raw_items = _make_digest_and_raw(
        "2026-12-11",
        "https://www.amac.org.cn/docs/decision-2.pdf",
        "最新纪律处分决定",
        "fp-amac-2",
    )
    added, total = store.merge_run(
        digest=digest,
        raw_items=raw_items,
        markdown="# 2026-12-11 日报",
        now=now,
        retention_days=90,
    )

    assert added == 1
    assert total == 1
    assert [a.fingerprint for a in store.payload.articles] == ["fp-amac-2"]


def test_reader_archive_resolves_raw_item_by_link_when_item_id_unset(tmp_path: Path) -> None:
    archive_file = tmp_path / "reader_archive.json"
    now = datetime(2026, 12, 16, 0, 30, tzinfo=UTC)
    digest, raw_items = _make_digest_and_raw(
        "2026-12-16",
        "https://www.zhonglun.com/research/articles/57044.html",
        "危险作业罪中现实危险的司法边界",
        "fp-zhonglun-57044",
    )
    # Simulate summarizer.py copying items to assign item_id while original raw_items keep item_id=""
    raw_without_id = [
        raw_items[0].model_copy(update={"item_id": "", "feed_id": "web_zhonglun_articles"})
    ]

    store = ReaderArchiveStore.load(archive_file)
    added, total = store.merge_run(
        digest=digest,
        raw_items=raw_without_id,
        markdown="# 2026-12-16 日报",
        now=now,
    )

    assert added == 1
    assert total == 1
    article = store.payload.articles[0]
    assert article.feed_id == "web_zhonglun_articles"
    assert article.fingerprint == "fp-zhonglun-57044"
    assert "挪用基金财产" in article.full_text


def test_reader_archive_merges_full_feed_raw_items_and_upgrades_missing_body(tmp_path: Path) -> None:
    archive_file = tmp_path / "reader_archive.json"
    now = datetime(2026, 12, 16, 0, 30, tzinfo=UTC)

    # Pre-seed an existing AI-summarized article that had a scanned PDF placeholder
    store = ReaderArchiveStore.load(archive_file)
    store.payload.articles.append(
        ArchivedArticle(
            fingerprint="fp-amac-scan",
            feed_id="amac_disciplinary_orgs",
            feed_name="中基协纪律处分决定书（受处分机构）",
            agency="中国证券投资基金业协会",
            category="基金自律与纪律处分",
            importance="高",
            title="纪律处分决定书（某机构）",
            url="https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P0202612110001.pdf",
            published_at="2026-12-11T00:00:00+00:00",
            fetched_at="2026-12-12T00:00:00+00:00",
            summary="已有 AI 摘要",
            compliance_impact="已有合规关注点",
            tags=["纪律处分"],
            full_text=(
                "## 核心要点（AI 摘要）\n\n已有 AI 摘要\n\n"
                "## 原文正文\n\n（扫描版 PDF 原文，暂无可提取文本，请点击原文链接查阅）\n\n"
                "[查看官方原文](https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P0202612110001.pdf)"
            ),
            is_pdf=True,
            is_bootstrap=False,
        )
    )

    upgraded_raw = RawItem(
        fingerprint="fp-amac-scan",
        feed_id="amac_disciplinary_orgs",
        feed_name="中基协纪律处分决定书（受处分机构）",
        agency="中国证券投资基金业协会",
        feed_category="基金自律与纪律处分",
        title="纪律处分决定书（某机构）",
        link="https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P0202612110001.pdf",
        published_at=datetime(2026, 12, 11, 0, 0, tzinfo=UTC),
        content="OCR 识别正文：决定撤销某机构私募基金管理人登记。",
        is_pdf=True,
        source_type="html_list",
    )
    unselected_raw = RawItem(
        fingerprint="fp-kwm-1",
        feed_id="web_kwm_insights",
        feed_name="金杜研究院（官方 RSS）",
        agency="金杜律师事务所",
        feed_category="律所实务解读",
        title="欧盟供应链合规实务指南",
        link="https://www.chinalawinsight.com/2026/11/flr-guide/",
        published_at=datetime(2026, 11, 20, 0, 0, tzinfo=UTC),
        content="完整正文内容：欧盟强迫劳动条例合规指南全文。",
        source_type="rss",
    )

    assert store.needs_enrichment(upgraded_raw) is True
    assert store.needs_enrichment(unselected_raw) is True

    added, total = store.merge_run(
        digest=None,
        raw_items=[],
        markdown="",
        now=now,
        all_raw_items=[upgraded_raw, unselected_raw],
    )

    assert added == 1
    assert total == 2
    by_fp = {a.fingerprint: a for a in store.payload.articles}
    # Existing AI summary/tags preserved while placeholder upgraded with OCR text
    assert by_fp["fp-amac-scan"].summary == "已有 AI 摘要"
    assert by_fp["fp-amac-scan"].tags == ["纪律处分"]
    assert "OCR 识别正文" in by_fp["fp-amac-scan"].full_text
    assert store.needs_enrichment(upgraded_raw) is False
    # Unselected raw feed item archived with exact feed_id and full text
    assert by_fp["fp-kwm-1"].feed_id == "web_kwm_insights"
    assert "## 原文正文" in by_fp["fp-kwm-1"].full_text
    assert "欧盟强迫劳动条例合规指南全文" in by_fp["fp-kwm-1"].full_text
    assert store.needs_enrichment(unselected_raw) is False


