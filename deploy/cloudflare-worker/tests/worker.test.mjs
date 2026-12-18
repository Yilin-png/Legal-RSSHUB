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

const FIXTURE_ARCHIVE = {
  version: 1,
  updated_at: "2026-12-11T08:30:00+00:00",
  articles: [
    {
      fingerprint: "fixture-amac-001",
      feed_id: "amac_disciplinary_orgs",
      feed_name: "中基协纪律处分决定书（受处分机构）",
      agency: "中国证券投资基金业协会",
      category: "基金自律与纪律处分",
      importance: "高",
      title: "关于对某私募基金管理人作出纪律处分的决定",
      url: "https://www.amac.org.cn/docs/fixture-decision-1.pdf",
      published_at: "2026-12-11T01:00:00+00:00",
      fetched_at: "2026-12-11T08:30:00+00:00",
      summary: "中基协就未按规定备案私募基金产品作出公开谴责与暂停备案处分。",
      compliance_impact: "私募管理人需严守产品备案及信息披露要求。",
      tags: ["中基协", "纪律处分", "私募备案"],
      full_text: "纪律处分决定书全文：经中国证券投资基金业协会查明，该管理人存在违规募集行为。",
      excerpt: "中基协就未按规定备案私募基金产品作出纪律处分。",
      is_pdf: true,
      is_bootstrap: false,
    },
  ],
  digests: [
    {
      digest_date: "2026-12-11",
      generated_at: "2026-12-11 08:30 CST",
      model_name: "gemini-3.8-flash",
      executive_summary: "中基协发布私募纪律处分决定，强化私募基金备案合规要求。",
      key_highlights: ["中基协公开谴责违规私募管理人"],
      item_count: 1,
      high_count: 1,
      markdown: "# 法规与合规动态日报（2026-12-11）\n\n中基协纪律处分要点汇总。",
      github_digest_url: "https://github.com/Yilin-png/Legal-RSSHUB/blob/main/digests/2026-12-11.md",
      is_bootstrap: false,
    },
  ],
};

