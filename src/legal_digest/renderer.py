"""Markdown daily digest renderer and idempotent README.md index updater."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from legal_digest.models import CATEGORY_ORDER, DailyDigest, EnrichedRegulation

INDEX_START_MARKER = "<!-- DIGEST_INDEX_START -->"
INDEX_END_MARKER = "<!-- DIGEST_INDEX_END -->"

_IMPORTANCE_BADGE = {
    "高": "🔴 高",
    "中": "🟠 中",
    "低": "🟢 低",
}

_ROW_DATE_RE = re.compile(r"^\|\s*\[(\d{4}-\d{2}-\d{2})\]")


def _escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _format_item_block(item: EnrichedRegulation) -> str:
    badge = _IMPORTANCE_BADGE.get(item.importance, item.importance)
    pdf_hint = " `[PDF]`" if item.is_pdf else ""
    tags_str = " ".join(f"`#{t}`" for t in item.tags) if item.tags else ""
    lines = [
        f"#### [{item.title}]({item.link}){pdf_hint}",
        f"- **来源机构**：{item.agency}（{item.feed_name}） | **发布日期**：{item.published_date} | **重要程度**：{badge}",
        f"- **核心摘要**：{item.summary}",
        f"- **合规关注点**：{item.compliance_impact}",
    ]
    if tags_str:
        lines.append(f"- **关键词**：{tags_str}")
    return "\n".join(lines)


def render_digest_markdown(digest: DailyDigest) -> str:
    """Render a `DailyDigest` into a clean, archival GitHub-Flavored Markdown report."""
    ok_feeds = sum(1 for r in digest.fetch_results if r.status == "ok")
    total_feeds = len(digest.fetch_results)
    high_count = len(digest.high_importance_items)

    lines: list[str] = [
        f"# 法规与合规动态日报（{digest.digest_date}）",
        "",
        (
            f"> 生成时间：{digest.generated_at} ｜ "
            f"数据源状态：{ok_feeds}/{total_feeds} 成功 ｜ "
            f"有效动态：**{len(digest.items)}** 条（重点 **{high_count}** 条，已去噪 {digest.filtered_out_count} 条） ｜ "
            f"模型：`{digest.model_name}`"
        ),
        "",
        "## 📌 今日监管风向综述",
        "",
        digest.executive_summary,
        "",
    ]

    if digest.key_highlights:
        lines.append("## 🔥 今日必读要点")
        lines.append("")
        for idx, highlight in enumerate(digest.key_highlights, start=1):
            lines.append(f"{idx}. {highlight}")
        lines.append("")

    high_items = digest.high_importance_items
    if high_items:
        lines.append("## 🚨 重点关注（高优先级）")
        lines.append("")
        for item in high_items:
            lines.append(
                f"- **[{item.agency}] [{item.title}]({item.link})**（{item.published_date}）：{item.summary}"
            )
        lines.append("")

    if digest.items:
        lines.append("## 📚 分类法规与实务动态")
        lines.append("")
        grouped: dict[str, list[EnrichedRegulation]] = defaultdict(list)
        for item in digest.items:
            grouped[item.category].append(item)

        ordered_categories = [c for c in CATEGORY_ORDER if c in grouped]
        for extra_cat in grouped:
            if extra_cat not in ordered_categories:
                ordered_categories.append(extra_cat)

        for cat in ordered_categories:
            cat_items = grouped[cat]
            lines.append(f"### {cat}（{len(cat_items)}）")
            lines.append("")
            for item in cat_items:
                lines.append(_format_item_block(item))
                lines.append("")
    else:
        lines.append("## 📚 分类法规与实务动态")
        lines.append("")
        lines.append("_今日无符合合规关注标准的新增法规或实务文章。_")
        lines.append("")

    # Collapsible feed health diagnostics table
    if digest.fetch_results:
        lines.extend(
            [
                "---",
                "",
                "<details>",
                f"<summary>📡 数据源抓取健康状态（{ok_feeds}/{total_feeds} 正常）</summary>",
                "",
                "| 数据源 | 所属机构 | 模式 | 状态 | 抓取数 | 耗时 (ms) | 备注 |",
                "| --- | --- | --- | :---: | :---: | :---: | --- |",
            ]
        )
        for res in digest.fetch_results:
            status_icon = "✅" if res.status == "ok" else ("⏭️" if res.status == "skipped" else "❌")
            note = _escape_md_cell(res.error or "-")
            lines.append(
                f"| {_escape_md_cell(res.feed_name)} | {_escape_md_cell(res.agency)} | "
                f"`{res.source_type}` | {status_icon} | {res.fetched_count} | {res.duration_ms} | {note} |"
            )
        lines.extend(["", "</details>", ""])

    return "\n".join(lines).rstrip() + "\n"


def update_readme_index(
    readme_path: Path,
    digest: DailyDigest,
    max_entries: int = 30,
) -> str:
    """Idempotently upsert today's digest row between README index markers."""
    if not readme_path.exists():
        raise FileNotFoundError(f"README.md not found at {readme_path}")

    original = readme_path.read_text(encoding="utf-8")
    start_idx = original.find(INDEX_START_MARKER)
    end_idx = original.find(INDEX_END_MARKER)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        raise ValueError(
            f"README.md is missing valid {INDEX_START_MARKER} ... {INDEX_END_MARKER} markers."
        )

    existing_block = original[start_idx + len(INDEX_START_MARKER) : end_idx]
    rows_by_date: dict[str, str] = {}
    for line in existing_block.splitlines():
        m = _ROW_DATE_RE.match(line.strip())
        if m:
            rows_by_date[m.group(1)] = line.strip()

    preview = _escape_md_cell(digest.executive_summary)
    if len(preview) > 90:
        preview = preview[:89].rstrip() + "…"

    new_row = (
        f"| [{digest.digest_date}](digests/{digest.digest_date}.md) | "
        f"{len(digest.items)} 条（重点 {len(digest.high_importance_items)}） | "
        f"{preview} |"
    )
    rows_by_date[digest.digest_date] = new_row

    sorted_dates = sorted(rows_by_date.keys(), reverse=True)[:max_entries]
    table_lines = [
        "| 日期 | 动态统计 | 今日监管风向速览 |",
        "| --- | :---: | --- |",
        *[rows_by_date[d] for d in sorted_dates],
    ]
    new_block = "\n" + "\n".join(table_lines) + "\n"

    updated = (
        original[: start_idx + len(INDEX_START_MARKER)]
        + new_block
        + original[end_idx:]
    )
    readme_path.write_text(updated, encoding="utf-8")
    return updated
