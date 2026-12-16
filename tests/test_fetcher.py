"""Tests for RSS parsing, HTML/JSON/sitemap scraping, PDF extraction, and fault isolation."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import httpx
import respx

from legal_digest.config import (
    FeedConfig,
    GlobalSettings,
    HtmlSelectorConfig,
    JsonListConfig,
    SitemapConfig,
)
from legal_digest.fetcher import (
    SCANNED_PDF_FALLBACK_TEXT,
    clean_html_to_text,
    enrich_new_items,
    extract_pdf_text,
    fetch_all_feeds,
    fetch_single_feed,
    parse_date_string,
    parse_html_list_items,
    parse_json_list_items,
    parse_rss_items,
    parse_sitemap_items,
)
from legal_digest.models import RawItem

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
    """Create a tiny valid 1-page PDF containing ASCII text (or empty stream for scanned PDFs)."""
    if text:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode("latin-1")
    else:
        stream = b""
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
    assert cleaned == "第一段\n第二段"


def test_clean_html_to_text_keeps_inline_spans_on_same_line() -> None:
    amac_editor = (
        '<div class="TRS_Editor">'
        "<p>中基协字〔<span>2026</span>〕<span>4</span><span>18</span>号</p>"
        "<p>关于发布<span>《私募证券投资基金运作指引》</span>的通知</p>"
        "</div>"
    )
    cleaned = clean_html_to_text(amac_editor)
    assert cleaned == "中基协字〔2026〕418号\n关于发布《私募证券投资基金运作指引》的通知"


def test_parse_date_string_mdy_and_url_priority() -> None:
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)

    glo_dt = parse_date_string("12/10 2026", tz=tz, now=now)
    assert glo_dt is not None
    assert glo_dt.astimezone(tz).strftime("%Y-%m-%d") == "2026-12-10"

    # URL YYYYMMDD (2025-10-29) must win over short MM-DD ("10-29") year guessing (2026-10-29).
    feed = FeedConfig(
        id="amac_test",
        name="AMAC",
        agency="AMAC",
        category="基金自律与纪律处分",
        source_type="html_list",
        url="https://www.amac.org.cn/xwfb/tzgg/",
        html=HtmlSelectorConfig(item_selector="li", date_selector="i"),
    )
    html = (
        '<ul><li><a href="/xwfb/tzgg/202510/t20251029_27002.html">历史公告标题示例</a><i>10-29</i></li>'
        '<li><a href="/zlgl/jlcf/scfjg/202511/P020251105123456.pdf">历史纪律处分决定书</a><i>11-05</i></li></ul>'
    )
    items = parse_html_list_items(
        html,
        base_url="https://www.amac.org.cn/xwfb/tzgg/",
        feed=feed,
        settings=GlobalSettings(),
        now=now,
    )
    assert len(items) == 2
    assert items[0].published_at is not None
    assert items[0].published_at.astimezone(tz).strftime("%Y-%m-%d") == "2025-10-29"
    assert items[1].published_at is not None
    assert items[1].published_at.astimezone(tz).strftime("%Y-%m-%d") == "2025-11-05"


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


def test_parse_html_container_is_link_hankun() -> None:
    feed = FeedConfig(
        id="web_hankun_insights",
        name="汉坤专业文章",
        agency="汉坤律师事务所",
        category="律所实务解读",
        source_type="html_list",
        url="https://www.hankunlaw.com/portal/list/index/id/8.html",
        html=HtmlSelectorConfig(
            item_selector="div.list.mt30 > a.item",
            title_selector=".t",
            link_selector="a",
            date_selector=".date",
            link_include_pattern=r"/portal/article/index/cid/8/id/\d+\.html",
        ),
    )
    html = (
        '<div class="list mt30">'
        '<a class="item" href="/portal/article/index/cid/8/id/17481.html">'
        '<div class="t">税务行政复议新规十问十答</div>'
        '<div class="date">2026-12-01</div>'
        "</a></div>"
    )
    now = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    items = parse_html_list_items(
        html,
        base_url="https://www.hankunlaw.com/portal/list/index/id/8.html",
        feed=feed,
        settings=GlobalSettings(),
        now=now,
    )
    assert len(items) == 1
    assert items[0].title == "税务行政复议新规十问十答"
    assert items[0].link == "https://www.hankunlaw.com/portal/article/index/cid/8/id/17481.html"
    assert items[0].published_at is not None
    assert items[0].published_at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d") == "2026-12-01"


def test_parse_html_document_write_unwrap_tongshang() -> None:
    inner_html = (
        '<div class="list"><ul class="cf"><li>'
        '<a href="/Content/2026/12-07/0920110044.html">'
        '<dl><dt><i>2026-12-07</i></dt><dd><div class="txt">上市公司股份代持合规要点评析</div></dd></dl>'
        "</a></li></ul></div>"
    )
    js_payload = f"document.write({json.dumps(inner_html)});"
    feed = FeedConfig(
        id="web_tongshang_research",
        name="通商研究",
        agency="通商律师事务所",
        category="律所实务解读",
        source_type="html_list",
        url="https://www.tongshang.com/TemResolve/?TemPresolveId=32",
        html=HtmlSelectorConfig(
            item_selector="ul.cf > li",
            title_selector=".txt",
            link_selector="a",
            date_selector="dt i",
            link_include_pattern=r"/Content/\d{4}/",
            base_url="https://www.tongshang.com/",
            document_write_unwrap=True,
        ),
    )
    now = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    items = parse_html_list_items(
        js_payload,
        base_url="https://www.tongshang.com/TemResolve/?TemPresolveId=32",
        feed=feed,
        settings=GlobalSettings(),
        now=now,
    )
    assert len(items) == 1
    assert items[0].title == "上市公司股份代持合规要点评析"
    assert items[0].link == "https://www.tongshang.com/Content/2026/12-07/0920110044.html"


def test_parse_json_list_amac_bse_and_samr() -> None:
    now = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    tz = ZoneInfo("Asia/Shanghai")

    # 1. AMAC rules JSON API
    amac_feed = FeedConfig(
        id="amac_rules_public",
        name="中基协自律规则（公募基金）",
        agency="中国证券投资基金业协会",
        category="基金自律与纪律处分",
        source_type="json_list",
        url="https://fg.amac.org.cn/portal/ESSearch/wcmPolicy/getPolicyDataByProgram_v2",
        json_list=JsonListConfig(
            items_path="data.data.policyRulesVos",
            title_field="docTitle",
            link_fields=["docPubUrl"],
            date_field="lawPromTime",
            base_url="https://fg.amac.org.cn/",
        ),
    )
    amac_json = json.dumps(
        {
            "data": {
                "data": {
                    "policyRulesVos": [
                        {
                            "docTitle": "公开募集证券投资基金投资者适当性管理细则",
                            "docPubUrl": "/governmentrules_3854/zcgz_zlgz/202606/t20260616_27839.html",
                            "lawPromTime": "2026-06-12",
                        }
                    ]
                }
            }
        }
    )
    amac_items = parse_json_list_items(
        amac_json,
        base_url=amac_feed.url or "",
        feed=amac_feed,
        settings=GlobalSettings(),
        now=now,
    )
    assert len(amac_items) == 1
    assert amac_items[0].link == "https://fg.amac.org.cn/governmentrules_3854/zcgz_zlgz/202606/t20260616_27839.html"
    assert amac_items[0].published_at is not None
    assert amac_items[0].published_at.astimezone(tz).strftime("%Y-%m-%d") == "2026-06-12"

    # 2. BSE JSONP with numeric index path `0.data.content` and `link_fields` fallback
    bse_feed = FeedConfig(
        id="bse_regulations",
        name="北交所部门规章",
        agency="北京证券交易所",
        category="证券与资本市场",
        source_type="json_list",
        url="https://www.bse.cn/info/listse.do",
        json_list=JsonListConfig(
            method="POST",
            jsonp_strip=True,
            items_path="0.data.content",
            title_field="title",
            link_fields=["fileUrl", "linkUrl", "htmlUrl"],
            date_field="publishDate",
            base_url="https://www.bse.cn",
        ),
    )
    bse_jsonp = (
        "null("
        + json.dumps(
            [
                {
                    "data": {
                        "content": [
                            {
                                "title": "【证监会令第230号】上市公司重大资产重组管理办法",
                                "fileUrl": "/uploads/6/file/public/202505/rule.pdf",
                                "linkUrl": "",
                                "htmlUrl": "/rule/123.html",
                                "publishDate": "2025-05-16",
                            },
                            {
                                "title": "北交所上市审核业务指引（无PDF附件）",
                                "fileUrl": "",
                                "linkUrl": "",
                                "htmlUrl": "/rule/456.html",
                                "publishDate": "2025-05-20",
                            },
                        ]
                    }
                }
            ]
        )
        + ")"
    )
    bse_items = parse_json_list_items(
        bse_jsonp,
        base_url="https://www.bse.cn/info/listse.do",
        feed=bse_feed,
        settings=GlobalSettings(),
        now=now,
    )
    assert len(bse_items) == 2
    assert bse_items[0].is_pdf is True
    assert bse_items[0].link == "https://www.bse.cn/uploads/6/file/public/202505/rule.pdf"
    assert bse_items[1].is_pdf is False
    assert bse_items[1].link == "https://www.bse.cn/rule/456.html"

    # 3. SAMR HTML-in-JSON
    samr_feed = FeedConfig(
        id="samr_laws_dept",
        name="市监总局法规司法规文件",
        agency="国家市场监督管理总局",
        category="市场监管与反垄断",
        source_type="json_list",
        url="https://www.samr.gov.cn/api-gateway/jpaas-publish-server/front/page/build/unit",
        json_list=JsonListConfig(
            html_field="data.html",
            base_url="https://www.samr.gov.cn/",
            html=HtmlSelectorConfig(
                item_selector="li",
                link_include_pattern=r"/zw/zfxxgk/fdzdgknr/fgs/art/\d{4}/art_.*\.html",
            ),
        ),
    )
    samr_json = json.dumps(
        {
            "data": {
                "html": (
                    '<ul><li><a href="/zw/zfxxgk/fdzdgknr/fgs/art/2026/art_9689.html">'
                    "涉企收费违法行为处理办法</a><span>2026-12-04</span></li></ul>"
                )
            }
        }
    )
    samr_items = parse_json_list_items(
        samr_json,
        base_url=samr_feed.url or "",
        feed=samr_feed,
        settings=GlobalSettings(),
        now=now,
    )
    assert len(samr_items) == 1
    assert samr_items[0].title == "涉企收费违法行为处理办法"
    assert samr_items[0].link == "https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/fgs/art/2026/art_9689.html"


async def test_fetch_single_feed_json_list_repeated_form_data() -> None:
    now = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    bse_feed = FeedConfig(
        id="bse_laws",
        name="北交所法律法规",
        agency="北京证券交易所",
        category="证券与资本市场",
        source_type="json_list",
        url="https://www.bse.cn/info/listse.do",
        json_list=JsonListConfig(
            method="POST",
            form_data={
                "page": "0",
                "pageSize": "15",
                "needFields[]": ["infoId", "title", "fileUrl"],
                "nodeIds[]": ["3217"],
            },
            jsonp_strip=True,
            items_path="0.data.content",
            title_field="title",
            link_fields=["fileUrl"],
            date_field="publishDate",
            base_url="https://www.bse.cn",
        ),
    )
    bse_jsonp = (
        "null("
        + json.dumps(
            [
                {
                    "data": {
                        "content": [
                            {
                                "title": "中华人民共和国公司法",
                                "fileUrl": "/uploads/6/file/public/202412/company_law.pdf",
                                "publishDate": "2023-12-29",
                            }
                        ]
                    }
                }
            ]
        )
        + ")"
    )
    with respx.mock:
        route = respx.post("https://www.bse.cn/info/listse.do").mock(
            return_value=httpx.Response(200, text=bse_jsonp)
        )
        async with httpx.AsyncClient() as client:
            res = await fetch_single_feed(
                client=client,
                feed=bse_feed,
                rsshub_base_url="http://127.0.0.1:1200",
                settings=GlobalSettings(),
                now=now,
            )
    assert res.status == "ok"
    assert res.fetched_count == 1
    body = route.calls.last.request.content.decode("utf-8")
    assert "needFields%5B%5D=infoId&needFields%5B%5D=title&needFields%5B%5D=fileUrl" in body
    assert "nodeIds%5B%5D=3217" in body


async def test_parse_sitemap_and_detail_enrichment_fangda() -> None:
    now = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    feed = FeedConfig(
        id="web_fangda_insights",
        name="方达洞见",
        agency="方达律师事务所",
        category="律所实务解读",
        source_type="sitemap",
        url="https://www.fangdalaw.com/sitemap.xml",
        max_items=2,
        sitemap=SitemapConfig(
            link_include_pattern=r"/content/details32_\d+\.html",
            title_strip_suffix="_文章_洞察_方达律师事务所",
            content_selector=".edit_con_original",
            fetch_detail=True,
        ),
    )
    sitemap_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.fangdalaw.com//content/details32_9500.html</loc>
        <lastmod>2026-11-01</lastmod>
      </url>
      <url>
        <loc>https://www.fangdalaw.com/about.html</loc>
        <lastmod>2026-12-10</lastmod>
      </url>
      <url>
        <loc>https://www.fangdalaw.com//content/details32_9569.html</loc>
        <lastmod>2026-12-08</lastmod>
      </url>
      <url>
        <loc>https://www.fangdalaw.com/content/details32_9550.html</loc>
        <lastmod>2026-12-02</lastmod>
      </url>
    </urlset>
    """
    items = parse_sitemap_items(sitemap_xml, feed=feed, settings=GlobalSettings(), now=now)
    assert len(items) == 2
    assert items[0].link == "https://www.fangdalaw.com/content/details32_9569.html"
    assert items[1].link == "https://www.fangdalaw.com/content/details32_9550.html"

    detail_html = (
        "<html><head><title>医药BD合作之争议全景透视（二）_文章_洞察_方达律师事务所</title></head>"
        '<body><div class="edit_con_original"><p>正文第一段内容。</p></div></body></html>'
    )
    with respx.mock:
        respx.get("https://www.fangdalaw.com/content/details32_9569.html").mock(
            return_value=httpx.Response(200, text=detail_html)
        )
        async with httpx.AsyncClient() as client:
            enriched = await enrich_new_items(
                items=[items[0]],
                feeds_by_id={feed.id: feed},
                settings=GlobalSettings(),
                client=client,
            )
    assert enriched[0].title == "医药BD合作之争议全景透视（二）"
    assert "正文第一段内容。" in enriched[0].content


