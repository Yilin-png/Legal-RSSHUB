#!/usr/bin/env python3
"""Generate OPML 2.0 from config/feeds.yaml and idempotently sync it to Oksskolten.

Examples:
  # 1. Export OPML locally
  python deploy/reader-stack/scripts/sync_opml.py --output /tmp/legal-rsshub.opml

  # 2. Preview what will be imported/skipped on a running Oksskolten instance
  python deploy/reader-stack/scripts/sync_opml.py \
      --oksskolten-url http://127.0.0.1:3000 \
      --api-key "$OKSSKOLTEN_API_KEY" \
      --preview

  # 3. Sync directly into Oksskolten (creates categories and skips existing feeds)
  python deploy/reader-stack/scripts/sync_opml.py \
      --oksskolten-url http://127.0.0.1:3000 \
      --api-key "$OKSSKOLTEN_API_KEY"
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from legal_digest.config import FeedConfig, FeedsDocument, load_feeds_document  # noqa: E402


def _escape_xml(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def build_opml(
    doc: FeedsDocument,
    rsshub_url: str,
    bridge_url: str,
    include_disabled: bool = False,
) -> str:
    """Build an OPML 2.0 XML document from `config/feeds.yaml`."""
    feeds = doc.feeds if include_disabled else doc.enabled_feeds()
    grouped: dict[str, list[FeedConfig]] = {}
    for feed in feeds:
        grouped.setdefault(feed.category, []).append(feed)

    rsshub_root = rsshub_url.rstrip("/")
    bridge_root = bridge_url.rstrip("/")
    created = datetime.now(tz=UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        "  <head>",
        "    <title>Legal-RSSHUB Feeds</title>",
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
                # Oksskolten deduplicates feeds by `htmlUrl` (defaulting to xmlUrl origin if absent).
                # Keeping `htmlUrl` equal to each unique route URL prevents false duplicate collisions.
                html_url = xml_url
            elif feed.source_type in {"html_list", "json_list", "sitemap"}:
                xml_url = f"{bridge_root}/feeds/{feed.id}.xml"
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


def sync_to_oksskolten(
    opml_xml: str,
    oksskolten_url: str,
    api_key: str | None = None,
    preview: bool = False,
    timeout_seconds: int = 60,
    client: httpx.Client | None = None,
) -> dict:
    """Upload OPML XML to Oksskolten's `/api/opml` or `/api/opml/preview` endpoint."""
    endpoint = "/api/opml/preview" if preview else "/api/opml"
    url = f"{oksskolten_url.rstrip('/')}{endpoint}"
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    files = {"file": ("legal-rsshub.opml", opml_xml.encode("utf-8"), "text/x-opml")}

    if client is not None:
        resp = client.post(url, headers=headers, files=files)
        resp.raise_for_status()
        return resp.json()

    with httpx.Client(timeout=httpx.Timeout(timeout_seconds)) as managed:
        resp = managed.post(url, headers=headers, files=files)
        resp.raise_for_status()
        return resp.json()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate OPML 2.0 from config/feeds.yaml and sync into Oksskolten.",
    )
    parser.add_argument(
        "--config",
        default=str(REPO_ROOT / "config" / "feeds.yaml"),
        help="Path to Legal-RSSHUB feeds.yaml",
    )
    parser.add_argument(
        "--rsshub-url",
        default=os.environ.get("RSSHUB_INTERNAL_URL", "http://rsshub:1200"),
        help="RSSHub base URL reachable from inside the Oksskolten container",
    )
    parser.add_argument(
        "--bridge-url",
        default=os.environ.get("LEGAL_BRIDGE_INTERNAL_URL", "http://legal-bridge:8000"),
        help="legal-bridge base URL reachable from inside the Oksskolten container",
    )
    parser.add_argument(
        "--include-disabled",
        action="store_true",
        help="Include feeds marked enabled: false in config/feeds.yaml",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional local path to write the generated OPML XML file",
    )
    parser.add_argument(
        "--oksskolten-url",
        default=os.environ.get("OKSSKOLTEN_URL"),
        help="Oksskolten base URL (e.g. http://127.0.0.1:3000) for direct API sync",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("OKSSKOLTEN_API_KEY"),
        help="Oksskolten API key (`ok_...`, must include write scope for import)",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Call POST /api/opml/preview without modifying Oksskolten",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    doc = load_feeds_document(Path(args.config))
    opml_xml = build_opml(
        doc=doc,
        rsshub_url=args.rsshub_url,
        bridge_url=args.bridge_url,
        include_disabled=args.include_disabled,
    )

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(opml_xml, encoding="utf-8")
        print(f"Wrote OPML ({len(doc.feeds if args.include_disabled else doc.enabled_feeds())} feeds) to {out_path}")

    if args.oksskolten_url:
        result = sync_to_oksskolten(
            opml_xml=opml_xml,
            oksskolten_url=args.oksskolten_url,
            api_key=args.api_key,
            preview=args.preview,
        )
        if args.preview:
            print(
                f"Preview OK: total={result.get('totalCount')}, "
                f"duplicates={result.get('duplicateCount')}, "
                f"new={int(result.get('totalCount', 0)) - int(result.get('duplicateCount', 0))}"
            )
        else:
            errors = result.get("errors") or []
            print(
                f"Sync complete: imported={result.get('imported')}, "
                f"skipped={result.get('skipped')}, errors={len(errors)}"
            )
            for err in errors:
                print(f"  - ERROR: {err}", file=sys.stderr)
            return 1 if errors else 0
    elif not args.output:
        print(opml_xml)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