function buildTestEnv({ archivePayload = FIXTURE_ARCHIVE, ...overrides } = {}) {
  const feedsDoc = YAML.parse(fs.readFileSync(path.join(REPO_ROOT, "config/feeds.yaml"), "utf-8"));
  const generated = buildLegalReaderData({
    feedsDoc,
    archivePayload,
    diskDigests: [],
    nowIso: "2026-12-11T08:30:00.000Z",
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

test("seed_builder transforms real config/feeds.yaml and live data/reader_archive.json cleanly", () => {
  const liveArchive = JSON.parse(
    fs.readFileSync(path.join(REPO_ROOT, "data/reader_archive.json"), "utf-8"),
  );
  const { generated } = buildTestEnv({ archivePayload: liveArchive });
  // 1 daily digest feed + 33 enabled feeds from config/feeds.yaml
  assert.equal(generated.seedFeeds.length, 34);
  assert.equal(generated.archiveBundle.feeds.length, 34);
  assert.ok(generated.seedArticles.length >= 1);
  assert.ok(generated.archiveBundle.digests.length >= 1);
  assert.ok(generated.opmlXml.includes('<opml version="2.0">'));
  assert.ok(generated.opmlXml.includes("基金自律与纪律处分"));
  assert.ok(generated.opmlXml.includes("律所实务解读"));

  // Regression: law firm articles must map to their own firm feed, not fall back to the first feed (KWM)
  const feedById = new Map(generated.archiveBundle.feeds.map((f) => [f.id, f]));
  const zhonglunArticle = generated.archiveBundle.articles.find(
    (a) => a.agency === "中伦律师事务所",
  );
  if (zhonglunArticle) {
    assert.equal(feedById.get(zhonglunArticle.numeric_feed_id)?.feed_id, "web_zhonglun_articles");
  }
  const junheArticle = generated.archiveBundle.articles.find(
    (a) => a.agency === "君合律师事务所",
  );
  if (junheArticle) {
    assert.equal(feedById.get(junheArticle.numeric_feed_id)?.feed_id, "web_junhe_updates");
  }

  // Legacy agency_* feed_id fallback must still resolve by feed_name / agency before category
  const legacyEnv = buildTestEnv({
    archivePayload: {
      version: 1,
      updated_at: "2026-12-16T00:00:00Z",
      articles: [
        {
          fingerprint: "fp-legacy-zhonglun",
          feed_id: "agency_中伦律师事务所",
          feed_name: "中伦专业文章（官网同步）",
          agency: "中伦律师事务所",
          category: "律所实务解读",
          title: "中伦测试文章",
          url: "https://www.zhonglun.com/research/articles/99999.html",
          published_at: "2026-12-16T00:00:00Z",
          fetched_at: "2026-12-16T00:00:00Z",
        },
      ],
      digests: [],
    },
  });
  const legacyFeedMap = new Map(legacyEnv.generated.archiveBundle.feeds.map((f) => [f.id, f]));
  const legacyArt = legacyEnv.generated.archiveBundle.articles[0];
  assert.equal(legacyFeedMap.get(legacyArt.numeric_feed_id)?.feed_id, "web_zhonglun_articles");
});

test("Worker serves /api/health, /opml, and SPA fallback", async () => {
  resetWorkerCachesForTest();
  const { env } = buildTestEnv();

  const healthRes = await worker.fetch(new Request("https://reader.example.com/api/health"), env);
  assert.equal(healthRes.status, 200);
  const health = await healthRes.json();
  assert.equal(health.status, "ok");
  assert.equal(health.feed_count, 34);
  assert.equal(health.mcp_enabled, true);
  assert.equal(health.mcp_auth_required, false);
  assert.equal(health.is_bootstrap_only, false);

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
  assert.ok(parsedArticle.full_text.includes("纪律处分决定书"));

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
  assert.ok(parsedDigest.markdown.includes("法规与合规动态日报"));

  // GET /mcp -> 405
  const getMcp = await worker.fetch(new Request("https://reader.example.com/mcp"), env);
  assert.equal(getMcp.status, 405);
});

test("Worker /api/chat returns 503 without GEMINI_API_KEY and answers with RAG + failover when configured", async () => {
  resetWorkerCachesForTest();
  const { env: envNoKey } = buildTestEnv();

  const noKeyRes = await worker.fetch(
    new Request("https://reader.example.com/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: "中基协纪律处分有什么案例？" }),
    }),
    envNoKey,
  );
  assert.equal(noKeyRes.status, 503);
  const noKeyJson = await noKeyRes.json();
  assert.equal(noKeyJson.code, "GEMINI_NOT_CONFIGURED");

  // With GEMINI_API_KEY configured + mocked global fetch (first model 503, second succeeds)
  const { handleEdgeChat } = await import("../.cache/test-dist/chat.js");
  const { generated } = buildTestEnv();
  const calledUrls = [];
  const fakeFetch = async (url, init) => {
    calledUrls.push(String(url));
    if (calledUrls.length === 1) {
      return new Response("overloaded", { status: 503 });
    }
    const reqBody = JSON.parse(String(init?.body || "{}"));
    const lastUserText = reqBody.contents?.[reqBody.contents.length - 1]?.parts?.[0]?.text || "";
    assert.ok(lastUserText.includes("纪律处分决定书"), "RAG context should include matched AMAC article");
    return new Response(
      JSON.stringify({
        candidates: [{ content: { parts: [{ text: "根据归档资料，中基协已发布相关纪律处分决定书。" }] } }],
        usageMetadata: { promptTokenCount: 120, candidatesTokenCount: 35 },
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  };

  const chatResult = await handleEdgeChat(
    { message: "最近中基协纪律处分有什么案例？" },
    { GEMINI_API_KEY: "test-key", GEMINI_MODEL: "gemini-3.8-flash", GEMINI_FALLBACK_MODELS: "gemini-3.6-flash" },
    generated.archiveBundle,
    fakeFetch,
  );
  assert.equal(chatResult.status, 200);
  assert.equal(chatResult.payload.model, "gemini-3.6-flash");
  assert.ok(chatResult.payload.reply.includes("纪律处分决定书"));
  assert.ok(chatResult.payload.sources.length >= 1);
  assert.equal(calledUrls.length, 2);
});

