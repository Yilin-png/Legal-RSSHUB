"""Incremental deduplication state store and time-window filtering."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from legal_digest.models import PRIORITY_RANK, RawItem

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm",
    "from",
    "isappinstalled",
    "scene",
    "chksm",
}

_PUNCT_RE = re.compile(r"[\W_]+")


def canonicalize_url(url: str) -> str:
    """Normalize a URL by removing fragments and common tracking query parameters."""
    raw = url.strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    filtered_query.sort()
    normalized_path = parts.path.rstrip("/") or "/"
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            normalized_path,
            urlencode(filtered_query),
            "",
        )
    )


def make_fingerprint(link: str, guid: str | None, title: str, feed_id: str) -> str:
    """Compute a stable SHA-256 fingerprint for an item."""
    canonical = canonicalize_url(link)
    if canonical:
        basis = f"url:{canonical}"
    elif guid and guid.strip():
        basis = f"guid:{feed_id}:{guid.strip()}"
    else:
        basis = f"title:{feed_id}:{normalize_title_key(title)}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def normalize_title_key(title: str) -> str:
    """Create a normalized comparison key to detect duplicate items across feeds."""
    cleaned = _PUNCT_RE.sub("", title.strip().lower())
    return cleaned


class SeenStateStore:
    """JSON-backed persistence of previously processed items."""

    def __init__(self, path: Path, seen: dict[str, dict[str, str]] | None = None) -> None:
        self.path = path
        self.seen: dict[str, dict[str, str]] = seen if seen is not None else {}
        self.was_empty_on_load: bool = len(self.seen) == 0

    @classmethod
    def load(cls, path: Path) -> SeenStateStore:
        """Load state from disk, returning an empty store if the file does not exist."""
        if not path.exists():
            return cls(path=path, seen={})
        raw = json.loads(path.read_text(encoding="utf-8"))
        seen_map = raw.get("seen", {}) if isinstance(raw, dict) else {}
        if not isinstance(seen_map, dict):
            seen_map = {}
        return cls(path=path, seen=dict(seen_map))

    def save(self, now: datetime) -> None:
        """Persist the current seen state back to JSON."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": now.astimezone(UTC).isoformat(),
            "seen": dict(sorted(self.seen.items())),
        }
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def is_seen(self, fingerprint: str) -> bool:
        return fingerprint in self.seen

    def mark_seen(self, items: list[RawItem], now: datetime) -> None:
        """Record items as seen without overwriting earlier first_seen timestamps."""
        iso_now = now.astimezone(UTC).isoformat()
        for item in items:
            if item.fingerprint not in self.seen:
                self.seen[item.fingerprint] = {
                    "first_seen": iso_now,
                    "title": item.title[:120],
                    "feed_id": item.feed_id,
                }

    def prune(self, now: datetime, retention_days: int) -> int:
        """Remove entries older than `retention_days` to keep the JSON file compact."""
        cutoff = now.astimezone(UTC) - timedelta(days=retention_days)
        removed = 0
        for fp in list(self.seen.keys()):
            ts_str = self.seen[fp].get("first_seen")
            if not ts_str:
                continue
            try:
                dt = datetime.fromisoformat(ts_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt < cutoff:
                    del self.seen[fp]
                    removed += 1
            except ValueError:
                continue
        return removed

    def filter_new_items(
        self,
        items: list[RawItem],
        now: datetime,
        lookback_hours: int,
        first_run_max_items: int,
    ) -> tuple[list[RawItem], list[RawItem]]:
        """Filter out seen, stale, and cross-feed duplicate items.

        Returns:
            (selected_new_items, all_items_to_mark_seen)
        """
        now_utc = now.astimezone(UTC)
        cutoff = now_utc - timedelta(hours=lookback_hours)

        unseen: list[RawItem] = []
        seen_fp_batch: set[str] = set()
        for item in items:
            if self.is_seen(item.fingerprint) or item.fingerprint in seen_fp_batch:
                continue
            seen_fp_batch.add(item.fingerprint)
            unseen.append(item)

        # Cross-feed title deduplication: prefer higher priority, then richer content.
        by_title: dict[str, RawItem] = {}
        deduped: list[RawItem] = []
        for item in unseen:
            title_key = normalize_title_key(item.title)
            if not title_key:
                deduped.append(item)
                continue
            existing = by_title.get(title_key)
            if existing is None:
                by_title[title_key] = item
                deduped.append(item)
            else:
                existing_score = (
                    PRIORITY_RANK.get(existing.priority, 1),
                    -len(existing.content),
                )
                candidate_score = (
                    PRIORITY_RANK.get(item.priority, 1),
                    -len(item.content),
                )
                if candidate_score < existing_score:
                    idx = deduped.index(existing)
                    deduped[idx] = item
                    by_title[title_key] = item

        # Apply lookback time window (keep undated items if unseen).
        in_window: list[RawItem] = []
        for item in deduped:
            if item.published_at is None:
                in_window.append(item)
                continue
            pub_utc = (
                item.published_at.astimezone(UTC)
                if item.published_at.tzinfo is not None
                else item.published_at.replace(tzinfo=UTC)
            )
            if pub_utc >= cutoff:
                in_window.append(item)

        # Sort newest first, breaking ties by feed priority.
        in_window.sort(
            key=lambda x: (
                -(x.published_at.timestamp() if x.published_at else now_utc.timestamp()),
                PRIORITY_RANK.get(x.priority, 1),
            )
        )

        # Protect first-ever run from dumping large historical backlogs into the LLM.
        selected = in_window
        if self.was_empty_on_load and len(selected) > first_run_max_items:
            selected = selected[:first_run_max_items]

        # On first run, mark ALL fetched unseen items so historical backlog won't replay tomorrow.
        # On normal runs, mark selected items plus any cross-feed duplicate copies sharing the same title.
        if self.was_empty_on_load:
            to_mark_seen = unseen
        else:
            selected_fps = {item.fingerprint for item in selected}
            selected_titles = {
                normalize_title_key(item.title)
                for item in selected
                if normalize_title_key(item.title)
            }
            to_mark_seen = [
                item
                for item in unseen
                if item.fingerprint in selected_fps
                or normalize_title_key(item.title) in selected_titles
            ]
        return selected, to_mark_seen
