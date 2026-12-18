/**
 * Edge Gemini Legal RAG Chat handler (`POST /api/chat`) for the Oksskolten web reader.
 *
 * Uses `env.GEMINI_API_KEY` stored securely as a Cloudflare Worker Secret so the browser
 * never sees any API key, and grounds answers in the archived regulations, AMAC OCR PDFs,
 * Red Circle law firm articles, and daily digests.
 */

import type { LegalArchiveBundle, LegalArticleRecord } from "./mcp.js";

export interface ChatHistoryMessage {
  role: "user" | "assistant";
  content: string;
}

export interface ChatRequestBody {
  message?: string;
  suggestion_key?: string;
  article_id?: number;
  history?: ChatHistoryMessage[];
}

export interface ChatEnv {
  GEMINI_API_KEY?: string;
  GEMINI_MODEL?: string;
  GEMINI_FALLBACK_MODELS?: string;
}

export interface ChatResponsePayload {
  reply: string;
  model: string;
  usage: {
    input_tokens: number;
    output_tokens: number;
  };
  sources: Array<{
    id: number;
    title: string;
    url: string;
    agency: string;
    feed_name: string;
    published_at: string;
  }>;
}

const DEFAULT_CHAT_MODEL = "gemini-3.8-flash";
const DEFAULT_CHAT_FALLBACKS = [
  "gemini-3.6-flash",
  "gemini-3.5-flash-lite",
  "gemini-4-hydrogen",
];

const SUGGESTION_PROMPTS: Record<string, string> = {
  recommend: "请从当前归档中精选 5 篇最值得金融与合规法务关注的最新法规、纪律处分或红圈律所实务文章，并简述核心要点。",
  unread: "请梳理当前归档中最新发布的监管动态与中基协纪律处分要点。",
  trending: "请结合近期归档的法规、处罚案例与红圈律所文章，分析当前金融与市场监管的核心趋势。",
  surprise: "请从当前归档中挑选 2–3 篇较有实务启发性的深度法规解读或典型案例进行点评。",
  digest: "请总结最近一期《法规与合规动态日报》的核心监管风向与重点关注事项。",
};

const SYSTEM_INSTRUCTION = `你是 Legal-RSSHUB 法规动态阅读器的内置 AI 合规研究助手，专精中国金融、证券、私募基金（中基协）、银行保险、央行外汇、反垄断与市场监管实务。

请严格遵守以下原则：
1. **严格基于下方检索到的归档资料作答**：引用具体法规、纪律处分决定书或律所文章时，务必使用 Markdown 链接格式 \`[文章标题](原文链接)\` 并注明发文机构、文号（如有）与发布日期。
2. **禁止编造**：如果归档资料中未包含用户询问的具体事实、罚没金额或条款细节，请如实说明“当前归档资料中暂未收录该细节”，不得臆测。
3. **结构清晰、专业精炼**：使用简体中文回答，必要时用要点列表或对比表格呈现合规影响与实务建议。`;

const STOP_WORDS = new Set([
  "请",
  "帮我",
  "一下",
  "最近",
  "哪些",
  "什么",
  "怎么",
  "如何",
  "关于",
  "有关",
  "可以",
  "一下",
  "总结",
  "分析",
  "整理",
  "查询",
  "查一下",
  "告诉我",
  "有没有",
  "相关",
]);

function extractSearchTerms(query: string): string[] {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return [];

  const terms = new Set<string>();
  // 1) English / alphanumeric tokens (length >= 2)
  for (const m of normalized.matchAll(/[a-z0-9_-]{2,}/g)) {
    terms.add(m[0]);
  }
  // 2) CJK runs -> whole run plus 2-char bigrams for fuzzy Chinese matching
  for (const m of normalized.matchAll(/[\u4e00-\u9fff]{2,}/g)) {
    const run = m[0];
    if (!STOP_WORDS.has(run)) {
      terms.add(run);
    }
    if (run.length > 2) {
      for (let i = 0; i <= run.length - 2; i++) {
        const bg = run.slice(i, i + 2);
        if (!STOP_WORDS.has(bg)) {
          terms.add(bg);
        }
      }
    }
  }
  return [...terms].slice(0, 24);
}

