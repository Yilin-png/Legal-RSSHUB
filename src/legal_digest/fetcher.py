"""Async feed fetcher supporting RSSHub, direct RSS/Atom, HTML lists, JSON/JSONP APIs, sitemaps, and PDF extraction."""

from __future__ import annotations

import asyncio
import calendar
import io
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import feedparser
import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from legal_digest.config import FeedConfig, GlobalSettings, HtmlSelectorConfig
from legal_digest.models import FeedFetchResult, RawItem
from legal_digest.state import make_fingerprint

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 LegalRSSHUB/0.1"
)

MAX_PDF_BYTES = 10 * 1024 * 1024  # 10 MB safety limit for PDF downloads
SCANNED_PDF_FALLBACK_TEXT = "（扫描版 PDF 原文，暂无可提取文本，请点击原文链接查阅）"

_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "section",
        "article",
        "header",
        "footer",
        "pre",
        "dt",
        "dd",
    }
)
_CELL_TAGS = frozenset({"td", "th"})

_ISO_TZ_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})"
)
_FULL_DATE_RE = re.compile(
    r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})(?:[T\s]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?"
)
_MDY_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})\s+(\d{4})(?!\d)")
_SHORT_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})-(\d{1,2})(?!\d)")
_URL_YYYYMMDD_RE = re.compile(r"(?:^|[/_-])(?:t|P0)(\d{4})(\d{2})(\d{2})(?:[_.\d]|$)")
_DUP_SLASH_RE = re.compile(r"(?<!:)//+")


def clean_html_to_text(raw_html: str, max_chars: int = 2500) -> str:
    """Strip HTML tags/scripts/styles with block-aware spacing so inline spans stay on one line."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "svg"]):
        tag.decompose()
    for tag in soup.find_all(_BLOCK_TAGS | _CELL_TAGS):
        if tag.name == "br":
            tag.replace_with("\n")
        elif tag.name in _CELL_TAGS:
            tag.insert_after(" ")
        else:
            tag.insert_before("\n")
            tag.insert_after("\n")
    text = soup.get_text()
    lines = [re.sub(r"[ \t\r\f\v\u00a0]+", " ", line).strip() for line in text.splitlines()]
    non_empty = [line for line in lines if line]
    merged = "\n".join(non_empty)
    if len(merged) > max_chars:
        return merged[: max_chars - 1].rstrip() + "…"
    return merged


def extract_pdf_text(pdf_bytes: bytes, max_pages: int = 6, max_chars: int = 2500) -> str:
    """Extract clean plain text from the leading pages of a PDF document."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    chunks: list[str] = []
    for page in reader.pages[:max_pages]:
        page_text = page.extract_text() or ""
        if page_text.strip():
            chunks.append(page_text.strip())
        if sum(len(c) for c in chunks) >= max_chars:
            break
    raw = "\n".join(chunks)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw.splitlines()]
    merged = "\n".join(line for line in lines if line)
    if len(merged) > max_chars:
        return merged[: max_chars - 1].rstrip() + "…"
    return merged


def extract_date_from_url(url: str, tz: ZoneInfo) -> datetime | None:
    """Extract an explicit `YYYYMMDD` date embedded in government/AMAC URLs (`tYYYYMMDD_` / `P0YYYYMMDD`)."""
    if not url:
        return None
    match = _URL_YYYYMMDD_RE.search(url)
    if not match:
        return None
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        return datetime(year, month, day, 9, 0, tzinfo=tz).astimezone(UTC)
    except ValueError:
        return None


