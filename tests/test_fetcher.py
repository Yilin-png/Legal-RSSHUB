"""Tests for RSS parsing, AMAC/law-firm HTML scraping, PDF extraction, and fault isolation."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import respx

from legal_digest.config import FeedConfig, GlobalSettings, HtmlSelectorConfig
from legal_digest.fetcher import (
    clean_html_to_text,
    enrich_new_items,
    extract_pdf_text,
    fetch_all_feeds,
    parse_html_list_items,
    parse_rss_items,
)

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>中国证监会 - 证监会令</title>
    <item>
      <title>中国证券监督管理委员会令第230号</title>
      <link>https://www.csrc.gov.cn/csrc/c101953/c9999999/content.shtml</link>
      <pubDate>Mon, 07 Dec 2026 08:00:00 +0800</pubDate>
      <description><![CDATA[<p>为进一步规范证券市场行为，<strong>自2027年1月1日起施行</strong>。</p><script>alert(1)</script>]]></description>
    </item>
  </channel>
</rss>
"""

SAMPLE_AMAC_HTML = """<!doctype html>
<html>
<body>
  <nav><ul><li><a href="/index.html">首页</a></li></ul></nav>
  <ul class="news-list">
    <li>
      <a href="./202612/P020261204615439803607.pdf">纪律处分决定书（某私募基金管理有限公司）</a>
      <span>2026-12-04</span>
    </li>
    <li>
      <a href="./202612/t20261203_99999.html">纪律处分决定书（测试投资管理有限公司）</a>
      <span>2026-12-03</span>
    </li>
  </ul>
</body>
</html>
"""


def _build_minimal_pdf_bytes(text: str) -> bytes:
    """Create a tiny valid 1-page PDF containing ASCII text for extraction tests."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        b"4 0 obj << /Length " + str(len(stream)).encode() + b" >> stream\n" + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(
        f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(out)


def test_clean_html_to_text_removes_scripts_and_truncates() -> None:
    cleaned = clean_html_to_text("<div><p>第一段</p><script>bad()</script><p>第二段</p></div>", max_chars=20)
    assert "bad()" not in cleaned
    assert "第一段" in cleaned


def test_parse_rss_items() -> None:
    feed = FeedConfig(
        id="csrc_orders",
        name="证监会令",
        agency="中国证监会",
        category="证券与资本市场",
        source_type="rsshub",
        rsshub_route="/gov/csrc/zfxxgk_zdgk/c101953",
        priority="high",
    )
    now = datetime(2026, 12, 8, 0, 30, tzinfo=UTC)
    items = parse_rss_items(SAMPLE_RSS, feed=feed, settings=GlobalSettings(), now=now)
    assert len(items) == 1
    assert items[0].title == "中国证券监督管理委员会令第230号"
    assert "自2027年1月1日起施行" in items[0].content
    assert "alert" not in items[0].content
    assert items[0].published_at is not None


def test_parse_amac_html_list_and_pdf_flag() -> None:
    feed = FeedConfig(
        id="amac_disciplinary_orgs",
        name="中基协纪律处分（受处分机构）",
        agency="中国证券投资基金业协会",
        category="基金自律与纪律处分",
        source_type="html_list",
        url="https://www.amac.org.cn/zlgl/jlcf/scfjg/",
        html=HtmlSelectorConfig(
            item_selector="li, tr",
            link_include_pattern=r"(t\d{8}_\d+\.html|P\d{10,}\.pdf)",
            fetch_detail=True,
            fetch_pdf_text=True,
        ),
    )
    now = datetime(2026, 12, 8, 0, 30, tzinfo=UTC)
    items = parse_html_list_items(
        SAMPLE_AMAC_HTML,
        base_url="https://www.amac.org.cn/zlgl/jlcf/scfjg/",
        feed=feed,
        settings=GlobalSettings(),
        now=now,
    )
    assert len(items) == 2
    assert items[0].is_pdf is True
    assert items[0].link == "https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P020261204615439803607.pdf"
    assert items[1].is_pdf is False


def test_extract_pdf_text_minimal_pdf() -> None:
    pdf_bytes = _build_minimal_pdf_bytes("AMAC Disciplinary Sanction Case 2026")
    extracted = extract_pdf_text(pdf_bytes)
    assert "AMAC Disciplinary Sanction Case 2026" in extracted


async def test_fetch_all_feeds_fault_isolation_and_enrichment() -> None:
    settings = GlobalSettings(max_concurrency=2)
    now = datetime(2026, 12, 8, 0, 30, tzinfo=UTC)

    ok_feed = FeedConfig(
        id="csrc_orders",
        name="证监会令",
        agency="中国证监会",
        category="证券与资本市场",
        source_type="rsshub",
        rsshub_route="/gov/csrc/zfxxgk_zdgk/c101953",
    )
    failing_feed = FeedConfig(
        id="broken_feed",
        name="异常源",
        agency="测试",
        category="综合宏观政策",
        source_type="rsshub",
        rsshub_route="/gov/broken",
    )
    amac_feed = FeedConfig(
        id="amac_disciplinary_orgs",
        name="中基协纪律处分",
        agency="中国证券投资基金业协会",
        category="基金自律与纪律处分",
        source_type="html_list",
        url="https://www.amac.org.cn/zlgl/jlcf/scfjg/",
        html=HtmlSelectorConfig(
            item_selector="li",
            link_include_pattern=r"(t\d{8}_\d+\.html|P\d{10,}\.pdf)",
            content_selector=".TRS_Editor",
            fetch_detail=True,
            fetch_pdf_text=True,
        ),
    )

    pdf_bytes = _build_minimal_pdf_bytes("Disciplinary Violation: Unregistered Private Fund")
    detail_html = "<html><body><div class='TRS_Editor'><p>决定对其作出公开谴责的纪律处分。</p></div></body></html>"

    with respx.mock:
        respx.get("http://127.0.0.1:1200/gov/csrc/zfxxgk_zdgk/c101953").mock(
            return_value=httpx.Response(200, text=SAMPLE_RSS)
        )
        respx.get("http://127.0.0.1:1200/gov/broken").mock(
            return_value=httpx.Response(404, text="Not Found")
        )
        respx.get("https://www.amac.org.cn/zlgl/jlcf/scfjg/").mock(
            return_value=httpx.Response(200, text=SAMPLE_AMAC_HTML)
        )
        respx.get(
            "https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P020261204615439803607.pdf"
        ).mock(return_value=httpx.Response(200, content=pdf_bytes))
        respx.get(
            "https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/t20261203_99999.html"
        ).mock(return_value=httpx.Response(200, text=detail_html))

        async with httpx.AsyncClient() as client:
            results = await fetch_all_feeds(
                feeds=[ok_feed, failing_feed, amac_feed],
                rsshub_base_url="http://127.0.0.1:1200",
                settings=settings,
                now=now,
                client=client,
            )
            assert [r.status for r in results] == ["ok", "error", "ok"]
            assert results[0].fetched_count == 1
            assert results[2].fetched_count == 2

            enriched = await enrich_new_items(
                items=results[2].items,
                feeds_by_id={amac_feed.id: amac_feed},
                settings=settings,
                client=client,
            )
            assert "Unregistered Private Fund" in enriched[0].content
            assert "公开谴责" in enriched[1].content
