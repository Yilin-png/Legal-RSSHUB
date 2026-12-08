"""Tests for incremental deduplication, cross-feed title merging, lookback window, and pruning."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from legal_digest.models import RawItem
from legal_digest.state import SeenStateStore, canonicalize_url, make_fingerprint


def _make_item(
    *,
    title: str,
    link: str,
    feed_id: str = "csrc_orders",
    priority: str = "high",
    content: str = "正文内容",
    published_at: datetime | None = None,
) -> RawItem:
    return RawItem(
        fingerprint=make_fingerprint(link=link, guid=None, title=title, feed_id=feed_id),
        feed_id=feed_id,
        feed_name="测试源",
        agency="测试机构",
        feed_category="证券与资本市场",
        priority=priority,  # type: ignore[arg-type]
        title=title,
        link=link,
        published_at=published_at,
        content=content,
    )


def test_canonicalize_url_strips_tracking_and_fragments() -> None:
    u1 = "https://Example.COM/doc/123/?utm_source=wechat&b=2&a=1#section"
    u2 = "https://example.com/doc/123?a=1&b=2&from=timeline"
    assert canonicalize_url(u1) == canonicalize_url(u2)
    assert canonicalize_url(u1) == "https://example.com/doc/123?a=1&b=2"


def test_cross_feed_dedup_prefers_higher_priority_and_richer_content(tmp_path: Path) -> None:
    now = datetime(2026, 12, 8, 8, 30, tzinfo=UTC)
    store = SeenStateStore(tmp_path / "seen.json", seen={"old_fp": {"first_seen": now.isoformat()}})

    item_low = _make_item(
        title="《私募投资基金监督管理办法》发布！",
        link="https://www.gov.cn/policy/1.html",
        feed_id="gov_bmwj",
        priority="medium",
        content="短摘要",
        published_at=now - timedelta(hours=2),
    )
    item_high = _make_item(
        title="私募投资基金监督管理办法发布",
        link="https://www.csrc.gov.cn/doc/1.html",
        feed_id="csrc_orders",
        priority="high",
        content="完整正文内容，包含详细条款解读与施行日期说明",
        published_at=now - timedelta(hours=1),
    )

    selected, to_mark = store.filter_new_items(
        items=[item_low, item_high],
        now=now,
        lookback_hours=48,
        first_run_max_items=25,
    )
    assert len(selected) == 1
    assert selected[0].feed_id == "csrc_orders"
    assert {item.fingerprint for item in to_mark} == {item_low.fingerprint, item_high.fingerprint}


def test_lookback_window_and_first_run_cap(tmp_path: Path) -> None:
    now = datetime(2026, 12, 8, 8, 30, tzinfo=UTC)
    store = SeenStateStore(tmp_path / "seen.json", seen={})
    assert store.was_empty_on_load is True

    items = [
        _make_item(
            title=f"法规动态 {i}",
            link=f"https://example.com/doc/{i}",
            published_at=now - timedelta(hours=i),
        )
        for i in range(1, 10)
    ]
    # Add one stale item outside 48h window
    stale = _make_item(
        title="过期历史公告",
        link="https://example.com/doc/old",
        published_at=now - timedelta(hours=72),
    )
    items.append(stale)

    selected, to_mark = store.filter_new_items(
        items=items,
        now=now,
        lookback_hours=48,
        first_run_max_items=3,
    )
    assert len(selected) == 3
    # First run marks all fetched unseen items so history won't replay next day.
    assert len(to_mark) == 10


def test_state_persistence_and_pruning(tmp_path: Path) -> None:
    state_file = tmp_path / "seen_items.json"
    now = datetime(2026, 12, 8, 0, 0, tzinfo=UTC)
    store = SeenStateStore(
        state_file,
        seen={
            "expired": {"first_seen": (now - timedelta(days=120)).isoformat(), "title": "old", "feed_id": "a"},
            "fresh": {"first_seen": (now - timedelta(days=10)).isoformat(), "title": "new", "feed_id": "a"},
        },
    )
    removed = store.prune(now=now, retention_days=90)
    assert removed == 1
    assert "expired" not in store.seen
    assert "fresh" in store.seen

    store.save(now=now)
    reloaded = SeenStateStore.load(state_file)
    assert reloaded.was_empty_on_load is False
    assert "fresh" in reloaded.seen
