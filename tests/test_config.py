"""Tests for YAML feed configuration loading and Pydantic validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from legal_digest.config import (
    FeedConfig,
    FeedsDocument,
    JsonListConfig,
    RuntimeConfig,
    load_feeds_document,
)


def test_production_feeds_yaml_is_valid() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    doc = load_feeds_document(repo_root / "config" / "feeds.yaml")

    assert len(doc.feeds) >= 35
    enabled_ids = {f.id for f in doc.enabled_feeds()}
    assert len(enabled_ids) == 33

    # Verify core regulators, AMAC, SAMR, BSE, and 8 Red Circle official websites are enabled.
    assert "csrc_orders" in enabled_ids
    assert "nfra_laws" in enabled_ids
    assert "pbc_comm" in enabled_ids
    assert "amac_disciplinary_orgs" in enabled_ids
    assert "amac_disciplinary_persons" in enabled_ids
    assert "amac_rules_private" in enabled_ids
    assert "gov_bmwj" in enabled_ids
    assert "samr_laws_dept" in enabled_ids
    assert "samr_antitrust" in enabled_ids
    assert "bse_laws" in enabled_ids
    assert "bse_regulations" in enabled_ids
    for web_id in (
        "web_kwm_insights",
        "web_junhe_updates",
        "web_zhonglun_articles",
        "web_glo_research",
        "web_hankun_insights",
        "web_haiwen_articles",
        "web_tongshang_research",
        "web_fangda_insights",
    ):
        assert web_id in enabled_ids

    # All 9 Sogou WeChat routes are disabled by default (TCaptcha on CI IPs).
    feeds_by_id = {f.id: f for f in doc.feeds}
    for wechat_id in (
        "wechat_kwm",
        "wechat_junhe",
        "wechat_zhonglun",
        "wechat_glo",
        "wechat_hankun",
        "wechat_fangda",
        "wechat_haiwen",
        "wechat_jingtian",
        "wechat_tongshang",
    ):
        assert feeds_by_id[wechat_id].enabled is False

    # Check source types and AMAC disciplinary PDF extraction.
    assert feeds_by_id["amac_disciplinary_orgs"].html is not None
    assert feeds_by_id["amac_disciplinary_orgs"].html.fetch_pdf_text is True
    assert feeds_by_id["amac_rules_private"].source_type == "json_list"
    assert feeds_by_id["bse_laws"].source_type == "json_list"
    assert feeds_by_id["samr_laws_dept"].source_type == "json_list"
    assert feeds_by_id["web_kwm_insights"].source_type == "rss"
    assert feeds_by_id["web_fangda_insights"].source_type == "sitemap"


def test_feed_config_endpoint_validation() -> None:
    with pytest.raises(ValidationError):
        FeedConfig(
            id="bad_rsshub",
            name="Bad",
            agency="Test",
            category="综合宏观政策",
            source_type="rsshub",
            rsshub_route="missing-leading-slash",
        )

    with pytest.raises(ValidationError):
        FeedConfig(
            id="bad_html",
            name="Bad HTML",
            agency="Test",
            category="综合宏观政策",
            source_type="html_list",
            url="ftp://invalid.example.com",
        )

    with pytest.raises(ValidationError):
        FeedConfig(
            id="missing_json_cfg",
            name="Missing JSON",
            agency="Test",
            category="综合宏观政策",
            source_type="json_list",
            url="https://example.com/api",
        )

    with pytest.raises(ValidationError):
        JsonListConfig(items_path="data.items", title_field="title")

    sitemap_feed = FeedConfig(
        id="ok_sitemap",
        name="Sitemap Feed",
        agency="Test",
        category="律所实务解读",
        source_type="sitemap",
        url="https://example.com/sitemap.xml",
    )
    assert sitemap_feed.sitemap is not None


def test_duplicate_feed_ids_rejected() -> None:
    feed = FeedConfig(
        id="dup",
        name="Feed 1",
        agency="A",
        category="综合宏观政策",
        source_type="rss",
        url="https://example.com/feed.xml",
    )
    with pytest.raises(ValidationError, match="Duplicate feed id"):
        FeedsDocument(feeds=[feed, feed.model_copy()])


def test_runtime_config_github_digest_url() -> None:
    rt = RuntimeConfig(github_repository="Yilin-png/Legal-RSSHUB", github_branch="main")
    assert (
        rt.build_digest_github_url("2026-12-08")
        == "https://github.com/Yilin-png/Legal-RSSHUB/blob/main/digests/2026-12-08.md"
    )
    assert RuntimeConfig().build_digest_github_url("2026-12-08") is None