async def test_enrichment_meta_pubdate_and_scanned_pdf_fallback() -> None:
    now = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    tz = ZoneInfo("Asia/Shanghai")

    samr_feed = FeedConfig(
        id="samr_antitrust",
        name="反垄断执法二司通知公告",
        agency="国家市场监督管理总局",
        category="市场监管与反垄断",
        source_type="html_list",
        url="https://www.samr.gov.cn/fldes/tzgg/index.html",
        html=HtmlSelectorConfig(
            item_selector="li.gts_contentLeftList01",
            link_include_pattern=r"/fldes/tzgg/.*/art/\d{4}/art_.*\.html",
            content_selector=".Three_xilan_07",
            fetch_detail=True,
            headers={"Referer": "https://www.samr.gov.cn/fldes/tzgg/index.html"},
        ),
    )
    list_html = (
        '<ul><li class="gts_contentLeftList01">'
        '<a href="/fldes/tzgg/xzcf/art/2026/art_1234.html">垄断协议案行政处罚决定书</a>'
        "</li></ul>"
    )
    detail_html = (
        '<html><head><meta name="PubDate" content="2026-12-11 18:23"></head>'
        '<body><div class="Three_xilan_07"><p>经查明，当事人达成并实施垄断协议。</p></div></body></html>'
    )

    amac_feed = FeedConfig(
        id="amac_disciplinary_orgs",
        name="中基协纪律处分",
        agency="中国证券投资基金业协会",
        category="基金自律与纪律处分",
        source_type="html_list",
        url="https://www.amac.org.cn/zlgl/jlcf/scfjg/",
        html=HtmlSelectorConfig(
            item_selector=".c-box ul li",
            date_selector="i",
            link_include_pattern=r"/zlgl/jlcf/scfjg/\d{6}/.*\.pdf$",
            fetch_pdf_text=True,
        ),
    )
    amac_list_html = (
        '<div class="c-box"><ul><li>'
        '<a href="./202612/P020261211598211448514.pdf">纪律处分决定书（某私募机构）</a>'
        "<i>2026-12-11</i></li></ul></div>"
    )
    scanned_pdf_bytes = _build_minimal_pdf_bytes("")

    with respx.mock:
        list_route = respx.get("https://www.samr.gov.cn/fldes/tzgg/index.html").mock(
            return_value=httpx.Response(200, text=list_html)
        )
        respx.get("https://www.samr.gov.cn/fldes/tzgg/xzcf/art/2026/art_1234.html").mock(
            return_value=httpx.Response(200, text=detail_html)
        )
        respx.get("https://www.amac.org.cn/zlgl/jlcf/scfjg/").mock(
            return_value=httpx.Response(200, text=amac_list_html)
        )
        respx.get("https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P020261211598211448514.pdf").mock(
            return_value=httpx.Response(200, content=scanned_pdf_bytes)
        )

        async with httpx.AsyncClient() as client:
            samr_res = await fetch_single_feed(
                client=client,
                feed=samr_feed,
                rsshub_base_url="http://127.0.0.1:1200",
                settings=GlobalSettings(),
                now=now,
            )
            assert list_route.calls.last.request.headers["referer"] == "https://www.samr.gov.cn/fldes/tzgg/index.html"
            assert len(samr_res.items) == 1
            assert samr_res.items[0].published_at is None

            amac_res = await fetch_single_feed(
                client=client,
                feed=amac_feed,
                rsshub_base_url="http://127.0.0.1:1200",
                settings=GlobalSettings(),
                now=now,
            )
            assert len(amac_res.items) == 1

            enriched = await enrich_new_items(
                items=[samr_res.items[0], amac_res.items[0]],
                feeds_by_id={samr_feed.id: samr_feed, amac_feed.id: amac_feed},
                settings=GlobalSettings(),
                client=client,
            )
            assert enriched[0].published_at is not None
            assert enriched[0].published_at.astimezone(tz).strftime("%Y-%m-%d %H:%M") == "2026-12-11 18:23"
            assert "达成并实施垄断协议" in enriched[0].content
            assert enriched[1].content == SCANNED_PDF_FALLBACK_TEXT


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