export function retrieveRelevantArticles(
  archive: LegalArchiveBundle,
  query: string,
  articleId?: number,
  limit = 8,
): LegalArticleRecord[] {
  const selected: LegalArticleRecord[] = [];
  const seenIds = new Set<number>();

  if (typeof articleId === "number") {
    const pinned = archive.articles.find((a) => a.id === articleId);
    if (pinned) {
      selected.push(pinned);
      seenIds.add(pinned.id);
    }
  }

  const terms = extractSearchTerms(query);
  const scored: Array<{ article: LegalArticleRecord; score: number }> = [];

  for (const article of archive.articles) {
    if (seenIds.has(article.id)) continue;
    if (terms.length === 0) {
      scored.push({ article, score: 0 });
      continue;
    }

    const title = article.title.toLowerCase();
    const agency = article.agency.toLowerCase();
    const feedName = article.feed_name.toLowerCase();
    const category = article.category.toLowerCase();
    const tags = (article.tags || []).join(" ").toLowerCase();
    const summary = (article.summary || "").toLowerCase();
    const fullText = (article.full_text || "").toLowerCase();

    let score = 0;
    for (const term of terms) {
      const weight = term.length >= 3 ? 1.5 : 1;
      if (title.includes(term)) score += 5 * weight;
      if (agency.includes(term) || feedName.includes(term)) score += 4 * weight;
      if (category.includes(term) || tags.includes(term)) score += 3 * weight;
      if (summary.includes(term)) score += 2 * weight;
      if (fullText.includes(term)) score += 1 * weight;
    }
    if (score > 0) {
      scored.push({ article, score });
    }
  }

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    return String(b.article.published_at || "").localeCompare(String(a.article.published_at || ""));
  });

  for (const entry of scored) {
    if (selected.length >= limit) break;
    selected.push(entry.article);
    seenIds.add(entry.article.id);
  }

  // If query is broad and yielded few matches, pad with latest archived items
  if (selected.length < Math.min(limit, 5)) {
    const latest = [...archive.articles].sort((a, b) =>
      String(b.published_at || "").localeCompare(String(a.published_at || "")),
    );
    for (const article of latest) {
      if (selected.length >= Math.min(limit, 6)) break;
      if (seenIds.has(article.id)) continue;
      selected.push(article);
      seenIds.add(article.id);
    }
  }

  return selected;
}

function buildContextBlock(archive: LegalArchiveBundle, articles: LegalArticleRecord[]): string {
  const parts: string[] = [];
  parts.push(
    `当前知识库概览：共归档 ${archive.articles.length} 篇法规/律所文章、${archive.digests.length} 期每日日报（最近更新：${archive.archive_updated_at || archive.generated_at}）。`,
  );

  const latestDigest = archive.digests[0];
  if (latestDigest) {
    const highlights = (latestDigest.key_highlights || []).map((h) => `- ${h}`).join("\n");
    parts.push(
      `### 最新一期日报（${latestDigest.digest_date}）\n${latestDigest.executive_summary || ""}\n${highlights}`.trim(),
    );
  }

  if (articles.length > 0) {
    parts.push("### 检索到的相关归档文章（按相关性排序）");
    for (let i = 0; i < articles.length; i++) {
      const a = articles[i];
      const bodySnippet = (a.full_text || a.summary || a.excerpt || "").slice(0, 2200);
      parts.push(
        [
          `[${i + 1}] 标题：${a.title}`,
          `机构/来源：${a.agency}（${a.feed_name}） | 板块：${a.category} | 发布日期：${String(a.published_at || "").slice(0, 10)} | 链接：${a.url}`,
          `内容：\n${bodySnippet}`,
        ].join("\n"),
      );
    }
  }

  return parts.join("\n\n");
}