def parse_date_string(
    text: str,
    tz: ZoneInfo,
    now: datetime,
    *,
    allow_short: bool = True,
) -> datetime | None:
    """Parse ISO/Chinese full dates, `MM/DD YYYY` dates, or short `MM-DD` dates."""
    if not text:
        return None

    iso_match = _ISO_TZ_RE.search(text)
    if iso_match:
        raw_iso = iso_match.group(0).replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(raw_iso).astimezone(UTC)
        except ValueError:
            pass

    full_match = _FULL_DATE_RE.search(text)
    if full_match:
        year, month, day = (
            int(full_match.group(1)),
            int(full_match.group(2)),
            int(full_match.group(3)),
        )
        hour = int(full_match.group(4)) if full_match.group(4) is not None else 9
        minute = int(full_match.group(5)) if full_match.group(5) is not None else 0
        second = int(full_match.group(6)) if full_match.group(6) is not None else 0
        try:
            return datetime(year, month, day, hour, minute, second, tzinfo=tz).astimezone(UTC)
        except ValueError:
            return None

    mdy_match = _MDY_DATE_RE.search(text)
    if mdy_match:
        month, day, year = (
            int(mdy_match.group(1)),
            int(mdy_match.group(2)),
            int(mdy_match.group(3)),
        )
        try:
            return datetime(year, month, day, 9, 0, tzinfo=tz).astimezone(UTC)
        except ValueError:
            return None

    if allow_short:
        short_match = _SHORT_DATE_RE.search(text)
        if short_match:
            month, day = int(short_match.group(1)), int(short_match.group(2))
            now_local = now.astimezone(tz)
            year = now_local.year
            try:
                candidate = datetime(year, month, day, 9, 0, tzinfo=tz)
                # If the MM-DD date is far in the future relative to today, it belongs to last year.
                if (candidate - now_local).days > 7:
                    candidate = datetime(year - 1, month, day, 9, 0, tzinfo=tz)
                return candidate.astimezone(UTC)
            except ValueError:
                return None

    return None


def _unwrap_document_write(text: str) -> str:
    """Unwrap JS `document.write("<html>...")` payloads (e.g. Tongshang CMS) to raw HTML."""
    stripped = text.strip()
    match = re.match(r"^document\.write\s*\((.*)\)\s*;?$", stripped, re.DOTALL)
    if not match:
        return text
    inner = match.group(1).strip()
    try:
        unwrapped = json.loads(inner, strict=False)
        if isinstance(unwrapped, str):
            return unwrapped
    except json.JSONDecodeError:
        pass
    if len(inner) >= 2 and inner[0] == "'" and inner[-1] == "'":
        return inner[1:-1].replace("\\'", "'").replace('\\"', '"')
    return text


def _strip_jsonp(text: str) -> str:
    """Strip a JSONP callback wrapper such as `null([...])` or `cb({...});`."""
    stripped = text.strip()
    match = re.match(r"^[A-Za-z_$][\w$.]*\s*\((.*)\)\s*;?$", stripped, re.DOTALL)
    if match:
        return match.group(1).strip()
    return stripped


def _traverse_json_path(data: Any, path: str) -> Any:
    """Traverse a dot-separated path supporting dict keys and numeric list indices (e.g. `0.data.content`)."""
    current = data
    for part in path.split("."):
        if current is None:
            return None
        if isinstance(current, list):
            if part.isdigit():
                idx = int(part)
                current = current[idx] if 0 <= idx < len(current) else None
            else:
                return None
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def _extract_meta_pubdate(soup: BeautifulSoup, tz: ZoneInfo, now: datetime) -> datetime | None:
    """Extract publication date from `<meta name="PubDate">` or `<meta property="article:published_time">`."""
    candidates = (
        ("name", "PubDate"),
        ("name", "publishdate"),
        ("property", "article:published_time"),
    )
    for attr_key, attr_val in candidates:
        meta = soup.find("meta", attrs={attr_key: re.compile(f"^{re.escape(attr_val)}$", re.IGNORECASE)})
        if meta and meta.get("content"):
            parsed = parse_date_string(str(meta["content"]), tz=tz, now=now, allow_short=False)
            if parsed is not None:
                return parsed
    return None


def _parse_feedparser_date(entry: Any, tz: ZoneInfo, now: datetime) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed"):
        struct_time = entry.get(attr)
        if struct_time:
            try:
                ts = calendar.timegm(struct_time)
                return datetime.fromtimestamp(ts, tz=UTC)
            except (OverflowError, OSError, ValueError):
                continue
    for attr in ("published", "updated"):
        raw = entry.get(attr)
        if isinstance(raw, str) and raw.strip():
            parsed = parse_date_string(raw, tz=tz, now=now)
            if parsed is not None:
                return parsed
    return None


