"""Rolling archive store for the Cloudflare Oksskolten static reader and Edge MCP."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from legal_digest.models import DailyDigest, EnrichedRegulation, RawItem

logger = logging.getLogger(__name__)

MAX_FULL_TEXT_CHARS = 12_000


def _truncate_text(text: str, max_chars: int = MAX_FULL_TEXT_CHARS) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars].rstrip() + "\n\n...（正文较长，已截断，请点击原文链接查看完整内容）"


def _build_article_markdown(reg: EnrichedRegulation, raw: RawItem | None) -> str:
    """Compose clean Markdown full text combining Gemini analysis with source body/PDF text."""
    lines: list[str] = []
    meta_bits = [
        f"**来源机构**：{reg.agency}（{reg.feed_name}）",
        f"**监管板块**：{reg.category}",
        f"**重要性**：{reg.importance}",
        f"**发布日期**：{reg.published_date}",
    ]
    if reg.is_pdf:
        meta_bits.append("**文档格式**：PDF 附件（已自动抽取正文）")
    lines.append(" · ".join(meta_bits))
    if reg.tags:
        lines.append("标签：" + " ".join(f"`{tag}`" for tag in reg.tags))
    lines.append("")

    if reg.summary:
        lines.extend(["## 核心要点（AI 摘要）", "", reg.summary.strip(), ""])
    if reg.compliance_impact:
        lines.extend(["## 实务合规关注点", "", reg.compliance_impact.strip(), ""])

    body = _truncate_text(raw.content if raw else "")
    if body:
        lines.extend(["## 原文正文", "", body, ""])

    lines.append(f"[查看官方原文]({reg.link})")
    return "\n".join(lines).strip()


def _build_summary_text(reg: EnrichedRegulation) -> str:
    parts: list[str] = []
    if reg.summary:
        parts.append(reg.summary.strip())
    if reg.compliance_impact:
        parts.append(f"**合规关注点**：{reg.compliance_impact.strip()}")
    if reg.tags:
        parts.append("**标签**：" + " / ".join(reg.tags))
    return "\n\n".join(parts)


class ArchivedArticle(BaseModel):
    """Persisted regulatory or Red Circle law firm article for the Cloudflare reader & MCP."""

    fingerprint: str
    feed_id: str
    feed_name: str
    agency: str
    category: str
    importance: str = "中"
    title: str
    url: str
    published_at: str
    fetched_at: str
    summary: str = ""
    compliance_impact: str = ""
    tags: list[str] = Field(default_factory=list)
    full_text: str = ""
    excerpt: str = ""
    is_pdf: bool = False
    is_bootstrap: bool = False


class ArchivedDigest(BaseModel):
    """Persisted daily digest markdown snapshot for the Cloudflare reader & MCP."""

    digest_date: str
    generated_at: str
    model_name: str = ""
    executive_summary: str = ""
    key_highlights: list[str] = Field(default_factory=list)
    item_count: int = 0
    high_count: int = 0
    markdown: str = ""
    github_digest_url: str | None = None
    is_bootstrap: bool = False


class ReaderArchivePayload(BaseModel):
    """On-disk JSON schema for `data/reader_archive.json`."""

    version: int = 1
    updated_at: str | None = None
    articles: list[ArchivedArticle] = Field(default_factory=list)
    digests: list[ArchivedDigest] = Field(default_factory=list)


class ReaderArchiveStore:
    """Rolling JSON archive merged on each daily run to feed Cloudflare Workers Builds."""

    def __init__(self, path: Path, payload: ReaderArchivePayload | None = None) -> None:
        self.path = path
        self.payload = payload or ReaderArchivePayload()

    @classmethod
    def load(cls, path: Path) -> ReaderArchiveStore:
        if not path.exists():
            return cls(path=path)
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
            payload = ReaderArchivePayload.model_validate(raw)
        except (OSError, ValueError) as exc:
            logger.warning("Failed to parse reader archive %s (%s); starting fresh.", path, exc)
            payload = ReaderArchivePayload()
        return cls(path=path, payload=payload)

    def merge_run(
        self,
        digest: DailyDigest,
        raw_items: list[RawItem],
        markdown: str,
        now: datetime,
        max_articles: int = 300,
        max_digests: int = 60,
        retention_days: int = 90,
    ) -> tuple[int, int]:
        """Merge a completed daily run into the rolling archive.

        Any initial ``is_bootstrap=True`` entries are automatically cleared once real data arrives.
        Returns ``(added_articles, total_articles)``.
        """
        raw_by_id = {item.item_id: item for item in raw_items if item.item_id}
        raw_by_link = {item.link: item for item in raw_items if item.link}
        now_iso = now.astimezone(UTC).isoformat()

        # Drop bootstrap placeholder records once real digest data is merged.
        existing_articles = [a for a in self.payload.articles if not a.is_bootstrap]
        existing_digests = [d for d in self.payload.digests if not d.is_bootstrap]

        by_key: dict[str, ArchivedArticle] = {a.fingerprint or a.url: a for a in existing_articles}
        added = 0

        for reg in digest.items:
            raw = raw_by_id.get(reg.item_id) or raw_by_link.get(reg.link)
            fingerprint = raw.fingerprint if raw and raw.fingerprint else reg.link
            feed_id = raw.feed_id if raw else f"agency_{reg.agency}"
            published_at = (
                raw.published_at.astimezone(UTC).isoformat()
                if raw and raw.published_at
                else f"{reg.published_date}T00:00:00+00:00"
                if len(reg.published_date) == 10 and reg.published_date[4] == "-"
                else now_iso
            )
            full_text = _build_article_markdown(reg, raw)
            summary_text = _build_summary_text(reg)
            excerpt = (reg.summary or (raw.content if raw else "") or reg.title)[:220].strip()

            if fingerprint not in by_key:
                added += 1
            by_key[fingerprint] = ArchivedArticle(
                fingerprint=fingerprint,
                feed_id=feed_id,
                feed_name=reg.feed_name,
                agency=reg.agency,
                category=reg.category,
                importance=reg.importance,
                title=reg.title,
                url=reg.link,
                published_at=published_at,
                fetched_at=now_iso,
                summary=summary_text,
                compliance_impact=reg.compliance_impact,
                tags=list(reg.tags),
                full_text=full_text,
                excerpt=excerpt,
                is_pdf=reg.is_pdf,
                is_bootstrap=False,
            )

        cutoff = now.astimezone(UTC) - timedelta(days=retention_days)
        retained_articles: list[ArchivedArticle] = []
        for article in by_key.values():
            try:
                ts = datetime.fromisoformat(article.published_at.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
            except ValueError:
                ts = now.astimezone(UTC)
            if ts >= cutoff:
                retained_articles.append(article)

        retained_articles.sort(key=lambda a: (a.published_at, a.fetched_at), reverse=True)
        self.payload.articles = retained_articles[:max_articles]

        digest_by_date: dict[str, ArchivedDigest] = {d.digest_date: d for d in existing_digests}
        digest_by_date[digest.digest_date] = ArchivedDigest(
            digest_date=digest.digest_date,
            generated_at=digest.generated_at,
            model_name=digest.model_name,
            executive_summary=digest.executive_summary,
            key_highlights=list(digest.key_highlights),
            item_count=len(digest.items),
            high_count=len(digest.high_importance_items),
            markdown=markdown,
            github_digest_url=digest.github_digest_url,
            is_bootstrap=False,
        )
        ordered_digests = sorted(digest_by_date.values(), key=lambda d: d.digest_date, reverse=True)
        self.payload.digests = ordered_digests[:max_digests]
        self.payload.updated_at = now_iso

        return added, len(self.payload.articles)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            self.payload.model_dump_json(indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)