function resolveCandidateModels(env: ChatEnv): string[] {
  const primary = (env.GEMINI_MODEL || DEFAULT_CHAT_MODEL).trim();
  const fallbacks = (env.GEMINI_FALLBACK_MODELS || DEFAULT_CHAT_FALLBACKS.join(","))
    .split(",")
    .map((m) => m.trim())
    .filter(Boolean);
  return [...new Set([primary, ...fallbacks].filter(Boolean))];
}

export async function handleEdgeChat(
  body: ChatRequestBody,
  env: ChatEnv,
  archive: LegalArchiveBundle,
  fetchImpl: typeof fetch = fetch,
): Promise<{ status: number; payload: ChatResponsePayload | { error: string; code: string } }> {
  const apiKey = (env.GEMINI_API_KEY || "").trim();
  if (!apiKey) {
    return {
      status: 503,
      payload: {
        error: "GEMINI_API_KEY is not configured in Cloudflare Worker Secrets.",
        code: "GEMINI_NOT_CONFIGURED",
      },
    };
  }

  const rawMessage = String(body.message || "").trim();
  const suggestionPrompt = body.suggestion_key ? SUGGESTION_PROMPTS[body.suggestion_key] : "";
  const userPrompt = rawMessage || suggestionPrompt;
  if (!userPrompt) {
    return {
      status: 400,
      payload: {
        error: "Message is required.",
        code: "EMPTY_MESSAGE",
      },
    };
  }

  const history = Array.isArray(body.history) ? body.history.slice(-8) : [];
  const searchQuery = [
    userPrompt,
    ...history
      .filter((m) => m && m.role === "user" && typeof m.content === "string")
      .slice(-2)
      .map((m) => m.content),
  ].join(" ");

  const retrieved = retrieveRelevantArticles(archive, searchQuery, body.article_id, 8);
  const contextBlock = buildContextBlock(archive, retrieved);

  const contents: Array<{ role: "user" | "model"; parts: Array<{ text: string }> }> = [];
  for (const turn of history) {
    if (!turn || !turn.content || !String(turn.content).trim()) continue;
    contents.push({
      role: turn.role === "assistant" ? "model" : "user",
      parts: [{ text: String(turn.content).slice(0, 3000) }],
    });
  }
  contents.push({
    role: "user",
    parts: [
      {
        text: `【参考归档资料】\n${contextBlock}\n\n【用户问题】\n${userPrompt}`,
      },
    ],
  });

  const models = resolveCandidateModels(env);
  let lastError = "Gemini API request failed";

  for (const model of models) {
    const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(apiKey)}`;
    try {
      const res = await fetchImpl(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          system_instruction: { parts: [{ text: SYSTEM_INSTRUCTION }] },
          contents,
        }),
      });

      if (!res.ok) {
        const errText = await res.text();
        lastError = `HTTP ${res.status} on ${model}: ${errText.slice(0, 200)}`;
        continue;
      }

      const data = (await res.json()) as {
        candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
        usageMetadata?: { promptTokenCount?: number; candidatesTokenCount?: number };
      };
      const reply = (data.candidates?.[0]?.content?.parts || [])
        .map((p) => p.text || "")
        .join("")
        .trim();

      if (!reply) {
        lastError = `Empty response from ${model}`;
        continue;
      }

      return {
        status: 200,
        payload: {
          reply,
          model,
          usage: {
            input_tokens: data.usageMetadata?.promptTokenCount ?? userPrompt.length,
            output_tokens: data.usageMetadata?.candidatesTokenCount ?? reply.length,
          },
          sources: retrieved.map((a) => ({
            id: a.id,
            title: a.title,
            url: a.url,
            agency: a.agency,
            feed_name: a.feed_name,
            published_at: a.published_at,
          })),
        },
      };
    } catch (err) {
      lastError = err instanceof Error ? err.message : String(err);
    }
  }

  return {
    status: 502,
    payload: {
      error: lastError,
      code: "GEMINI_UPSTREAM_ERROR",
    },
  };
}