def parse_rss_items(
    xml_text: str,
    feed: FeedConfig,
    settings: GlobalSettings,
    now: datetime,
) -> list[RawItem]:
    """Parse RSS/Atom XML text into normalized `RawItem` records."""
    parsed = feedparser.parse(xml_text)
    if parsed.bozo and not parsed.entries:
        exc = getattr(parsed, "bozo_exception", None)
        raise ValueError(f"Invalid RSS/Atom XML: {exc}")

    tz = ZoneInfo(settings.timezone)
    items: list[RawItem] = []
    for entry in parsed.entries[: feed.max_items]:
        title = clean_html_to_text(str(entry.get("title", "")), max_chars=300).replace("\n", " ").strip()
        link = str(entry.get("link", "")).strip()
        if not title or not link:
            continue

        raw_content = ""
        if entry.get("content"):
            first = entry["content"][0]
            raw_content = str(first.get("value", ""))
        if not raw_content:
            raw_content = str(entry.get("summary", "") or entry.get("description", ""))

        content = clean_html_to_text(raw_content, max_chars=settings.archive_max_content_chars)
        guid = str(entry.get("id") or entry.get("guid") or "").strip() or None
        pub_dt = _parse_feedparser_date(entry, tz=tz, now=now)

        items.append(
            RawItem(
                fingerprint=make_fingerprint(link=link, guid=guid, title=title, feed_id=feed.id),
                feed_id=feed.id,
                feed_name=feed.name,
                agency=feed.agency,
                feed_category=feed.category,
                priority=feed.priority,
                title=title,
                link=link,
                published_at=pub_dt,
                content=content,
                is_pdf=link.lower().endswith(".pdf"),
                source_type=feed.source_type,
            )
        )
    return items


def parse_html_list_items(
    html_text: str,
    base_url: str,
    feed: FeedConfig,
    settings: GlobalSettings,
    now: datetime,
    *,
    selector_cfg: HtmlSelectorConfig | None = None,
) -> list[RawItem]:
    """Parse a static HTML list page (such as AMAC or Red Circle law firm columns) into `RawItem`s."""
    cfg = selector_cfg or feed.html
    assert cfg is not None

    effective_html = html_text
    if cfg.document_write_unwrap or html_text.lstrip().startswith("document.write("):
        effective_html = _unwrap_document_write(html_text)
    effective_base = cfg.base_url or base_url

    soup = BeautifulSoup(effective_html, "html.parser")
    tz = ZoneInfo(settings.timezone)
    link_pattern = (
        re.compile(cfg.link_include_pattern, re.IGNORECASE)
        if cfg.link_include_pattern
        else None
    )
    date_pattern = re.compile(cfg.date_regex) if cfg.date_regex else None

    seen_links: set[str] = set()
    items: list[RawItem] = []

    containers = soup.select(cfg.item_selector)
    for container in containers:
        if len(items) >= feed.max_items:
            break
        link_el = container.select_one(cfg.link_selector)
        if link_el is None and container.name == "a" and container.get("href"):
            link_el = container
        if link_el is None:
            continue
        href = str(link_el.get("href", "")).strip()
        if not href or href.startswith(("javascript:", "#", "mailto:")):
            continue

        abs_url = urljoin(effective_base, href)
        if link_pattern and not link_pattern.search(abs_url):
            continue
        if abs_url in seen_links:
            continue

        title_el = container.select_one(cfg.title_selector) or link_el
        title = str(title_el.get("title") or title_el.get_text(" ", strip=True)).strip()
        title = re.sub(r"\s+", " ", title)
        if len(title) < 4:
            continue

        date_text = ""
        if cfg.date_selector:
            date_el = container.select_one(cfg.date_selector)
            if date_el is not None:
                date_text = date_el.get_text(" ", strip=True)
        if not date_text:
            container_text = container.get_text(" ", strip=True)
            if date_pattern:
                m = date_pattern.search(container_text)
                if m:
                    date_text = m.group(0)
            else:
                date_text = container_text

        # Prefer explicit full date with year, then URL YYYYMMDD, before falling back to MM-DD guessing.
        pub_dt = (
            parse_date_string(date_text, tz=tz, now=now, allow_short=False)
            or extract_date_from_url(abs_url, tz=tz)
            or parse_date_string(date_text, tz=tz, now=now, allow_short=True)
        )
        seen_links.add(abs_url)

        # Keep any short subtitle/summary text inside the container beyond title & date.
        container_summary = container.get_text(" ", strip=True)
        snippet = container_summary.replace(title, "").replace(date_text, "").strip()
        snippet = re.sub(r"\s+", " ", snippet)[:400]

        items.append(
            RawItem(
                fingerprint=make_fingerprint(link=abs_url, guid=None, title=title, feed_id=feed.id),
                feed_id=feed.id,
                feed_name=feed.name,
                agency=feed.agency,
                feed_category=feed.category,
                priority=feed.priority,
                title=title,
                link=abs_url,
                published_at=pub_dt,
                content=snippet,
                is_pdf=abs_url.lower().endswith(".pdf"),
                source_type=feed.source_type,
            )
        )
    return items


