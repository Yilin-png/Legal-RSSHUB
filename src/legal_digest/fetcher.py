"""Async feed fetcher supporting RSSHub routes, direct RSS/Atom, HTML lists, and PDF extraction."""

from __future__ import annotations

import asyncio
import calendar
import io
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import feedparser
import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from legal_digest.config import FeedConfig, GlobalSettings
from legal_digest.models import FeedFetchResult, RawItem
from legal_digest.state import make_fingerprint

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 LegalRSSHUB/0.1"
)

MAX_PDF_BYTES = 10 * 1024 * 1024  # 10 MB safety limit for PDF downloads

_FULL_DATE_RE = re.compile(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})")
_SHORT_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})-(\d{1,2})(?!\d)")


def clean_html_to_text(raw_html: str, max_chars: int = 2500) -> str:
    """Strip HTML tags/scripts/styles and normalize whitespace to concise plain text."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "svg"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.splitlines()]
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


def parse_date_string(text: str, tz: ZoneInfo, now: datetime) -> datetime | None:
    """Parse Chinese/ISO full dates (`YYYY-MM-DD`, `YYYY年MM月DD日`) or short `MM-DD` dates."""
    if not text:
        return None
    full_match = _FULL_DATE_RE.search(text)
    if full_match:
        year, month, day = (int(full_match.group(1)), int(full_match.group(2)), int(full_match.group(3)))
        try:
            return datetime(year, month, day, 9, 0, tzinfo=tz).astimezone(UTC)
        except ValueError:
            return None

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

        content = clean_html_to_text(raw_content, max_chars=settings.max_content_chars)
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
) -> list[RawItem]:
    """Parse a static HTML list page (such as AMAC or Red Circle law firm columns) into `RawItem`s."""
    assert feed.html is not None
    selector_cfg = feed.html
    soup = BeautifulSoup(html_text, "html.parser")
    tz = ZoneInfo(settings.timezone)
    link_pattern = (
        re.compile(selector_cfg.link_include_pattern, re.IGNORECASE)
        if selector_cfg.link_include_pattern
        else None
    )
    date_pattern = re.compile(selector_cfg.date_regex) if selector_cfg.date_regex else None

    seen_links: set[str] = set()
    items: list[RawItem] = []

    containers = soup.select(selector_cfg.item_selector)
    for container in containers:
        if len(items) >= feed.max_items:
            break
        link_el = container.select_one(selector_cfg.link_selector)
        if link_el is None:
            continue
        href = str(link_el.get("href", "")).strip()
        if not href or href.startswith(("javascript:", "#", "mailto:")):
            continue

        abs_url = urljoin(base_url, href)
        if link_pattern and not link_pattern.search(abs_url):
            continue
        if abs_url in seen_links:
            continue

        title_el = container.select_one(selector_cfg.title_selector) or link_el
        title = str(title_el.get("title") or title_el.get_text(" ", strip=True)).strip()
        title = re.sub(r"\s+", " ", title)
        if len(title) < 4:
            continue

        date_text = ""
        if selector_cfg.date_selector:
            date_el = container.select_one(selector_cfg.date_selector)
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

        pub_dt = parse_date_string(date_text, tz=tz, now=now)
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


async def _get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    max_attempts: int = 3,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = await client.get(url)
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < max_attempts:
                await asyncio.sleep(1.5 * attempt)
                continue
            resp.raise_for_status()
            return resp
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
            last_exc = exc
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500 and exc.response.status_code != 429:
                raise
            if attempt < max_attempts:
                await asyncio.sleep(1.5 * attempt)
    assert last_exc is not None
    raise last_exc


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
        resp = await _get_with_retry(client, target_url)
        if feed.source_type == "html_list":
            items = parse_html_list_items(
                html_text=resp.text,
                base_url=str(resp.url),
                feed=feed,
                settings=settings,
                now=now,
            )
        else:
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


async def enrich_new_items(
    items: list[RawItem],
    feeds_by_id: dict[str, FeedConfig],
    settings: GlobalSettings,
    http_proxy: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[RawItem]:
    """Fetch detail HTML or PDF body text ONLY for newly selected items requiring enrichment."""
    semaphore = asyncio.Semaphore(settings.max_concurrency)

    async def _enrich_one(active_client: httpx.AsyncClient, item: RawItem) -> RawItem:
        feed = feeds_by_id.get(item.feed_id)
        if not feed or feed.source_type != "html_list" or not feed.html:
            return item

        should_fetch_pdf = item.is_pdf and feed.html.fetch_pdf_text
        should_fetch_html = (not item.is_pdf) and feed.html.fetch_detail and len(item.content) < 200
        if not (should_fetch_pdf or should_fetch_html):
            return item

        async with semaphore:
            try:
                resp = await _get_with_retry(active_client, item.link, max_attempts=2)
                if should_fetch_pdf:
                    if len(resp.content) <= MAX_PDF_BYTES:
                        extracted = extract_pdf_text(
                            resp.content,
                            max_pages=settings.max_pdf_pages,
                            max_chars=settings.max_content_chars,
                        )
                        if extracted:
                            return item.model_copy(update={"content": extracted})
                else:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    node = None
                    if feed.html.content_selector:
                        node = soup.select_one(feed.html.content_selector)
                    if node is None:
                        node = soup.select_one("article, .TRS_Editor, .content, main") or soup.body
                    extracted = clean_html_to_text(
                        str(node) if node else resp.text,
                        max_chars=settings.max_content_chars,
                    )
                    if extracted:
                        return item.model_copy(update={"content": extracted})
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