async def test_enrich_new_items_invokes_pdf_ocr_on_scanned_pdf_and_respects_budget() -> None:
    amac_feed = FeedConfig(
        id="amac_disciplinary_orgs",
        name="中基协纪律处分",
        agency="中国证券投资基金业协会",
        category="基金自律与纪律处分",
        source_type="html_list",
        url="https://www.amac.org.cn/zlgl/jlcf/scfjg/",
        html=HtmlSelectorConfig(
            item_selector=".c-box ul li",
            fetch_pdf_text=True,
        ),
    )
    scanned_pdf = _build_minimal_pdf_bytes("")
    items = [
        RawItem(
            fingerprint="fp-scan-1",
            feed_id="amac_disciplinary_orgs",
            feed_name="中基协纪律处分",
            agency="中国证券投资基金业协会",
            feed_category="基金自律与纪律处分",
            title="纪律处分决定书（机构一）",
            link="https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P0202612160001.pdf",
            is_pdf=True,
            source_type="html_list",
        ),
        RawItem(
            fingerprint="fp-scan-2",
            feed_id="amac_disciplinary_orgs",
            feed_name="中基协纪律处分",
            agency="中国证券投资基金业协会",
            feed_category="基金自律与纪律处分",
            title="纪律处分决定书（机构二）",
            link="https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P0202612160002.pdf",
            is_pdf=True,
            source_type="html_list",
        ),
    ]
    ocr_calls: list[str] = []

    def _fake_ocr(pdf_bytes: bytes, title: str, max_chars: int) -> str:
        assert pdf_bytes == scanned_pdf
        ocr_calls.append(title)
        return f"中基协字〔2026〕999号：{title} 存在未按规定备案私募基金等违规行为，决定撤销管理人登记。"[:max_chars]

    with respx.mock:
        respx.get("https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P0202612160001.pdf").mock(
            return_value=httpx.Response(200, content=scanned_pdf)
        )
        respx.get("https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P0202612160002.pdf").mock(
            return_value=httpx.Response(200, content=scanned_pdf)
        )
        async with httpx.AsyncClient() as client:
            enriched = await enrich_new_items(
                items=items,
                feeds_by_id={amac_feed.id: amac_feed},
                settings=GlobalSettings(max_ocr_pdfs_per_run=1),
                client=client,
                pdf_ocr_fn=_fake_ocr,
            )

    assert len(ocr_calls) == 1
    ocr_contents = [item.content for item in enriched]
    assert any("撤销管理人登记" in c for c in ocr_contents)
    assert any(SCANNED_PDF_FALLBACK_TEXT in c for c in ocr_contents)