def parse_json_list_items(
    raw_text: str,
    base_url: str,
    feed: FeedConfig,
    settings: GlobalSettings,
    now: datetime,
) -> list[RawItem]:
    """Parse a JSON, JSONP, or HTML-in-JSON API payload into normalized `RawItem`s."""
    assert feed.json_list is not None
    cfg = feed.json_list
    payload_text = _strip_jsonp(raw_text) if cfg.jsonp_strip else raw_text.strip()
    data = json.loads(payload_text)
    effective_base = cfg.base_url or base_url

    if cfg.html_field:
        html_fragment = _traverse_json_path(data, cfg.html_field)
        if not isinstance(html_fragment, str) or not html_fragment.strip():
            return []
        return parse_html_list_items(
            html_text=html_fragment,
            base_url=effective_base,
            feed=feed,
            settings=settings,
            now=now,
            selector_cfg=cfg.html,
        )

    assert cfg.items_path is not None and cfg.title_field is not None
    raw_entries = _traverse_json_path(data, cfg.items_path)
    if not isinstance(raw_entries, list):
        raise ValueError(f"Expected JSON list at items_path '{cfg.items_path}'")

    tz = ZoneInfo(settings.timezone)
    seen_links: set[str] = set()
    items: list[RawItem] = []

    for entry in raw_entries:
        if len(items) >= feed.max_items:
            break
        if not isinstance(entry, dict):
            continue

        raw_title = _traverse_json_path(entry, cfg.title_field)
        title = re.sub(r"\s+", " ", str(raw_title or "")).strip()
        if not title:
            continue

        raw_link = ""
        for field_name in cfg.link_fields:
            candidate = _traverse_json_path(entry, field_name)
            if isinstance(candidate, str) and candidate.strip():
                raw_link = candidate.strip()
                break
        if not raw_link:
            continue

        abs_url = urljoin(effective_base, raw_link)
        if abs_url in seen_links:
            continue
        seen_links.add(abs_url)

        date_text = ""
        if cfg.date_field:
            raw_date = _traverse_json_path(entry, cfg.date_field)
            if raw_date is not None:
                date_text = str(raw_date).strip()

        pub_dt = (
            parse_date_string(date_text, tz=tz, now=now, allow_short=False)
            or extract_date_from_url(abs_url, tz=tz)
            or parse_date_string(date_text, tz=tz, now=now, allow_short=True)
        )

        items.append(
            RawItem(
                fingerprint=make_fingerprint(link=abs_url, guid=None, title=title, feed_id=feed.id),
                feed_id=feed.id,
                feed_name=feed.name,
                agency=feed.agency,
                feed_category=feed.category,
                priority=feed.priority,
                title=title,
                link=abs_url,
                published_at=pub_dt,
                content="",
                is_pdf=abs_url.lower().endswith(".pdf"),
                source_type=feed.source_type,
            )
        )
    return items


