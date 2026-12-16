"""Command-line interface and end-to-end orchestrator for Legal-RSSHUB."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from legal_digest.config import RuntimeConfig, load_feeds_document
from legal_digest.fetcher import enrich_new_items, fetch_all_feeds
from legal_digest.models import DailyDigest, FeedFetchResult, RawItem
from legal_digest.notifiers import build_notifiers, dispatch_notifications
from legal_digest.reader_archive import ReaderArchiveStore
from legal_digest.renderer import render_digest_markdown, update_readme_index
from legal_digest.state import SeenStateStore
from legal_digest.summarizer import GeminiPdfOcr, GeminiSummarizer

logger = logging.getLogger("legal_digest")


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _write_github_step_summary(markdown: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    try:
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(markdown)
            if not markdown.endswith("\n"):
                fh.write("\n")
    except OSError as exc:
        logger.warning("Failed to write GITHUB_STEP_SUMMARY: %s", exc)


def _render_fetch_only_summary(
    digest_date: str,
    results: list[FeedFetchResult],
    new_count: int,
) -> str:
    ok_count = sum(1 for r in results if r.status == "ok")
    lines = [
        f"## 📡 抓取连通性测试报告（{digest_date}）",
        "",
        f"- 数据源成功：**{ok_count}/{len(results)}**",
        f"- 时间窗口内未读新增条目：**{new_count}** 条",
        "",
        "| 数据源 | 机构 | 类型 | 状态 | 抓取数 | 新增数 | 耗时 (ms) | 错误信息 |",
        "| --- | --- | --- | :---: | :---: | :---: | :---: | --- |",
    ]
    for r in results:
        icon = "✅" if r.status == "ok" else "❌"
        err = (r.error or "-").replace("|", "\\|")
        lines.append(
            f"| {r.feed_name} | {r.agency} | `{r.source_type}` | {icon} | "
            f"{r.fetched_count} | {r.new_count} | {r.duration_ms} | {err} |"
        )
    lines.append("")
    return "\n".join(lines)


async def run_pipeline(args: argparse.Namespace) -> int:
    """Execute the daily fetch -> dedup -> enrich -> Gemini -> archive -> notify pipeline."""
    feeds_doc = load_feeds_document(Path(args.config))
    settings = feeds_doc.settings
    runtime = RuntimeConfig.from_env()
    if args.rsshub_url:
        runtime.rsshub_base_url = args.rsshub_url
    if args.model:
        runtime.gemini_model = args.model

    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz=UTC)
    digest_date = args.date or now.astimezone(tz).strftime("%Y-%m-%d")
    lookback_hours = args.lookback_hours or settings.default_lookback_hours

    enabled_feeds = feeds_doc.enabled_feeds()
    feeds_by_id = {f.id: f for f in enabled_feeds}
    logger.info(
        "Starting Legal-RSSHUB run for %s (%d enabled feeds, lookback=%dh, dry_run=%s, fetch_only=%s)",
        digest_date,
        len(enabled_feeds),
        lookback_hours,
        args.dry_run,
        args.fetch_only,
    )

    state_store = SeenStateStore.load(Path(args.state_file))
    fetch_results = await fetch_all_feeds(
        feeds=enabled_feeds,
        rsshub_base_url=runtime.rsshub_base_url,
        settings=settings,
        now=now,
        http_proxy=runtime.http_proxy,
    )

    all_fetched = [item for res in fetch_results for item in res.items]
    ok_feeds = sum(1 for r in fetch_results if r.status == "ok")
    logger.info("Fetched %d raw items from %d/%d feeds.", len(all_fetched), ok_feeds, len(fetch_results))

    selected_items, to_mark_seen = state_store.filter_new_items(
        items=all_fetched,
        now=now,
        lookback_hours=lookback_hours,
        first_run_max_items=settings.first_run_max_items,
    )

    new_counts = Counter(item.feed_id for item in selected_items)
    for res in fetch_results:
        res.new_count = new_counts.get(res.feed_id, 0)

    logger.info(
        "After deduplication & %dh window: %d new items selected (first_run=%s).",
        lookback_hours,
        len(selected_items),
        state_store.was_empty_on_load,
    )

    if args.fetch_only:
        report = _render_fetch_only_summary(digest_date, fetch_results, len(selected_items))
        print(report)
        _write_github_step_summary(report)
        return 0 if ok_feeds > 0 or not enabled_feeds else 1

    if ok_feeds == 0 and enabled_feeds:
        logger.error("All %d feeds failed to fetch; aborting run without advancing state.", len(enabled_feeds))
        _write_github_step_summary(
            _render_fetch_only_summary(digest_date, fetch_results, 0)
        )
        return 1

    reader_archive_arg = args.reader_archive
    reader_archive_path = (
        Path(args.state_file).parent / "reader_archive.json"
        if reader_archive_arg is None
        else (Path(reader_archive_arg) if reader_archive_arg else None)
    )
    archive_store = (
        ReaderArchiveStore.load(reader_archive_path)
        if reader_archive_path is not None and not args.dry_run
        else None
    )

    pdf_ocr_fn = None
    if settings.enable_scanned_pdf_ocr and runtime.gemini_api_key and settings.max_ocr_pdfs_per_run > 0:
        # Prefer lighter/faster Flash models first for PDF OCR to protect primary model quota.
        ocr_models = [*reversed(runtime.gemini_fallback_models), runtime.gemini_model]
        pdf_ocr_fn = GeminiPdfOcr(api_key=runtime.gemini_api_key, models=ocr_models).extract_text

    async def _enrich_archive_backfill(
        already_enriched: list[RawItem],
    ) -> list[RawItem]:
        if not settings.archive_all_fetched or archive_store is None:
            return []
        enriched_by_fp = {item.fingerprint: item for item in already_enriched}
        backfill_candidates = [
            item
            for item in all_fetched
            if item.fingerprint not in enriched_by_fp and archive_store.needs_enrichment(item)
        ]
        # Prioritize newest items first when capping per-run backfill enrichment.
        backfill_candidates.sort(
            key=lambda x: x.published_at.timestamp() if x.published_at else 0.0,
            reverse=True,
        )
        to_enrich = backfill_candidates[: settings.max_archive_enrich_per_run]
        if to_enrich:
            logger.info(
                "Enriching %d/%d unarchived full-feed items for reader archive.",
                len(to_enrich),
                len(backfill_candidates),
            )
            backfill_enriched = await enrich_new_items(
                items=to_enrich,
                feeds_by_id=feeds_by_id,
                settings=settings,
                http_proxy=runtime.http_proxy,
                pdf_ocr_fn=pdf_ocr_fn,
            )
            for item in backfill_enriched:
                enriched_by_fp[item.fingerprint] = item
        return [enriched_by_fp.get(item.fingerprint, item) for item in all_fetched]

    if not selected_items and not args.force_notify:
        logger.info("No new items found and --force-notify is off; nothing to summarize or push.")
        if not args.dry_run and to_mark_seen:
            state_store.mark_seen(to_mark_seen, now=now)
            state_store.prune(now=now, retention_days=settings.state_retention_days)
            state_store.save(now=now)
        if archive_store is not None and settings.archive_all_fetched and all_fetched:
            all_enriched = await _enrich_archive_backfill([])
            added_articles, total_articles = archive_store.merge_run(
                digest=None,
                raw_items=[],
                markdown="",
                now=now,
                max_articles=settings.archive_max_articles,
                retention_days=settings.state_retention_days,
                all_raw_items=all_enriched,
                max_content_chars=settings.archive_max_content_chars,
            )
            archive_store.save()
            logger.info(
                "Updated reader archive with full-feed items (+%d new, %d total).",
                added_articles,
                total_articles,
            )
        _write_github_step_summary(
            f"## ⚖️ 法规日报（{digest_date}）\n\n"
            f"今日监控 {ok_feeds}/{len(fetch_results)} 个信息源正常运行，暂无新增法规或律所文章更新。\n"
        )
        return 0

    # Enrich newly selected items first (HTML detail, text PDF, and Gemini OCR for scanned PDFs).
    if selected_items:
        selected_items = await enrich_new_items(
            items=selected_items,
            feeds_by_id=feeds_by_id,
            settings=settings,
            http_proxy=runtime.http_proxy,
            pdf_ocr_fn=pdf_ocr_fn,
        )

    github_url = runtime.build_digest_github_url(digest_date)
    if selected_items:
        summarizer = GeminiSummarizer(
            api_key=runtime.gemini_api_key,
            model_name=runtime.gemini_model,
            settings=settings,
            fallback_models=runtime.gemini_fallback_models,
        )
        digest = summarizer.summarize(
            items=selected_items,
            fetch_results=fetch_results,
            digest_date=digest_date,
            now=now,
            github_digest_url=github_url,
        )
    else:
        digest = DailyDigest(
            digest_date=digest_date,
            generated_at=now.astimezone(tz).strftime("%Y-%m-%d %H:%M CST"),
            model_name=runtime.gemini_model,
            executive_summary="今日监控的各金融监管机构、中基协及红圈律所渠道暂无新增法规或实务文章更新。",
            key_highlights=[],
            items=[],
            filtered_out_count=0,
            total_new_items=0,
            fetch_results=fetch_results,
            github_digest_url=github_url,
        )

    markdown = render_digest_markdown(digest)
    _write_github_step_summary(markdown)

    if args.preview_output:
        preview_path = Path(args.preview_output)
        preview_path.parent.mkdir(parents=True, exist_ok=True)
        preview_path.write_text(markdown, encoding="utf-8")
        logger.info("Wrote preview markdown to %s", preview_path)

    if args.dry_run:
        logger.info("Dry-run enabled: skipping archive writes, state updates, and notifications.")
        if not args.preview_output:
            print(markdown)
        return 0

    # Persist deduplication state even if all fetched items were filtered out as non-relevant noise.
    state_store.mark_seen(to_mark_seen, now=now)
    pruned = state_store.prune(now=now, retention_days=settings.state_retention_days)
    state_store.save(now=now)
    logger.info("Saved state store (%d total fingerprints, pruned %d expired).", len(state_store.seen), pruned)

    should_publish = bool(digest.items) or args.force_notify
    if not should_publish:
        logger.info(
            "All %d new items were filtered out as non-relevant noise; skipping digest archive & webhook push.",
            digest.total_new_items,
        )
        if archive_store is not None and settings.archive_all_fetched and all_fetched:
            all_enriched = await _enrich_archive_backfill(selected_items)
            added_articles, total_articles = archive_store.merge_run(
                digest=None,
                raw_items=selected_items,
                markdown="",
                now=now,
                max_articles=settings.archive_max_articles,
                retention_days=settings.state_retention_days,
                all_raw_items=all_enriched,
                max_content_chars=settings.archive_max_content_chars,
            )
            archive_store.save()
            logger.info(
                "Updated reader archive with full-feed items (+%d new, %d total).",
                added_articles,
                total_articles,
            )
        return 0

    digest_path = Path(args.digests_dir) / f"{digest_date}.md"
    digest_path.parent.mkdir(parents=True, exist_ok=True)
    digest_path.write_text(markdown, encoding="utf-8")
    logger.info("Archived daily digest to %s", digest_path)

    readme_path = Path(args.readme)
    if readme_path.exists():
        update_readme_index(readme_path, digest, max_entries=settings.max_readme_entries)
        logger.info("Updated README digest index at %s", readme_path)

    if archive_store is not None:
        all_enriched = await _enrich_archive_backfill(selected_items)
        added_articles, total_articles = archive_store.merge_run(
            digest=digest,
            raw_items=selected_items,
            markdown=markdown,
            now=now,
            max_articles=settings.archive_max_articles,
            retention_days=settings.state_retention_days,
            all_raw_items=all_enriched if settings.archive_all_fetched else None,
            max_content_chars=settings.archive_max_content_chars,
        )
        archive_store.save()
        logger.info(
            "Updated reader archive at %s (+%d new, %d total articles, %d digests).",
            reader_archive_path,
            added_articles,
            total_articles,
            len(archive_store.payload.digests),
        )

    if args.export_json:
        export_path = Path(args.export_json)
        export_path.parent.mkdir(parents=True, exist_ok=True)
        export_path.write_text(digest.model_dump_json(indent=2), encoding="utf-8")
        logger.info("Exported serialized digest payload to %s", export_path)

    if not args.skip_notify:
        notifiers = build_notifiers(runtime)
        results = await dispatch_notifications(notifiers, digest)
        failed = [r for r in results if not r.success]
        if failed:
            logger.error("Some notifications failed: %s", [r.model_dump() for r in failed])

    return 0


async def run_notify(args: argparse.Namespace) -> int:
    """Dispatch Webhook notifications from a previously exported `DailyDigest` JSON file."""
    digest_file = Path(args.digest_json)
    if not digest_file.exists():
        logger.info("No digest JSON found at %s; skipping webhook notifications.", digest_file)
        return 0

    digest = DailyDigest.model_validate_json(digest_file.read_text(encoding="utf-8"))
    runtime = RuntimeConfig.from_env()
    notifiers = build_notifiers(runtime)
    results = await dispatch_notifications(notifiers, digest)
    for res in results:
        status = "OK" if res.success else "FAILED"
        logger.info("[%s] %s: %s", status, res.channel, res.detail)
    failed = [r for r in results if not r.success]
    return 1 if (failed and args.strict) else 0


def run_validate_config(args: argparse.Namespace) -> int:
    """Validate `config/feeds.yaml` schema and print a concise summary."""
    doc = load_feeds_document(Path(args.config))
    enabled = doc.enabled_feeds()
    by_type = Counter(f.source_type for f in enabled)
    print(
        f"Config valid: {len(doc.feeds)} total feeds, {len(enabled)} enabled "
        f"({dict(by_type)})."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="legal-digest",
        description="Automated Chinese financial, AMAC & Red Circle law firm daily digest pipeline.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_p = subparsers.add_parser("run", help="Fetch feeds, summarize with Gemini, archive, and optionally notify.")
    run_p.add_argument("--config", default="config/feeds.yaml", help="Path to feeds YAML config")
    run_p.add_argument("--state-file", default="data/seen_items.json", help="Path to deduplication state JSON")
    run_p.add_argument(
        "--reader-archive",
        default=None,
        help="Path to rolling reader_archive.json (defaults next to --state-file; pass '' to disable)",
    )
    run_p.add_argument("--digests-dir", default="digests", help="Directory for archival YYYY-MM-DD.md digests")
    run_p.add_argument("--readme", default="README.md", help="Path to README.md index file")
    run_p.add_argument("--rsshub-url", default=None, help="Override RSSHUB_BASE_URL")
    run_p.add_argument("--model", default=None, help="Override GEMINI_MODEL")
    run_p.add_argument("--lookback-hours", type=int, default=None, help="Override lookback window in hours")
    run_p.add_argument("--date", default=None, help="Override digest date (YYYY-MM-DD)")
    run_p.add_argument("--dry-run", action="store_true", help="Preview digest without writing repo files or notifying")
    run_p.add_argument("--fetch-only", action="store_true", help="Test feed connectivity without calling Gemini")
    run_p.add_argument("--force-notify", action="store_true", help="Generate/push heartbeat even when no new items exist")
    run_p.add_argument("--skip-notify", action="store_true", help="Skip Webhook dispatch (pair with `notify` after git push)")
    run_p.add_argument("--export-json", default=None, help="Export DailyDigest JSON for deferred `notify` step")
    run_p.add_argument("--preview-output", default=None, help="Write rendered Markdown preview to a separate file")

    notify_p = subparsers.add_parser("notify", help="Send Webhook notifications from an exported digest JSON.")
    notify_p.add_argument("--digest-json", required=True, help="Path to exported DailyDigest JSON")
    notify_p.add_argument("--strict", action="store_true", help="Exit non-zero if any Webhook channel fails")

    val_p = subparsers.add_parser("validate-config", help="Validate config/feeds.yaml syntax and schema.")
    val_p.add_argument("--config", default="config/feeds.yaml", help="Path to feeds YAML config")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(verbose=args.verbose)

    if args.command == "validate-config":
        return run_validate_config(args)
    if args.command == "notify":
        return asyncio.run(run_notify(args))
    if args.command == "run":
        return asyncio.run(run_pipeline(args))
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