async def test_enrich_new_items_fetches_detail_for_short_rss_stub() -> None:
    rss_feed = FeedConfig(
        id="pbc_comm",
        name="央行政策发布",
        agency="中国人民银行",
        category="货币与外汇政策",
        source_type="rsshub",
        rsshub_route="/gov/pbc/goutongjiaoliu",
    )
    stub_item = RawItem(
        fingerprint="fp-pbc-1",
        feed_id="pbc_comm",
        feed_name="央行政策发布",
        agency="中国人民银行",
        feed_category="货币与外汇政策",
        title="央行新规公告",
        link="https://www.pbc.gov.cn/policy/20261216.html",
        content="简短摘要",
        source_type="rsshub",
    )
    full_body = "第一条 为规范跨境资金流动管理，制定本办法。" * 200
    detail_html = f"<html><body><article><p>{full_body}</p></article></body></html>"

    with respx.mock:
        respx.get("https://www.pbc.gov.cn/policy/20261216.html").mock(
            return_value=httpx.Response(200, text=detail_html)
        )
        async with httpx.AsyncClient() as client:
            enriched = await enrich_new_items(
                items=[stub_item],
                feeds_by_id={rss_feed.id: rss_feed},
                settings=GlobalSettings(max_content_chars=2500, archive_max_content_chars=30000),
                client=client,
            )

    assert len(enriched[0].content) > 3000
    assert "第一条 为规范跨境资金流动管理" in enriched[0].content