def _local_xml_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def parse_sitemap_items(
    xml_text: str,
    feed: FeedConfig,
    settings: GlobalSettings,
    now: datetime,
) -> list[RawItem]:
    """Parse an XML sitemap (`<urlset><url><loc>/<lastmod>`) into newest-first `RawItem`s."""
    assert feed.sitemap is not None
    cfg = feed.sitemap
    root = ET.fromstring(xml_text.strip())
    tz = ZoneInfo(settings.timezone)
    link_pattern = (
        re.compile(cfg.link_include_pattern, re.IGNORECASE)
        if cfg.link_include_pattern
        else None
    )

    entries: list[tuple[str, datetime | None, int]] = []
    seen_links: set[str] = set()

    for idx, elem in enumerate(root.iter()):
        if _local_xml_tag(elem.tag) != "url":
            continue
        loc_text = ""
        lastmod_text = ""
        for child in elem:
            child_tag = _local_xml_tag(child.tag)
            if child_tag == "loc" and child.text:
                loc_text = child.text.strip()
            elif child_tag == "lastmod" and child.text:
                lastmod_text = child.text.strip()
        if not loc_text:
            continue

        normalized_url = _DUP_SLASH_RE.sub("/", loc_text)
        if link_pattern and not link_pattern.search(normalized_url):
            continue
        if normalized_url in seen_links:
            continue
        seen_links.add(normalized_url)

        pub_dt = (
            parse_date_string(lastmod_text, tz=tz, now=now, allow_short=False)
            or extract_date_from_url(normalized_url, tz=tz)
        )
        entries.append((normalized_url, pub_dt, idx))

    # Sort descending by lastmod (missing dates last), preserving document order on ties.
    entries.sort(
        key=lambda row: (
            row[1] is not None,
            row[1].timestamp() if row[1] is not None else 0.0,
            -row[2],
        ),
        reverse=True,
    )

    items: list[RawItem] = []
    for url, pub_dt, _ in entries[: feed.max_items]:
        slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1] or url
        items.append(
            RawItem(
                fingerprint=make_fingerprint(link=url, guid=None, title=slug, feed_id=feed.id),
                feed_id=feed.id,
                feed_name=feed.name,
                agency=feed.agency,
                feed_category=feed.category,
                priority=feed.priority,
                title=slug,
                link=url,
                published_at=pub_dt,
                content="",
                is_pdf=url.lower().endswith(".pdf"),
                source_type=feed.source_type,
            )
        )
    return items


async def _request_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    params: dict[str, str | list[str]] | None = None,
    data: dict[str, str | list[str]] | None = None,
    max_attempts: int = 3,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = await client.request(
                method,
                url,
                headers=headers or None,
                params=params or None,
                data=data or None,
            )
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < max_attempts:
                await asyncio.sleep(1.5 * attempt)
                continue
            resp.raise_for_status()
            return resp
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
            last_exc = exc
            if (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code < 500
                and exc.response.status_code != 429
            ):
                raise
            if attempt < max_attempts:
                await asyncio.sleep(1.5 * attempt)
    assert last_exc is not None
    raise last_exc


async def _get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    max_attempts: int = 3,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await _request_with_retry(
        client,
        url,
        method="GET",
        headers=headers,
        max_attempts=max_attempts,
    )


async def fetch_single_feed(
    client: httpx.AsyncClient,
    feed: FeedConfig,
    rsshub_base_url: str,
    settings: GlobalSettings,
    now: datetime,
) -> FeedFetchResult:
    """Fetch and parse a single feed with complete fault isolation."""
    started = time.perf_counter()
    target_url = feed.resolve_url(rsshub_base_url)
    try:
        if feed.source_type == "html_list":
            headers = feed.html.headers if feed.html else None
            resp = await _request_with_retry(client, target_url, headers=headers)
            items = parse_html_list_items(
                html_text=resp.text,
                base_url=str(resp.url),
                feed=feed,
                settings=settings,
                now=now,
            )
        elif feed.source_type == "json_list":
            assert feed.json_list is not None
            jcfg = feed.json_list
            resp = await _request_with_retry(
                client,
                target_url,
                method=jcfg.method,
                headers=jcfg.headers or None,
                params=jcfg.params or None,
                data=jcfg.form_data or None,
            )
            items = parse_json_list_items(
                raw_text=resp.text,
                base_url=str(resp.url),
                feed=feed,
                settings=settings,
                now=now,
            )
        elif feed.source_type == "sitemap":
            headers = feed.sitemap.headers if feed.sitemap else None
            resp = await _request_with_retry(client, target_url, headers=headers)
            items = parse_sitemap_items(
                xml_text=resp.text,
                feed=feed,
                settings=settings,
                now=now,
            )
        else:
            resp = await _request_with_retry(client, target_url)
            items = parse_rss_items(
                xml_text=resp.text,
                feed=feed,
                settings=settings,
                now=now,
            )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info("Fetched feed %s (%s): %d items in %dms", feed.id, feed.name, len(items), elapsed_ms)
        return FeedFetchResult(
            feed_id=feed.id,
            feed_name=feed.name,
            agency=feed.agency,
            source_type=feed.source_type,
            status="ok",
            fetched_count=len(items),
            duration_ms=elapsed_ms,
            items=items,
        )
    except Exception as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        error_msg = f"{type(exc).__name__}: {exc}"
        logger.warning("Feed %s (%s) failed after %dms: %s", feed.id, feed.name, elapsed_ms, error_msg)
        return FeedFetchResult(
            feed_id=feed.id,
            feed_name=feed.name,
            agency=feed.agency,
            source_type=feed.source_type,
            status="error",
            fetched_count=0,
            duration_ms=elapsed_ms,
            error=error_msg[:200],
            items=[],
        )


