"""Legal-Bridge: RSS 2.0 & OPML HTTP bridge for non-RSS sources in config/feeds.yaml.

Converts Legal-RSSHUB's `html_list` feeds (AMAC regulatory rules, AMAC PDF disciplinary
decisions with `pypdf` text extraction, and Red Circle law firm official insight columns)
into standards-compliant RSS 2.0 XML with `<content:encoded>` full text, ETag/304 caching,
and per-feed single-flight concurrency locks for Oksskolten consumption.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from legal_digest.config import FeedConfig, FeedsDocument, load_feeds_document
from legal_digest.fetcher import DEFAULT_USER_AGENT, enrich_new_items, fetch_single_feed
from legal_digest.models import RawItem

logger = logging.getLogger("legal_bridge")
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

RSS_CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
BRIDGED_SOURCE_TYPES = frozenset({"html_list", "json_list", "sitemap"})


@dataclass
class CachedFeedPayload:
    xml_bytes: bytes
    etag: str
    generated_at: float
    item_count: int


def _escape_xml(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _cdata(text: str) -> str:
    safe = text.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[{safe}]]>"


def _plain_text_to_html(item: RawItem) -> str:
    """Format cleaned plain text (or extracted AMAC PDF text) into readable HTML paragraphs."""
    parts: list[str] = []
    meta_bits = [f"<strong>来源机构</strong>：{html.escape(item.agency)}"]
    if item.is_pdf:
        meta_bits.append("<strong>文档类型</strong>：PDF 附件（已自动提取正文）")
    meta_bits.append(f'<a href="{html.escape(item.link, quote=True)}">查看原文链接</a>')
    parts.append(f"<p>{' ｜ '.join(meta_bits)}</p>")

    body = (item.content or "").strip()
    if body:
        for para in body.splitlines():
            clean = para.strip()
            if clean:
                parts.append(f"<p>{html.escape(clean)}</p>")
    else:
        parts.append(f"<p>{html.escape(item.title)}</p>")

    return "\n".join(parts)


def render_rss20(feed: FeedConfig, items: list[RawItem], now: datetime) -> str:
    """Serialize normalized `RawItem`s into an RSS 2.0 XML document with `<content:encoded>`."""
    channel_link = feed.url or f"https://legal-rsshub.local/feeds/{feed.id}"
    last_build = format_datetime(now.astimezone(UTC))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<rss version="2.0" xmlns:content="{RSS_CONTENT_NS}">',
        "  <channel>",
        f"    <title>{_escape_xml(f'{feed.agency} - {feed.name}')}</title>",
        f"    <link>{_escape_xml(channel_link)}</link>",
        f"    <description>{_escape_xml(f'Legal-Bridge RSS feed for {feed.name} ({feed.category})')}</description>",
        "    <language>zh-CN</language>",
        f"    <lastBuildDate>{last_build}</lastBuildDate>",
    ]

    for item in items:
        body_html = _plain_text_to_html(item)
        pub_rfc822 = format_datetime((item.published_at or now).astimezone(UTC))
        lines.extend(
            [
                "    <item>",
                f"      <title>{_escape_xml(item.title)}</title>",
                f"      <link>{_escape_xml(item.link)}</link>",
                f'      <guid isPermaLink="false">{_escape_xml(item.fingerprint)}</guid>',
                f"      <pubDate>{pub_rfc822}</pubDate>",
                f"      <category>{_escape_xml(item.feed_category)}</category>",
                f"      <description>{_cdata(body_html)}</description>",
                f"      <content:encoded>{_cdata(body_html)}</content:encoded>",
                "    </item>",
            ]
        )

    lines.extend(["  </channel>", "</rss>", ""])
    return "\n".join(lines)


def render_opml_from_feeds(
    doc: FeedsDocument,
    rsshub_base_url: str,
    bridge_base_url: str,
    include_disabled: bool = False,
) -> str:
    """Generate OPML 2.0 XML mapping `rsshub`, `html_list`, `json_list`, `sitemap`, and `rss` feeds."""
    feeds = doc.feeds if include_disabled else doc.enabled_feeds()
    grouped: dict[str, list[FeedConfig]] = {}
    for feed in feeds:
        grouped.setdefault(feed.category, []).append(feed)

    rsshub_root = rsshub_base_url.rstrip("/")
    bridge_root = bridge_base_url.rstrip("/")
    created = datetime.now(tz=UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        "  <head>",
        "    <title>Legal-RSSHUB Feeds (Oksskolten Stack)</title>",
        f"    <dateCreated>{created}</dateCreated>",
        "  </head>",
        "  <body>",
    ]

    for category, cat_feeds in grouped.items():
        lines.append(f'    <outline text="{_escape_xml(category)}" title="{_escape_xml(category)}">')
        for feed in cat_feeds:
            if feed.source_type == "rsshub":
                assert feed.rsshub_route is not None
                xml_url = f"{rsshub_root}/{feed.rsshub_route.lstrip('/')}"
                # Oksskolten deduplicates OPML imports by `htmlUrl` (falling back to xmlUrl origin).
                # Using `xml_url` guarantees every RSSHub route is unique and idempotent on re-import.
                html_url = xml_url
            elif feed.source_type in BRIDGED_SOURCE_TYPES:
                xml_url = f"{bridge_root}/feeds/{feed.id}.xml"
                # JSON API feeds may share a single endpoint URL across channels (differing by params/form_data).
                html_url = xml_url if feed.source_type == "json_list" else (feed.url or xml_url)
            else:
                assert feed.url is not None
                xml_url = feed.url
                html_url = feed.url

            label = f"{feed.agency}｜{feed.name}"
            lines.append(
                "      <outline "
                'type="rss" '
                f'text="{_escape_xml(label)}" '
                f'title="{_escape_xml(label)}" '
                f'xmlUrl="{_escape_xml(xml_url)}" '
                f'htmlUrl="{_escape_xml(html_url)}" />'
            )
        lines.append("    </outline>")

    lines.extend(["  </body>", "</opml>", ""])
    return "\n".join(lines)


class LegalBridgeService:
    """In-memory cached bridge serving RSS 2.0 XML for `config/feeds.yaml` sources."""

    def __init__(
        self,
        config_path: Path,
        cache_ttl_seconds: int = 1800,
        max_enrich_items: int = 10,
        rsshub_base_url: str = "http://rsshub:1200",
        bridge_base_url: str = "http://legal-bridge:8000",
        http_proxy: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config_path = config_path
        self.cache_ttl_seconds = cache_ttl_seconds
        self.max_enrich_items = max_enrich_items
        self.rsshub_base_url = rsshub_base_url
        self.bridge_base_url = bridge_base_url
        self.http_proxy = http_proxy
        self._injected_client = http_client
        self._cache: dict[str, CachedFeedPayload] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def load_document(self) -> FeedsDocument:
        return load_feeds_document(self.config_path)

    def _get_lock(self, feed_id: str) -> asyncio.Lock:
        lock = self._locks.get(feed_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[feed_id] = lock
        return lock

    async def get_feed_rss(self, feed_id: str, force_refresh: bool = False) -> CachedFeedPayload | None:
        doc = self.load_document()
        feed = next((f for f in doc.feeds if f.id == feed_id), None)
        if feed is None:
            return None

        now_mono = time.monotonic()
        cached = self._cache.get(feed_id)
        if (
            not force_refresh
            and cached is not None
            and (now_mono - cached.generated_at) < self.cache_ttl_seconds
        ):
            return cached

        async with self._get_lock(feed_id):
            cached = self._cache.get(feed_id)
            if (
                not force_refresh
                and cached is not None
                and (time.monotonic() - cached.generated_at) < self.cache_ttl_seconds
            ):
                return cached

            now_utc = datetime.now(tz=UTC)
            settings = doc.settings

            if self._injected_client is not None:
                result = await fetch_single_feed(
                    client=self._injected_client,
                    feed=feed,
                    rsshub_base_url=self.rsshub_base_url,
                    settings=settings,
                    now=now_utc,
                )
                items = result.items[: self.max_enrich_items]
                if items and feed.source_type in BRIDGED_SOURCE_TYPES:
                    items = await enrich_new_items(
                        items=items,
                        feeds_by_id={feed.id: feed},
                        settings=settings,
                        client=self._injected_client,
                    )
            else:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(settings.request_timeout_seconds),
                    follow_redirects=True,
                    headers={"User-Agent": DEFAULT_USER_AGENT},
                    proxy=self.http_proxy,
                ) as client:
                    result = await fetch_single_feed(
                        client=client,
                        feed=feed,
                        rsshub_base_url=self.rsshub_base_url,
                        settings=settings,
                        now=now_utc,
                    )
                    items = result.items[: self.max_enrich_items]
                    if items and feed.source_type in BRIDGED_SOURCE_TYPES:
                        items = await enrich_new_items(
                            items=items,
                            feeds_by_id={feed.id: feed},
                            settings=settings,
                            client=client,
                        )

            if result.status == "error":
                if cached is not None:
                    logger.warning(
                        "Feed %s refresh failed (%s); serving stale cache.",
                        feed_id,
                        result.error,
                    )
                    return cached
                raise RuntimeError(result.error or f"Upstream fetch failed for {feed_id}")

            xml_text = render_rss20(feed=feed, items=items, now=now_utc)
            xml_bytes = xml_text.encode("utf-8")
            etag = f'"{hashlib.sha256(xml_bytes).hexdigest()[:24]}"'
            payload = CachedFeedPayload(
                xml_bytes=xml_bytes,
                etag=etag,
                generated_at=time.monotonic(),
                item_count=len(items),
            )
            self._cache[feed_id] = payload
            return payload


def create_app(service: LegalBridgeService | None = None) -> Starlette:
    """Create the Starlette ASGI application for `legal-bridge`."""
    if service is None:
        default_cfg = Path(os.environ.get("FEEDS_CONFIG_PATH", "/app/config/feeds.yaml"))
        service = LegalBridgeService(
            config_path=default_cfg,
            cache_ttl_seconds=int(os.environ.get("BRIDGE_CACHE_TTL_SECONDS", "1800")),
            max_enrich_items=int(os.environ.get("BRIDGE_MAX_ENRICH_ITEMS", "10")),
            rsshub_base_url=os.environ.get("RSSHUB_INTERNAL_URL", "http://rsshub:1200"),
            bridge_base_url=os.environ.get("LEGAL_BRIDGE_INTERNAL_URL", "http://legal-bridge:8000"),
            http_proxy=os.environ.get("LEGAL_DIGEST_PROXY") or os.environ.get("HTTPS_PROXY"),
        )

    async def healthz(_request: Request) -> JSONResponse:
        doc = service.load_document()
        bridged_feeds = [f for f in doc.enabled_feeds() if f.source_type in BRIDGED_SOURCE_TYPES]
        return JSONResponse(
            {
                "status": "ok",
                "total_enabled_feeds": len(doc.enabled_feeds()),
                "bridged_html_feeds": len(bridged_feeds),
                "cache_ttl_seconds": service.cache_ttl_seconds,
            }
        )

    async def list_feeds(_request: Request) -> JSONResponse:
        doc = service.load_document()
        feeds_info: list[dict[str, Any]] = []
        for f in doc.feeds:
            feeds_info.append(
                {
                    "id": f.id,
                    "name": f.name,
                    "agency": f.agency,
                    "category": f.category,
                    "source_type": f.source_type,
                    "enabled": f.enabled,
                    "bridge_rss_url": f"{service.bridge_base_url.rstrip('/')}/feeds/{f.id}.xml",
                }
            )
        return JSONResponse({"feeds": feeds_info})

    async def feed_rss(request: Request) -> Response:
        raw_id = request.path_params["feed_id"]
        feed_id = raw_id[:-4] if raw_id.endswith(".xml") else raw_id
        force_refresh = request.query_params.get("refresh") in {"1", "true", "yes"}
        try:
            payload = await service.get_feed_rss(feed_id, force_refresh=force_refresh)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)

        if payload is None:
            return JSONResponse({"error": f"Unknown feed_id: {feed_id}"}, status_code=404)

        if_none_match = request.headers.get("if-none-match")
        headers = {
            "ETag": payload.etag,
            "Cache-Control": f"public, max-age={service.cache_ttl_seconds}",
            "X-Legal-Bridge-Items": str(payload.item_count),
        }
        if if_none_match and if_none_match.strip() == payload.etag:
            return Response(status_code=304, headers=headers)

        return Response(
            content=payload.xml_bytes,
            media_type="application/rss+xml; charset=utf-8",
            headers=headers,
        )

    async def export_opml(request: Request) -> Response:
        include_disabled = request.query_params.get("include_disabled") in {"1", "true"}
        doc = service.load_document()
        xml_text = render_opml_from_feeds(
            doc=doc,
            rsshub_base_url=service.rsshub_base_url,
            bridge_base_url=service.bridge_base_url,
            include_disabled=include_disabled,
        )
        return Response(
            content=xml_text.encode("utf-8"),
            media_type="text/x-opml; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="legal-rsshub.opml"'},
        )

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/feeds", list_feeds, methods=["GET"]),
            Route("/feeds/{feed_id:str}", feed_rss, methods=["GET"]),
            Route("/opml", export_opml, methods=["GET"]),
        ]
    )


app = create_app()
