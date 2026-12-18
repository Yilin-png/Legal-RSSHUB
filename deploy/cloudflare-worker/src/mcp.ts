/**
 * Stateless Streamable HTTP MCP (JSON-RPC 2.0) implementation for Legal-RSSHUB
 * running on Cloudflare Workers (Free Plan compatible, zero external runtime dependencies).
 */

export interface LegalFeedRecord {
  id: number;
  feed_id: string;
  name: string;
  agency: string;
  category: string;
  category_id: number;
  source_type: string;
  priority: string;
  url: string;
  rss_url: string;
  article_count: number;
}

export interface LegalArticleRecord {
  id: number;
  fingerprint: string;
  feed_id: string;
  numeric_feed_id: number;
  feed_name: string;
  agency: string;
  category: string;
  importance: string;
  title: string;
  url: string;
  published_at: string;
  fetched_at: string;
  summary: string;
  compliance_impact: string;
  tags: string[];
  excerpt: string;
  full_text: string;
  is_pdf: boolean;
  is_bootstrap?: boolean;
}

export interface LegalDigestRecord {
  digest_date: string;
  generated_at: string;
  model_name: string;
  executive_summary: string;
  key_highlights: string[];
  item_count: number;
  high_count: number;
  markdown: string;
  github_digest_url?: string | null;
  is_bootstrap?: boolean;
}

export interface LegalArchiveBundle {
  version: number;
  generated_at: string;
  archive_updated_at: string | null;
  is_bootstrap_only: boolean;
  feeds: LegalFeedRecord[];
  articles: LegalArticleRecord[];
  digests: LegalDigestRecord[];
}

export interface JsonRpcRequest {
  jsonrpc?: string;
  id?: string | number | null;
  method?: string;
  params?: Record<string, unknown>;
}

export interface JsonRpcResponse {
  jsonrpc: "2.0";
  id: string | number | null;
  result?: unknown;
  error?: {
    code: number;
    message: string;
    data?: unknown;
  };
}

const PROTOCOL_VERSION = "2025-03-26";
const SERVER_INFO = {
  name: "legal-rsshub-cloudflare-mcp",
  version: "1.0.0",
};

export const MCP_TOOLS = [
  {
    name: "search_articles",
    description:
      "按关键词检索中国金融监管（证监会/金融监管总局/央行/北交所）、中基协自律规则与PDF纪律处分决定书、市场监管及红圈律所实务文章。支持按监管板块、机构与重要性筛选。",
    inputSchema: {
      type: "object",
      properties: {
        query: {
          type: "string",
          description: "检索关键词（支持中文短语或多个空格分隔词，如 '中基协 纪律处分' 或 '私募 备案'）",
        },
        category: {
          type: "string",
          description:
            "可选监管板块筛选，如：中国证监会、证券与资本市场、银行与保险监管、货币与外汇政策、基金自律与纪律处分、市场监管与反垄断、综合宏观政策、律所实务解读",
        },
        agency: {
          type: "string",
          description: "可选机构或律所名称筛选（子串匹配），如：中国证监会、中基协、金杜",
        },
        importance: {
          type: "string",
          enum: ["高", "中", "低"],
          description: "可选重要性等级筛选",
        },
        limit: {
          type: "integer",
          minimum: 1,
          maximum: 50,
          default: 15,
          description: "返回最大条目数（默认 15，最大 50）",
        },
      },
      required: ["query"],
    },
  },
  {
    name: "list_articles",
    description:
      "按发布时间倒序分页浏览已归档的法规动态、纪律处分决定书与红圈律所实务文章。",
    inputSchema: {
      type: "object",
      properties: {
        category: {
          type: "string",
          description: "可选监管板块名称",
        },
        feed_id: {
          type: "string",
          description: "可选订阅源 ID（例如 csrc_orders、amac_disciplinary_orgs、web_zhonglun_articles）",
        },
        importance: {
          type: "string",
          enum: ["高", "中", "低"],
          description: "可选重要性等级筛选",
        },
        limit: {
          type: "integer",
          minimum: 1,
          maximum: 50,
          default: 20,
        },
        offset: {
          type: "integer",
          minimum: 0,
          default: 0,
        },
      },
    },
  },
  {
    name: "get_article",
    description:
      "根据文章数字 ID 或原文 URL 获取完整正文（含中基协 PDF 抽取正文）、Gemini 合规摘要、实务关注点与标签。",
    inputSchema: {
      type: "object",
      properties: {
        id: {
          type: "integer",
          description: "文章数字 ID（来自 search_articles 或 list_articles）",
        },
        url: {
          type: "string",
          description: "文章原文 URL（与 id 二选一）",
        },
      },
    },
  },
  {
    name: "get_feeds",
    description: "列出 Legal-RSSHUB 当前启用的全部金融监管、中基协与红圈律所监控源及文章计数。",
    inputSchema: {
      type: "object",
      properties: {
        category: {
          type: "string",
          description: "可选监管板块筛选",
        },
      },
    },
  },
  {
    name: "list_digests",
    description: "列出历日《中国金融与市场监管法规日报》概览（日期、综述、核心看点及重要条目统计）。",
    inputSchema: {
      type: "object",
      properties: {
        limit: {
          type: "integer",
          minimum: 1,
          maximum: 30,
          default: 10,
        },
      },
    },
  },
  {
    name: "get_digest",
    description: "获取指定日期（YYYY-MM-DD）的完整 Markdown 法规日报；不传 date 时返回最新一期。",
    inputSchema: {
      type: "object",
      properties: {
        date: {
          type: "string",
          description: "日报日期（YYYY-MM-DD），留空则返回最新一期",
        },
      },
    },
  },
] as const;