async def fetch_all_feeds(
    feeds: list[FeedConfig],
    rsshub_base_url: str,
    settings: GlobalSettings,
    now: datetime,
    http_proxy: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[FeedFetchResult]:
    """Fetch all enabled feeds concurrently with bounded semaphore concurrency."""
    semaphore = asyncio.Semaphore(settings.max_concurrency)

    async def _bounded(active_client: httpx.AsyncClient, feed: FeedConfig) -> FeedFetchResult:
        async with semaphore:
            return await fetch_single_feed(
                client=active_client,
                feed=feed,
                rsshub_base_url=rsshub_base_url,
                settings=settings,
                now=now,
            )

    if client is not None:
        return list(await asyncio.gather(*(_bounded(client, feed) for feed in feeds)))

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(settings.request_timeout_seconds),
        follow_redirects=True,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        proxy=http_proxy,
    ) as managed_client:
        return list(await asyncio.gather(*(_bounded(managed_client, feed) for feed in feeds)))


def _resolve_enrichment_options(
    feed: FeedConfig,
) -> tuple[bool, bool, str | None, dict[str, str], str | None, bool] | None:
    """Return `(fetch_detail, fetch_pdf_text, content_selector, headers, title_strip_suffix, extract_title)`."""
    if feed.source_type == "html_list" and feed.html:
        return (
            feed.html.fetch_detail,
            feed.html.fetch_pdf_text,
            feed.html.content_selector,
            feed.html.headers,
            None,
            False,
        )
    if feed.source_type == "json_list" and feed.json_list:
        jcfg = feed.json_list
        hcfg = jcfg.html
        return (
            jcfg.fetch_detail or (hcfg.fetch_detail if hcfg else False),
            jcfg.fetch_pdf_text or (hcfg.fetch_pdf_text if hcfg else False),
            jcfg.content_selector or (hcfg.content_selector if hcfg else None),
            jcfg.headers or (hcfg.headers if hcfg else {}),
            None,
            False,
        )
    if feed.source_type == "sitemap" and feed.sitemap:
        scfg = feed.sitemap
        return (
            scfg.fetch_detail,
            False,
            scfg.content_selector,
            scfg.headers,
            scfg.title_strip_suffix,
            True,
        )
    if feed.source_type in {"rss", "rsshub"}:
        # Enrich RSS/RSSHub items only if they are direct PDFs or have a short stub (< 200 chars).
        return (True, True, None, {}, None, False)
    return None


