/**
 * Pure data transformer converting Legal-RSSHUB `config/feeds.yaml`,
 * `data/reader_archive.json`, and `digests/*.md` into:
 *  1. Oksskolten static-mode seed files (`feeds.json`, `articles.json`, `conversations.json`)
 *  2. Edge Worker MCP archive payload (`_legal-data/archive.json`)
 *  3. Standard OPML 2.0 subscription list (`_legal-data/opml.xml`)
 */

const CANONICAL_CATEGORIES = [
  "每日法规日报",
  "中国证监会",
  "证券与资本市场",
  "银行与保险监管",
  "货币与外汇政策",
  "基金自律与纪律处分",
  "市场监管与反垄断",
  "综合宏观政策",
  "律所实务解读",
];

function xmlEscape(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

function normalizeUrl(raw, fallback) {
  const val = (raw ?? "").trim();
  if (val.startsWith("http://") || val.startsWith("https://")) return val;
  return fallback;
}

function deriveFeedUrls(feed, rsshubBaseUrl, bridgeBaseUrl) {
  const rsshubBase = rsshubBaseUrl.replace(/\/+$/, "");
  const bridgeBase = bridgeBaseUrl.replace(/\/+$/, "");
  const sourceType = feed.source_type || "rsshub";

  if (sourceType === "rsshub") {
    const route = `/${String(feed.rsshub_route || "").replace(/^\/+/, "")}`;
    const rssUrl = `${rsshubBase}${route}`;
    const htmlUrl = normalizeUrl(
      feed.site_url || feed.url,
      `https://github.com/Yilin-png/Legal-RSSHUB#feed-${encodeURIComponent(feed.id)}`,
    );
    return { htmlUrl, rssUrl };
  }

  if (sourceType === "rss") {
    const rssUrl = normalizeUrl(feed.url, `${bridgeBase}/feeds/${feed.id}.xml`);
    const htmlUrl = normalizeUrl(feed.site_url || feed.url, rssUrl);
    return { htmlUrl, rssUrl };
  }

  // html_list -> served via legal-bridge in self-hosted mode; official webpage as htmlUrl
  const htmlUrl = normalizeUrl(
    feed.url,
    `https://github.com/Yilin-png/Legal-RSSHUB#feed-${encodeURIComponent(feed.id)}`,
  );
  const rssUrl = `${bridgeBase}/feeds/${encodeURIComponent(feed.id)}.xml`;
  return { htmlUrl, rssUrl };
}

function parseDigestDateFromFilename(filename) {
  const match = String(filename).match(/(\d{4}-\d{2}-\d{2})\.md$/);
  return match ? match[1] : null;
}

function extractDigestHeadline(markdown, digestDate) {
  const lines = String(markdown || "").split(/\r?\n/);
  for (const line of lines) {
    const trimmed = line.trim();
    if (trimmed.startsWith("# ")) {
      return trimmed.replace(/^#\s+/, "").trim();
    }
  }
  return `中国金融与市场监管法规日报（${digestDate}）`;
}

function extractDigestSummary(markdown) {
  const text = String(markdown || "")
    .replace(/^#.*$/gm, "")
    .replace(/^>.*$/gm, "")
    .replace(/\s+/g, " ")
    .trim();
  return text.slice(0, 260);
}

/**
 * Build Oksskolten seed arrays, Edge MCP archive bundle, and OPML 2.0 XML.
 */
export function buildLegalReaderData({
  feedsDoc,
  archivePayload = null,
  diskDigests = [],
  rsshubBaseUrl = "https://rsshub.app",
  bridgeBaseUrl = "http://legal-bridge:8000",
  nowIso = new Date().toISOString(),
}) {
  const enabledFeeds = (feedsDoc?.feeds ?? []).filter((f) => f && f.enabled !== false);

  // Determine ordered categories
  const categoryIds = new Map();
  const registerCategory = (name) => {
    const clean = (name || "综合宏观政策").trim();
    if (!categoryIds.has(clean)) {
      categoryIds.set(clean, categoryIds.size + 1);
    }
    return categoryIds.get(clean);
  };
  for (const cat of CANONICAL_CATEGORIES) {
    registerCategory(cat);
  }
  for (const feed of enabledFeeds) {
    registerCategory(feed.category);
  }

  const seedFeeds = [];
  const workerFeeds = [];
  const feedNumericIdByKey = new Map();
  const feedNumericIdByName = new Map();

  // Feed #1: Dedicated Daily Digest stream
  const digestCatId = registerCategory("每日法规日报");
  seedFeeds.push({
    id: 1,
    name: "每日法规日报（Gemini 综述）",
    url: "https://github.com/Yilin-png/Legal-RSSHUB/tree/main/digests",
    rss_url: null,
    rss_bridge_url: null,
    category_id: digestCatId,
    category_name: "每日法规日报",
    lang: "zh",
    type: "rss",
    disabled: 0,
    error_count: 0,
    last_error: null,
    requires_js_challenge: 0,
    etag: null,
    last_modified: null,
    last_content_hash: null,
    next_check_at: null,
    check_interval: null,
    created_at: nowIso,
  });
  workerFeeds.push({
    id: 1,
    feed_id: "daily_digest",
    name: "每日法规日报（Gemini 综述）",
    agency: "Legal-RSSHUB",
    category: "每日法规日报",
    category_id: digestCatId,
    source_type: "digest",
    priority: "high",
    url: "https://github.com/Yilin-png/Legal-RSSHUB/tree/main/digests",
    rss_url: "",
    article_count: 0,
  });
  feedNumericIdByKey.set("daily_digest", 1);

  for (const feed of enabledFeeds) {
    const numId = seedFeeds.length + 1;
    const catName = (feed.category || "综合宏观政策").trim();
    const catId = registerCategory(catName);
    const { htmlUrl, rssUrl } = deriveFeedUrls(feed, rsshubBaseUrl, bridgeBaseUrl);
    const rawName = String(feed.name || feed.id).trim();
    const displayName =
      feed.agency && !rawName.includes(feed.agency)
        ? `${feed.agency} · ${rawName}`
        : rawName;

    seedFeeds.push({
      id: numId,
      name: displayName,
      url: htmlUrl,
      rss_url: rssUrl,
      rss_bridge_url: null,
      category_id: catId,
      category_name: catName,
      lang: "zh",
      type: "rss",
      disabled: 0,
      error_count: 0,
      last_error: null,
      requires_js_challenge: 0,
      etag: null,
      last_modified: null,
      last_content_hash: null,
      next_check_at: null,
      check_interval: null,
      created_at: nowIso,
    });
    workerFeeds.push({
      id: numId,
      feed_id: String(feed.id),
      name: displayName,
      agency: String(feed.agency || ""),
      category: catName,
      category_id: catId,
      source_type: String(feed.source_type || "rsshub"),
      priority: String(feed.priority || "medium"),
      url: htmlUrl,
      rss_url: rssUrl,
      article_count: 0,
    });
    feedNumericIdByKey.set(String(feed.id), numId);
    if (rawName) feedNumericIdByName.set(rawName, numId);
    if (displayName) feedNumericIdByName.set(displayName, numId);
  }

  // Merge digests from reader_archive.json + disk digests/*.md
  const digestsByDate = new Map();
  for (const d of archivePayload?.digests ?? []) {
    if (d && d.digest_date) {
      digestsByDate.set(d.digest_date, {
        digest_date: String(d.digest_date),
        generated_at: String(d.generated_at || `${d.digest_date} 08:30 CST`),
        model_name: String(d.model_name || ""),
        executive_summary: String(d.executive_summary || ""),
        key_highlights: Array.isArray(d.key_highlights) ? d.key_highlights.map(String) : [],
        item_count: Number(d.item_count || 0),
        high_count: Number(d.high_count || 0),
        markdown: String(d.markdown || ""),
        github_digest_url: d.github_digest_url ?? null,
        is_bootstrap: Boolean(d.is_bootstrap),
      });
    }
  }
  for (const fileDigest of diskDigests) {
    const date = fileDigest.digest_date || parseDigestDateFromFilename(fileDigest.filename);
    if (!date) continue;
    const existing = digestsByDate.get(date);
    if (!existing || existing.is_bootstrap) {
      digestsByDate.set(date, {
        digest_date: date,
        generated_at: `${date} 08:30 CST`,
        model_name: existing?.model_name || "",
        executive_summary: existing?.executive_summary || extractDigestSummary(fileDigest.markdown),
        key_highlights: existing?.key_highlights ?? [],
        item_count: existing?.item_count ?? 0,
        high_count: existing?.high_count ?? 0,
        markdown: String(fileDigest.markdown || ""),
        github_digest_url:
          existing?.github_digest_url ||
          `https://github.com/Yilin-png/Legal-RSSHUB/blob/main/digests/${date}.md`,
        is_bootstrap: false,
      });
    }
  }

  const orderedDigests = [...digestsByDate.values()].sort((a, b) =>
    b.digest_date.localeCompare(a.digest_date),
  );

  // Build Oksskolten seedArticles & Worker MCP articles
  const seedArticles = [];
  const workerArticles = [];
  let nextArticleId = 1;

  // 1) Add Daily Digests as readable articles in Feed #1
  for (const d of orderedDigests) {
    const id = nextArticleId++;
    const title = extractDigestHeadline(d.markdown, d.digest_date);
    const url =
      d.github_digest_url ||
      `https://github.com/Yilin-png/Legal-RSSHUB/blob/main/digests/${d.digest_date}.md`;
    const publishedAt = `${d.digest_date}T00:30:00.000Z`;
    const summaryParts = [];
    if (d.executive_summary) summaryParts.push(d.executive_summary);
    if (d.key_highlights.length > 0) {
      summaryParts.push(d.key_highlights.map((h) => `- ${h}`).join("\n"));
    }
    const summaryText = summaryParts.join("\n\n");

    seedArticles.push({
      id,
      feed_id: 1,
      title,
      url,
      full_text: d.markdown,
      full_text_translated: null,
      summary: summaryText || null,
      summary_ja: summaryText || null,
      excerpt: (d.executive_summary || title).slice(0, 220),
      lang: "zh",
      og_image: null,
      published_at: publishedAt,
      seen_at: null,
      read_at: null,
      bookmarked_at: null,
      liked_at: null,
      fetched_at: nowIso,
      created_at: publishedAt,
      translated_lang: null,
    });
  }

  // 2) Add archived regulatory & law firm articles
  const rawArticles = Array.isArray(archivePayload?.articles) ? archivePayload.articles : [];
  for (const a of rawArticles) {
    if (!a || !a.title || !a.url) continue;
    const id = nextArticleId++;
    const feedNameKey = String(a.feed_name || "").trim();
    const agencyKey = String(a.agency || "").trim();
    const numericFeedId =
      feedNumericIdByKey.get(String(a.feed_id)) ??
      (feedNameKey ? feedNumericIdByName.get(feedNameKey) : undefined) ??
      (agencyKey
        ? workerFeeds.find((f) => f.agency === agencyKey && f.category === a.category)?.id ??
          workerFeeds.find((f) => f.agency === agencyKey)?.id
        : undefined) ??
      workerFeeds.find((f) => f.category === a.category)?.id ??
      1;
    const publishedAt = a.published_at || nowIso;
    const fetchedAt = a.fetched_at || nowIso;
    const summaryText = String(a.summary || "").trim();
    const fullText = String(a.full_text || summaryText || a.title);
    const excerpt = String(a.excerpt || summaryText || a.title).slice(0, 220);

    seedArticles.push({
      id,
      feed_id: numericFeedId,
      title: String(a.title),
      url: String(a.url),
      full_text: fullText,
      full_text_translated: null,
      summary: summaryText || null,
      summary_ja: summaryText || null,
      excerpt,
      lang: "zh",
      og_image: null,
      published_at: publishedAt,
      seen_at: null,
      read_at: null,
      bookmarked_at: null,
      liked_at: null,
      fetched_at: fetchedAt,
      created_at: publishedAt,
      translated_lang: null,
    });

    workerArticles.push({
      id,
      fingerprint: String(a.fingerprint || a.url),
      feed_id: String(a.feed_id || "unknown"),
      numeric_feed_id: numericFeedId,
      feed_name: String(a.feed_name || ""),
      agency: String(a.agency || ""),
      category: String(a.category || "综合宏观政策"),
      importance: String(a.importance || "中"),
      title: String(a.title),
      url: String(a.url),
      published_at: publishedAt,
      fetched_at: fetchedAt,
      summary: summaryText,
      compliance_impact: String(a.compliance_impact || ""),
      tags: Array.isArray(a.tags) ? a.tags.map(String) : [],
      excerpt,
      full_text: fullText,
      is_pdf: Boolean(a.is_pdf),
      is_bootstrap: Boolean(a.is_bootstrap),
    });
  }

  // Update per-feed article counts
  const countsByNumericFeed = new Map();
  for (const a of seedArticles) {
    countsByNumericFeed.set(a.feed_id, (countsByNumericFeed.get(a.feed_id) || 0) + 1);
  }
  for (const f of workerFeeds) {
    f.article_count = countsByNumericFeed.get(f.id) || 0;
  }

  const isBootstrapOnly =
    workerArticles.length === 0 || workerArticles.every((a) => Boolean(a.is_bootstrap));

  const archiveBundle = {
    version: 1,
    generated_at: nowIso,
    archive_updated_at: archivePayload?.updated_at ?? null,
    is_bootstrap_only: isBootstrapOnly,
    feeds: workerFeeds,
    articles: workerArticles,
    digests: orderedDigests,
  };

  // Generate clean Legal-RSSHUB welcome conversation for Oksskolten chat history
  const firstArticle = seedArticles[0];
  const conversations = [
    {
      id: "legal-rsshub-welcome",
      title: "如何检索法规全文与接入远程 MCP",
      article_id: firstArticle?.id ?? null,
      article_title: firstArticle?.title ?? "Legal-RSSHUB 法规动态阅读器",
      article_url: firstArticle?.url ?? "https://github.com/Yilin-png/Legal-RSSHUB",
      article_og_image: null,
      first_user_message: JSON.stringify([
        { type: "text", text: "如何通过 AI 客户端远程检索本站的金融监管法规与中基协纪律处分案例？" },
      ]),
      first_assistant_preview: JSON.stringify([
        {
          type: "text",
          text: "本站点由 GitHub Actions 每日自动更新并部署在 Cloudflare Workers，内置远程 Streamable HTTP MCP 端点 `/mcp`，支持 Claude Code / Cursor / Codex 直接调用 6 个合规检索工具。",
        },
      ]),
      created_at: nowIso,
      updated_at: nowIso,
      message_count: 2,
      messages: [
        {
          role: "user",
          content: JSON.stringify([
            { type: "text", text: "如何通过 AI 客户端远程检索本站的金融监管法规与中基协纪律处分案例？" },
          ]),
        },
        {
          role: "assistant",
          content: JSON.stringify([
            {
              type: "text",
              text:
                "本站点已原生启用无状态 **Streamable HTTP MCP**（`POST /mcp`），提供以下 6 个只读合规检索工具：\n\n" +
                "- `search_articles`：按关键词、监管板块、机构与重要性检索全文与中基协 PDF 决定书\n" +
                "- `list_articles`：按时间倒序分页浏览最新动态\n" +
                "- `get_article`：读取完整正文与 Gemini 合规摘要\n" +
                "- `get_feeds`：查看全部 37 个监控数据源\n" +
                "- `list_digests` / `get_digest`：检索并读取历日《法规日报》\n\n" +
                "在终端中运行以下命令即可接入 Claude Code：\n\n```bash\nclaude mcp add --transport http legal-rsshub https://<你的域名>/mcp\n```",
            },
          ]),
        },
      ],
    },
  ];

  // Generate OPML 2.0 XML grouped by category
  const byCategory = new Map();
  for (const f of workerFeeds) {
    if (f.source_type === "digest" || !f.rss_url) continue;
    if (!byCategory.has(f.category)) byCategory.set(f.category, []);
    byCategory.get(f.category).push(f);
  }
  const opmlLines = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<opml version="2.0">',
    "  <head>",
    "    <title>Legal-RSSHUB Regulatory &amp; Red Circle Feeds</title>",
    `    <dateCreated>${xmlEscape(nowIso)}</dateCreated>`,
    "  </head>",
    "  <body>",
  ];
  for (const [cat, list] of byCategory.entries()) {
    opmlLines.push(`    <outline text="${xmlEscape(cat)}" title="${xmlEscape(cat)}">`);
    for (const f of list) {
      opmlLines.push(
        `      <outline type="rss" text="${xmlEscape(f.name)}" title="${xmlEscape(f.name)}" xmlUrl="${xmlEscape(f.rss_url)}" htmlUrl="${xmlEscape(f.url)}"/>`,
      );
    }
    opmlLines.push("    </outline>");
  }
  opmlLines.push("  </body>", "</opml>", "");

  return {
    seedFeeds,
    seedArticles,
    conversations,
    archiveBundle,
    opmlXml: opmlLines.join("\n"),
  };
}