function clampInt(val: unknown, fallback: number, min: number, max: number): number {
  if (typeof val !== "number" || !Number.isFinite(val)) return fallback;
  return Math.max(min, Math.min(max, Math.trunc(val)));
}

function tokenizeQuery(raw: string): string[] {
  return raw
    .trim()
    .toLowerCase()
    .split(/[\s,，、;；]+/)
    .filter((token) => token.length > 0);
}

function scoreArticle(article: LegalArticleRecord, tokens: string[], rawLower: string): number {
  const title = article.title.toLowerCase();
  const summary = article.summary.toLowerCase();
  const impact = article.compliance_impact.toLowerCase();
  const tags = article.tags.join(" ").toLowerCase();
  const agency = `${article.agency} ${article.feed_name} ${article.category}`.toLowerCase();
  const body = article.full_text.toLowerCase();

  let score = 0;
  if (rawLower.length > 0 && title.includes(rawLower)) score += 12;
  if (rawLower.length > 0 && summary.includes(rawLower)) score += 6;

  for (const tok of tokens) {
    let tokenHit = false;
    if (title.includes(tok)) {
      score += 8;
      tokenHit = true;
    }
    if (tags.includes(tok)) {
      score += 6;
      tokenHit = true;
    }
    if (agency.includes(tok)) {
      score += 5;
      tokenHit = true;
    }
    if (summary.includes(tok) || impact.includes(tok)) {
      score += 4;
      tokenHit = true;
    }
    if (body.includes(tok)) {
      score += 2;
      tokenHit = true;
    }
    if (!tokenHit) {
      return 0;
    }
  }
  return score;
}

function toolTextResult(payload: unknown) {
  return {
    content: [
      {
        type: "text",
        text: typeof payload === "string" ? payload : JSON.stringify(payload, null, 2),
      },
    ],
  };
}

function toolErrorResult(message: string) {
  return {
    isError: true,
    content: [{ type: "text", text: message }],
  };
}