async def enrich_new_items(
    items: list[RawItem],
    feeds_by_id: dict[str, FeedConfig],
    settings: GlobalSettings,
    http_proxy: str | None = None,
    client: httpx.AsyncClient | None = None,
    pdf_ocr_fn: Callable[[bytes, str, int], str] | None = None,
    max_ocr_pdfs: int | None = None,
) -> list[RawItem]:
    """Fetch detail HTML, text PDFs, or OCR scanned PDFs for items requiring full-text enrichment."""
    semaphore = asyncio.Semaphore(settings.max_concurrency)
    ocr_semaphore = asyncio.Semaphore(2)
    ocr_budget = settings.max_ocr_pdfs_per_run if max_ocr_pdfs is None else max_ocr_pdfs
    ocr_used = 0
    ocr_lock = asyncio.Lock()
    tz = ZoneInfo(settings.timezone)
    now_utc = datetime.now(tz=UTC)
    full_text_limit = max(settings.archive_max_content_chars, settings.max_content_chars)

    async def _try_ocr_pdf(pdf_bytes: bytes, title: str) -> str:
        nonlocal ocr_used
        if pdf_ocr_fn is None or not settings.enable_scanned_pdf_ocr or ocr_budget <= 0:
            return ""
        async with ocr_lock:
            if ocr_used >= ocr_budget:
                return ""
            ocr_used += 1
        async with ocr_semaphore:
            try:
                return await asyncio.to_thread(pdf_ocr_fn, pdf_bytes, title, full_text_limit)
            except Exception as exc:
                logger.warning("Scanned PDF OCR failed for '%s': %s", title, exc)
                return ""

    async def _enrich_one(active_client: httpx.AsyncClient, item: RawItem) -> RawItem:
        feed = feeds_by_id.get(item.feed_id)
        if not feed:
            return item
        opts = _resolve_enrichment_options(feed)
        if opts is None:
            return item

        (
            fetch_detail,
            fetch_pdf_text,
            content_selector,
            headers,
            title_strip_suffix,
            extract_title,
        ) = opts

        should_fetch_pdf = item.is_pdf and fetch_pdf_text
        should_fetch_html = (not item.is_pdf) and fetch_detail and (
            len(item.content) < 200 or extract_title or item.published_at is None
        )
        if not (should_fetch_pdf or should_fetch_html):
            return item

        async with semaphore:
            try:
                resp = await _get_with_retry(
                    active_client,
                    item.link,
                    max_attempts=2,
                    headers=headers or None,
                )
                if should_fetch_pdf:
                    if len(resp.content) <= MAX_PDF_BYTES:
                        extracted = extract_pdf_text(
                            resp.content,
                            max_pages=settings.max_pdf_pages,
                            max_chars=full_text_limit,
                        )
                        if extracted:
                            return item.model_copy(update={"content": extracted})
                        ocr_text = await _try_ocr_pdf(resp.content, item.title)
                        if ocr_text:
                            logger.info(
                                "Extracted %d chars via Gemini PDF OCR for '%s'",
                                len(ocr_text),
                                item.title,
                            )
                            return item.model_copy(update={"content": ocr_text})
                        return item.model_copy(update={"content": SCANNED_PDF_FALLBACK_TEXT})
                else:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    updates: dict[str, Any] = {}

                    if extract_title and soup.title and soup.title.string:
                        raw_title = re.sub(r"\s+", " ", soup.title.string).strip()
                        if title_strip_suffix and raw_title.endswith(title_strip_suffix):
                            raw_title = raw_title[: -len(title_strip_suffix)].strip()
                        if raw_title:
                            updates["title"] = raw_title

                    if item.published_at is None:
                        meta_dt = _extract_meta_pubdate(soup, tz=tz, now=now_utc)
                        if meta_dt is not None:
                            updates["published_at"] = meta_dt

                    node = None
                    if content_selector:
                        node = soup.select_one(content_selector)
                    if node is None:
                        node = soup.select_one(
                            "article, .TRS_Editor, .detail-content, .article-content, .content, main"
                        ) or soup.body
                    extracted = clean_html_to_text(
                        str(node) if node else resp.text,
                        max_chars=full_text_limit,
                    )
                    if extracted and len(extracted) > len(item.content):
                        updates["content"] = extracted

                    if updates:
                        return item.model_copy(update=updates)
            except Exception as exc:
                logger.warning("Detail enrichment failed for %s (%s): %s", item.title, item.link, exc)
            return item

    if not items:
        return []

    if client is not None:
        return list(await asyncio.gather(*(_enrich_one(client, item) for item in items)))

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(settings.request_timeout_seconds),
        follow_redirects=True,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        proxy=http_proxy,
    ) as managed_client:
        return list(await asyncio.gather(*(_enrich_one(managed_client, item) for item in items)))
