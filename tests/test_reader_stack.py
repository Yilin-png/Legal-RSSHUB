"""Unit tests for deploy/reader-stack (legal-bridge, sync_opml, patches, compose, MCP configs)."""

from __future__ import annotations

import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import respx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
STACK_DIR = REPO_ROOT / "deploy" / "reader-stack"


def _load_module(name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(name, file_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _build_minimal_pdf_bytes(text: str) -> bytes:
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode("latin-1")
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


def test_oksskolten_patches_and_stack_configs_are_valid() -> None:
    patch_dir = STACK_DIR / "oksskolten" / "patches"
    patches = sorted(patch_dir.glob("*.patch"))
    assert [p.name for p in patches] == [
        "0001-ssrf-allowlist-internal-hosts.patch",
        "0002-cjk-pdf-and-rss-fulltext.patch",
        "0003-remote-streamable-http-mcp.patch",
    ]
    for patch in patches:
        content = patch.read_text(encoding="utf-8")
        assert "diff --git " in content

    compose = yaml.safe_load((STACK_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert {"oksskolten", "meilisearch", "rsshub", "legal-bridge", "cloudflared"} <= set(services)

    for json_file in (STACK_DIR / "mcp").glob("*.json"):
        parsed = json.loads(json_file.read_text(encoding="utf-8"))
        assert "mcpServers" in parsed


def test_sync_opml_generates_unique_html_urls_for_all_enabled_feeds() -> None:
    sync_mod = _load_module("sync_opml", STACK_DIR / "scripts" / "sync_opml.py")
    from legal_digest.config import load_feeds_document

    doc = load_feeds_document(REPO_ROOT / "config" / "feeds.yaml")
    xml_text = sync_mod.build_opml(
        doc=doc,
        rsshub_url="http://rsshub:1200",
        bridge_url="http://legal-bridge:8000",
    )

    root = ET.fromstring(xml_text)
    outlines = [el for el in root.findall(".//outline") if el.attrib.get("xmlUrl")]
    assert len(outlines) == len(doc.enabled_feeds())

    # Critical for Oksskolten: htmlUrl must be unique so `getFeedByUrl()` never false-skips RSSHub routes.
    html_urls = [el.attrib["htmlUrl"] for el in outlines]
    assert len(html_urls) == len(set(html_urls))

    xml_urls = {el.attrib["xmlUrl"] for el in outlines}
    assert "http://rsshub:1200/gov/csrc/zfxxgk_zdgk/c101953" in xml_urls
    assert "http://legal-bridge:8000/feeds/amac_disciplinary_orgs.xml" in xml_urls


def test_sync_opml_uploads_to_oksskolten_api() -> None:
    sync_mod = _load_module("sync_opml", STACK_DIR / "scripts" / "sync_opml.py")
    opml = '<?xml version="1.0" encoding="UTF-8"?><opml version="2.0"><body/></opml>'

    with respx.mock:
        preview_route = respx.post("http://127.0.0.1:3000/api/opml/preview").mock(
            return_value=httpx.Response(200, json={"totalCount": 37, "duplicateCount": 5, "feeds": []})
        )
        import_route = respx.post("http://127.0.0.1:3000/api/opml").mock(
            return_value=httpx.Response(200, json={"imported": 32, "skipped": 5, "errors": []})
        )

        with httpx.Client() as client:
            prev = sync_mod.sync_to_oksskolten(
                opml, "http://127.0.0.1:3000", api_key="ok_test_key", preview=True, client=client
            )
            imp = sync_mod.sync_to_oksskolten(
                opml, "http://127.0.0.1:3000", api_key="ok_test_key", preview=False, client=client
            )

    assert preview_route.called
    assert import_route.called
    assert preview_route.calls.last.request.headers["authorization"] == "Bearer ok_test_key"
    assert prev["totalCount"] == 37
    assert imp["imported"] == 32


async def test_legal_bridge_serves_rss_pdf_content_etag_and_opml() -> None:
    bridge_mod = _load_module("legal_bridge_app", STACK_DIR / "legal-bridge" / "app.py")

    amac_html = """<!doctype html>
    <html><body><div class="c-box"><ul>
      <li>
        <a href="./202612/P02026120400001.pdf">纪律处分决定书（测试私募基金有限公司）</a>
        <i>2026-12-04</i>
      </li>
    </ul></div></body></html>
    """
    pdf_bytes = _build_minimal_pdf_bytes("AMAC Sanction: Public Censure for Unfiled Private Fund")

    with respx.mock:
        respx.get("https://www.amac.org.cn/zlgl/jlcf/scfjg/").mock(
            return_value=httpx.Response(200, text=amac_html)
        )
        respx.get("https://www.amac.org.cn/zlgl/jlcf/scfjg/202612/P02026120400001.pdf").mock(
            return_value=httpx.Response(200, content=pdf_bytes)
        )

        async with httpx.AsyncClient() as upstream_client:
            service = bridge_mod.LegalBridgeService(
                config_path=REPO_ROOT / "config" / "feeds.yaml",
                http_client=upstream_client,
            )
            asgi_app = bridge_mod.create_app(service)

            transport = httpx.ASGITransport(app=asgi_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://legal-bridge") as api:
                health = await api.get("/healthz")
                assert health.status_code == 200
                assert health.json()["status"] == "ok"

                feed_resp = await api.get("/feeds/amac_disciplinary_orgs.xml")
                assert feed_resp.status_code == 200
                assert "application/rss+xml" in feed_resp.headers["content-type"]
                assert "ETag" in feed_resp.headers
                assert "AMAC Sanction: Public Censure" in feed_resp.text
                assert "<content:encoded>" in feed_resp.text

                # Conditional GET with matching ETag returns 304 Not Modified.
                cached_resp = await api.get(
                    "/feeds/amac_disciplinary_orgs.xml",
                    headers={"If-None-Match": feed_resp.headers["ETag"]},
                )
                assert cached_resp.status_code == 304

                missing = await api.get("/feeds/nonexistent_feed.xml")
                assert missing.status_code == 404

                opml_resp = await api.get("/opml")
                assert opml_resp.status_code == 200
                assert "<opml" in opml_resp.text