function executeTool(
  name: string,
  args: Record<string, unknown>,
  bundle: LegalArchiveBundle,
): unknown {
  switch (name) {
    case "search_articles": {
      const query = typeof args.query === "string" ? args.query.trim() : "";
      if (!query) {
        return toolErrorResult("Parameter 'query' must be a non-empty string.");
      }
      const category = typeof args.category === "string" ? args.category.trim() : "";
      const agency = typeof args.agency === "string" ? args.agency.trim().toLowerCase() : "";
      const importance = typeof args.importance === "string" ? args.importance.trim() : "";
      const limit = clampInt(args.limit, 15, 1, 50);

      const tokens = tokenizeQuery(query);
      const rawLower = query.toLowerCase();

      const scored = bundle.articles
        .filter((a) => {
          if (category && a.category !== category) return false;
          if (importance && a.importance !== importance) return false;
          if (
            agency &&
            !a.agency.toLowerCase().includes(agency) &&
            !a.feed_name.toLowerCase().includes(agency)
          ) {
            return false;
          }
          return true;
        })
        .map((a) => ({ article: a, score: scoreArticle(a, tokens, rawLower) }))
        .filter((entry) => entry.score > 0)
        .sort((a, b) => {
          if (b.score !== a.score) return b.score - a.score;
          return b.article.published_at.localeCompare(a.article.published_at);
        });

      return toolTextResult({
        query,
        total_matches: scored.length,
        articles: scored.slice(0, limit).map(({ article: a, score }) => ({
          id: a.id,
          score,
          title: a.title,
          importance: a.importance,
          category: a.category,
          agency: a.agency,
          feed_name: a.feed_name,
          published_at: a.published_at,
          url: a.url,
          tags: a.tags,
          excerpt: a.excerpt,
          is_pdf: a.is_pdf,
        })),
      });
    }

    case "list_articles": {
      const category = typeof args.category === "string" ? args.category.trim() : "";
      const feedId = typeof args.feed_id === "string" ? args.feed_id.trim() : "";
      const importance = typeof args.importance === "string" ? args.importance.trim() : "";
      const limit = clampInt(args.limit, 20, 1, 50);
      const offset = clampInt(args.offset, 0, 0, 10_000);

      const filtered = bundle.articles.filter((a) => {
        if (category && a.category !== category) return false;
        if (feedId && a.feed_id !== feedId) return false;
        if (importance && a.importance !== importance) return false;
        return true;
      });

      return toolTextResult({
        total: filtered.length,
        offset,
        limit,
        has_more: offset + limit < filtered.length,
        articles: filtered.slice(offset, offset + limit).map((a) => ({
          id: a.id,
          title: a.title,
          importance: a.importance,
          category: a.category,
          agency: a.agency,
          feed_id: a.feed_id,
          feed_name: a.feed_name,
          published_at: a.published_at,
          url: a.url,
          tags: a.tags,
          excerpt: a.excerpt,
          is_pdf: a.is_pdf,
        })),
      });
    }

    case "get_article": {
      const id = typeof args.id === "number" ? Math.trunc(args.id) : null;
      const url = typeof args.url === "string" ? args.url.trim() : "";
      if (id === null && !url) {
        return toolErrorResult("Provide either 'id' or 'url'.");
      }
      const found = bundle.articles.find((a) => (id !== null && a.id === id) || (url && a.url === url));
      if (!found) {
        return toolErrorResult("Article not found in archive.");
      }
      return toolTextResult(found);
    }

    case "get_feeds": {
      const category = typeof args.category === "string" ? args.category.trim() : "";
      const feeds = category
        ? bundle.feeds.filter((f) => f.category === category)
        : bundle.feeds;
      return toolTextResult({
        total_feeds: feeds.length,
        archive_updated_at: bundle.archive_updated_at,
        feeds,
      });
    }

    case "list_digests": {
      const limit = clampInt(args.limit, 10, 1, 30);
      return toolTextResult({
        total: bundle.digests.length,
        digests: bundle.digests.slice(0, limit).map((d) => ({
          digest_date: d.digest_date,
          generated_at: d.generated_at,
          item_count: d.item_count,
          high_count: d.high_count,
          executive_summary: d.executive_summary,
          key_highlights: d.key_highlights,
          github_digest_url: d.github_digest_url ?? null,
        })),
      });
    }

    case "get_digest": {
      const date = typeof args.date === "string" ? args.date.trim() : "";
      const digest = date
        ? bundle.digests.find((d) => d.digest_date === date)
        : bundle.digests[0];
      if (!digest) {
        return toolErrorResult(
          date ? `No digest found for date '${date}'.` : "No digests archived yet.",
        );
      }
      return toolTextResult(digest);
    }

    default:
      return toolErrorResult(`Unknown tool: ${name}`);
  }
}

export function handleMcpJsonRpc(
  payload: JsonRpcRequest,
  bundle: LegalArchiveBundle,
): { status: number; body: JsonRpcResponse | null } {
  const id = payload.id ?? null;

  if (payload.jsonrpc !== "2.0" || typeof payload.method !== "string") {
    return {
      status: 400,
      body: {
        jsonrpc: "2.0",
        id,
        error: { code: -32600, message: "Invalid JSON-RPC 2.0 request" },
      },
    };
  }

  switch (payload.method) {
    case "initialize": {
      const clientVersion =
        typeof payload.params?.protocolVersion === "string"
          ? payload.params.protocolVersion
          : PROTOCOL_VERSION;
      return {
        status: 200,
        body: {
          jsonrpc: "2.0",
          id,
          result: {
            protocolVersion: clientVersion || PROTOCOL_VERSION,
            capabilities: {
              tools: { listChanged: false },
            },
            serverInfo: SERVER_INFO,
            instructions:
              "Legal-RSSHUB 中国金融监管、中基协纪律处分与红圈律所实务动态检索服务。请优先调用 search_articles 或 list_digests 检索相关法规与日报。",
          },
        },
      };
    }

    case "notifications/initialized":
    case "notifications/cancelled":
      return { status: 202, body: null };

    case "ping":
      return { status: 200, body: { jsonrpc: "2.0", id, result: {} } };

    case "tools/list":
      return {
        status: 200,
        body: {
          jsonrpc: "2.0",
          id,
          result: { tools: MCP_TOOLS },
        },
      };

    case "tools/call": {
      const toolName = typeof payload.params?.name === "string" ? payload.params.name : "";
      const toolArgs =
        payload.params?.arguments && typeof payload.params.arguments === "object"
          ? (payload.params.arguments as Record<string, unknown>)
          : {};
      if (!toolName) {
        return {
          status: 200,
          body: {
            jsonrpc: "2.0",
            id,
            error: { code: -32602, message: "Missing tool name in tools/call params" },
          },
        };
      }
      const result = executeTool(toolName, toolArgs, bundle);
      return {
        status: 200,
        body: { jsonrpc: "2.0", id, result },
      };
    }

    default:
      return {
        status: 200,
        body: {
          jsonrpc: "2.0",
          id,
          error: { code: -32601, message: `Method not found: ${payload.method}` },
        },
      };
  }
}
