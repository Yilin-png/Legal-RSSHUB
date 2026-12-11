import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import YAML from "yaml";
import { buildLegalReaderData } from "../scripts/seed_builder.mjs";
import worker, { resetWorkerCachesForTest } from "../.cache/test-dist/index.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");

function buildTestEnv(overrides = {}) {
  const feedsDoc = YAML.parse(fs.readFileSync(path.join(REPO_ROOT, "config/feeds.yaml"), "utf-8"));
  const archivePayload = JSON.parse(
    fs.readFileSync(path.join(REPO_ROOT, "data/reader_archive.json"), "utf-8"),
  );
  const generated = buildLegalReaderData({
    feedsDoc,
    archivePayload,
    diskDigests: [],
    nowIso: "2026-12-11T00:30:00.000Z",
  });

  const archiveJson = JSON.stringify(generated.archiveBundle);
  const opmlXml = generated.opmlXml;

  const env = {
    READER_TITLE: "Legal-RSSHUB 测试阅读器",
    MCP_HTTP_ENABLED: "1",
    MCP_HTTP_PATH: "/mcp",
    ASSETS: {
      async fetch(input) {
        const req = input instanceof Request ? input : new Request(input);
        const pathname = new URL(req.url).pathname;
        if (pathname === "/_legal-data/archive.json") {
          return new Response(archiveJson, {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (pathname === "/_legal-data/opml.xml") {
          return new Response(opmlXml, {
            status: 200,
            headers: { "Content-Type": "text/x-opml" },
          });
        }
        return new Response("<html><body>Oksskolten SPA</body></html>", {
          status: 200,
          headers: { "Content-Type": "text/html" },
        });
      },
    },
    ...overrides,
  };
  return { env, generated };
}

test("seed_builder transforms real config/feeds.yaml and bootstrap archive cleanly", () => {
  const { generated } = buildTestEnv();
  // 1 daily digest feed + 37 enabled feeds from config/feeds.yaml
  assert.equal(generated.seedFeeds.length, 38);
  assert.equal(generated.archiveBundle.feeds.length, 38);
  assert.ok(generated.seedArticles.length >= 4);
  assert.ok(generated.archiveBundle.digests.length >= 1);
  assert.equal(generated.archiveBundle.is_bootstrap_only, true);
  assert.ok(generated.opmlXml.includes('<opml version="2.0">'));
  assert.ok(generated.opmlXml.includes("基金自律与纪律处分"));
  assert.ok(generated.opmlXml.includes("律所实务解读"));
});

test("Worker serves /api/health, /opml, and SPA fallback", async () => {
  resetWorkerCachesForTest();
  const { env } = buildTestEnv();

  const healthRes = await worker.fetch(new Request("https://reader.example.com/api/health"), env);
  assert.equal(healthRes.status, 200);
  const health = await healthRes.json();
  assert.equal(health.status, "ok");
  assert.equal(health.feed_count, 38);
  assert.equal(health.mcp_enabled, true);
  assert.equal(health.mcp_auth_required, false);

  const opmlRes = await worker.fetch(new Request("https://reader.example.com/opml"), env);
  assert.equal(opmlRes.status, 200);
  assert.match(opmlRes.headers.get("Content-Type") || "", /text\/x-opml/);
  const xml = await opmlRes.text();
  assert.ok(xml.includes("中基协"));

  const spaRes = await worker.fetch(new Request("https://reader.example.com/inbox"), env);
  assert.equal(spaRes.status, 200);
  assert.match(await spaRes.text(), /Oksskolten SPA/);
});

test("Worker enforces Bearer MCP_AUTH_TOKEN when configured and handles MCP lifecycle & tools", async () => {
  resetWorkerCachesForTest();
  const { env } = buildTestEnv({ MCP_AUTH_TOKEN: "super-secret-token" });

  // Missing token -> 401
  const unauth = await worker.fetch(
    new Request("https://reader.example.com/mcp", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }),
    }),
    env,
  );
  assert.equal(unauth.status, 401);

  // Wrong token -> 401
  const wrong = await worker.fetch(
    new Request("https://reader.example.com/mcp", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer wrong-token",
      },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} }),
    }),
    env,
  );
  assert.equal(wrong.status, 401);

  const authedPost = (body) =>
    worker.fetch(
      new Request("https://reader.example.com/mcp", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: "Bearer super-secret-token",
        },
        body: JSON.stringify(body),
      }),
      env,
    );

  // initialize
  const initRes = await authedPost({
    jsonrpc: "2.0",
    id: 1,
    method: "initialize",
    params: { protocolVersion: "2025-03-26" },
  });
  assert.equal(initRes.status, 200);
  const initJson = await initRes.json();
  assert.equal(initJson.result.serverInfo.name, "legal-rsshub-cloudflare-mcp");

  // notifications/initialized -> 202
  const notifRes = await authedPost({
    jsonrpc: "2.0",
    method: "notifications/initialized",
  });
  assert.equal(notifRes.status, 202);

  // tools/list -> 6 tools
  const listRes = await authedPost({ jsonrpc: "2.0", id: 2, method: "tools/list" });
  const listJson = await listRes.json();
  assert.equal(listJson.result.tools.length, 6);

  // tools/call -> search_articles (Chinese keyword)
  const searchRes = await authedPost({
    jsonrpc: "2.0",
    id: 3,
    method: "tools/call",
    params: {
      name: "search_articles",
      arguments: { query: "中基协 纪律处分" },
    },
  });
  const searchJson = await searchRes.json();
  const parsedSearch = JSON.parse(searchJson.result.content[0].text);
  assert.ok(parsedSearch.total_matches >= 1);
  const hitId = parsedSearch.articles[0].id;

  // tools/call -> get_article
  const getRes = await authedPost({
    jsonrpc: "2.0",
    id: 4,
    method: "tools/call",
    params: { name: "get_article", arguments: { id: hitId } },
  });
  const getJson = await getRes.json();
  const parsedArticle = JSON.parse(getJson.result.content[0].text);
  assert.equal(parsedArticle.id, hitId);
  assert.ok(parsedArticle.full_text.includes("中基协"));

  // tools/call -> get_digest
  const digestRes = await authedPost({
    jsonrpc: "2.0",
    id: 5,
    method: "tools/call",
    params: { name: "get_digest", arguments: {} },
  });
  const digestJson = await digestRes.json();
  const parsedDigest = JSON.parse(digestJson.result.content[0].text);
  assert.equal(parsedDigest.digest_date, "2026-12-11");
  assert.ok(parsedDigest.markdown.includes("法规日报"));

  // GET /mcp -> 405
  const getMcp = await worker.fetch(new Request("https://reader.example.com/mcp"), env);
  assert.equal(getMcp.status, 405);
});
