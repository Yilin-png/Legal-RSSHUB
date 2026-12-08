"""Tests for YAML feed configuration loading and Pydantic validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from legal_digest.config import FeedConfig, FeedsDocument, RuntimeConfig, load_feeds_document


def test_production_feeds_yaml_is_valid() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    doc = load_feeds_document(repo_root / "config" / "feeds.yaml")

    assert len(doc.feeds) >= 25
    enabled_ids = {f.id for f in doc.enabled_feeds()}

    # Verify core regulators, AMAC, and Red Circle law firms are all represented.
    assert "csrc_orders" in enabled_ids
    assert "nfra_laws" in enabled_ids
    assert "pbc_comm" in enabled_ids
    assert "amac_disciplinary_orgs" in enabled_ids
    assert "amac_disciplinary_persons" in enabled_ids
    assert "amac_rules_private" in enabled_ids
    assert "gov_bmwj" in enabled_ids
    assert "bse_laws" in enabled_ids
    assert "wechat_kwm" in enabled_ids
    assert "wechat_junhe" in enabled_ids
    assert "wechat_zhonglun" in enabled_ids
    assert "web_zhonglun_articles" in enabled_ids

    # Check AMAC disciplinary feeds enable PDF text extraction.
    feeds_by_id = {f.id: f for f in doc.feeds}
    assert feeds_by_id["amac_disciplinary_orgs"].html is not None
    assert feeds_by_id["amac_disciplinary_orgs"].html.fetch_pdf_text is True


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
