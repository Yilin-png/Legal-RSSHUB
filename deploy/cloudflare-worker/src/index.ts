/**
 * Cloudflare Worker entrypoint for Legal-RSSHUB Reader & Edge Streamable HTTP MCP.
 *
 * - Serves the Oksskolten SPA from Cloudflare Workers Static Assets ($0/month free tier).
 * - Handles `/mcp` (stateless Streamable HTTP MCP), `/api/health`, `/api/archive/meta`, and `/opml`.
 */

import { handleEdgeChat, type ChatRequestBody } from "./chat.js";
import { handleMcpJsonRpc, type JsonRpcRequest, type LegalArchiveBundle } from "./mcp.js";

export interface Env {
  ASSETS: Fetcher;
  READER_TITLE?: string;
  MCP_HTTP_ENABLED?: string;
  MCP_HTTP_PATH?: string;
  MCP_AUTH_TOKEN?: string;
  MCP_ALLOWED_ORIGINS?: string;
  GEMINI_API_KEY?: string;
  GEMINI_MODEL?: string;
  GEMINI_FALLBACK_MODELS?: string;
}

const ARCHIVE_ASSET_URL = "https://assets.local/_legal-data/archive.json";
const OPML_ASSET_URL = "https://assets.local/_legal-data/opml.xml";

let cachedArchive: LegalArchiveBundle | null = null;
let cachedOpml: string | null = null;

function constantTimeEquals(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const ab = enc.encode(a);
  const bb = enc.encode(b);
  if (ab.length !== bb.length) {
    // Still iterate over max length to reduce timing differences.
    let diff = ab.length ^ bb.length;
    const len = Math.max(ab.length, bb.length);
    for (let i = 0; i < len; i++) {
      diff |= (ab[i % ab.length] ?? 0) ^ (bb[i % bb.length] ?? 0);
    }
    return diff === 0;
  }
  let diff = 0;
  for (let i = 0; i < ab.length; i++) {
    diff |= ab[i] ^ bb[i];
  }
  return diff === 0;
}

function parseAllowedOrigins(raw: string | undefined): Set<string> | null {
  if (!raw || !raw.trim()) return null;
  const set = new Set(
    raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean),
  );
  return set.size > 0 ? set : null;
}

function buildCorsHeaders(request: Request, allowedOrigins: Set<string> | null): Headers {
  const headers = new Headers();
  const origin = request.headers.get("Origin");
  if (origin && (!allowedOrigins || allowedOrigins.has(origin) || allowedOrigins.has("*"))) {
    headers.set("Access-Control-Allow-Origin", origin);
    headers.set("Vary", "Origin");
  } else if (!allowedOrigins) {
    headers.set("Access-Control-Allow-Origin", "*");
  }
  headers.set("Access-Control-Allow-Methods", "POST, GET, OPTIONS");
  headers.set("Access-Control-Allow-Headers", "Authorization, Content-Type, Accept, Mcp-Session-Id");
  return headers;
}

function jsonResponse(
  body: unknown,
  status = 200,
  extraHeaders?: Headers,
): Response {
  const headers = new Headers(extraHeaders);
  headers.set("Content-Type", "application/json; charset=utf-8");
  return new Response(JSON.stringify(body), { status, headers });
}

async function loadArchive(env: Env): Promise<LegalArchiveBundle> {
  if (cachedArchive) return cachedArchive;
  const res = await env.ASSETS.fetch(new Request(ARCHIVE_ASSET_URL));
  if (!res.ok) {
    throw new Error(`Archive static asset missing (HTTP ${res.status})`);
  }
  const parsed = (await res.json()) as LegalArchiveBundle;
  cachedArchive = parsed;
  return parsed;
}

async function loadOpml(env: Env): Promise<string> {
  if (cachedOpml !== null) return cachedOpml;
  const res = await env.ASSETS.fetch(new Request(OPML_ASSET_URL));
  if (!res.ok) {
    throw new Error(`OPML static asset missing (HTTP ${res.status})`);
  }
  cachedOpml = await res.text();
  return cachedOpml;
}

export function resetWorkerCachesForTest(): void {
  cachedArchive = null;
  cachedOpml = null;
}

function normalizeMcpPath(raw: string | undefined): string {
  const path = (raw || "/mcp").trim();
  if (!path.startsWith("/")) return `/${path}`;
  return path.length > 1 ? path.replace(/\/+$/, "") : path;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const pathname = url.pathname.length > 1 ? url.pathname.replace(/\/+$/, "") : url.pathname;
    const mcpPath = normalizeMcpPath(env.MCP_HTTP_PATH);
    const mcpEnabled = (env.MCP_HTTP_ENABLED ?? "1") !== "0";

    if (pathname === "/api/health" || pathname === "/api/archive/meta") {
      try {
        const archive = await loadArchive(env);
        return jsonResponse({
          status: "ok",
          service: "legal-rsshub-cloudflare-reader",
          title: env.READER_TITLE || "Legal-RSSHUB 法规动态阅读器",
          mcp_enabled: mcpEnabled,
          mcp_path: mcpPath,
          mcp_auth_required: Boolean(env.MCP_AUTH_TOKEN && env.MCP_AUTH_TOKEN.trim()),
          chat_enabled: Boolean(env.GEMINI_API_KEY && env.GEMINI_API_KEY.trim()),
          generated_at: archive.generated_at,
          archive_updated_at: archive.archive_updated_at,
          is_bootstrap_only: archive.is_bootstrap_only,
          feed_count: archive.feeds.length,
          article_count: archive.articles.length,
          digest_count: archive.digests.length,
          latest_digest_date: archive.digests[0]?.digest_date ?? null,
        });
      } catch (err) {
        return jsonResponse(
          { status: "error", message: err instanceof Error ? err.message : String(err) },
          500,
        );
      }
    }

    if (pathname === "/api/chat") {
      const allowedOrigins = parseAllowedOrigins(env.MCP_ALLOWED_ORIGINS);
      const corsHeaders = buildCorsHeaders(request, allowedOrigins);
      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: corsHeaders });
      }
      if (request.method !== "POST") {
        return jsonResponse({ error: "Method Not Allowed", code: "METHOD_NOT_ALLOWED" }, 405, corsHeaders);
      }
      let chatBody: ChatRequestBody;
      try {
        chatBody = (await request.json()) as ChatRequestBody;
      } catch {
        return jsonResponse({ error: "Invalid JSON body", code: "INVALID_JSON" }, 400, corsHeaders);
      }
      try {
        const archive = await loadArchive(env);
        const result = await handleEdgeChat(chatBody, env, archive);
        return jsonResponse(result.payload, result.status, corsHeaders);
      } catch (err) {
        return jsonResponse(
          { error: err instanceof Error ? err.message : String(err), code: "INTERNAL_ERROR" },
          500,
          corsHeaders,
        );
      }
    }

    if (pathname === "/opml") {
      try {
        const xml = await loadOpml(env);
        return new Response(xml, {
          status: 200,
          headers: {
            "Content-Type": "text/x-opml; charset=utf-8",
            "Content-Disposition": 'attachment; filename="legal-rsshub.opml"',
            "Cache-Control": "public, max-age=300",
          },
        });
      } catch (err) {
        return jsonResponse(
          { error: err instanceof Error ? err.message : "Failed to load OPML" },
          500,
        );
      }
    }

    if (pathname === mcpPath) {
      const allowedOrigins = parseAllowedOrigins(env.MCP_ALLOWED_ORIGINS);
      const corsHeaders = buildCorsHeaders(request, allowedOrigins);

      if (!mcpEnabled) {
        return jsonResponse({ error: "MCP endpoint disabled" }, 404, corsHeaders);
      }

      const origin = request.headers.get("Origin");
      if (origin && allowedOrigins && !allowedOrigins.has(origin) && !allowedOrigins.has("*")) {
        return jsonResponse({ error: "Origin not allowed" }, 403, corsHeaders);
      }

      if (request.method === "OPTIONS") {
        return new Response(null, { status: 204, headers: corsHeaders });
      }

      if (request.method !== "POST") {
        corsHeaders.set("Allow", "POST, OPTIONS");
        return jsonResponse(
          {
            jsonrpc: "2.0",
            id: null,
            error: {
              code: -32000,
              message: "Method not allowed. Use HTTP POST for stateless Streamable HTTP MCP.",
            },
          },
          405,
          corsHeaders,
        );
      }

      const configuredToken = (env.MCP_AUTH_TOKEN || "").trim();
      if (configuredToken) {
        const authHeader = request.headers.get("Authorization") || "";
        const match = authHeader.match(/^Bearer\s+(.+)$/i);
        const presented = match?.[1]?.trim() ?? "";
        if (!presented || !constantTimeEquals(presented, configuredToken)) {
          corsHeaders.set("WWW-Authenticate", 'Bearer realm="legal-rsshub-mcp"');
          return jsonResponse(
            {
              jsonrpc: "2.0",
              id: null,
              error: { code: -32001, message: "Unauthorized: invalid or missing Bearer token" },
            },
            401,
            corsHeaders,
          );
        }
      }

      let rawBody: unknown;
      try {
        rawBody = await request.json();
      } catch {
        return jsonResponse(
          {
            jsonrpc: "2.0",
            id: null,
            error: { code: -32700, message: "Parse error: invalid JSON payload" },
          },
          400,
          corsHeaders,
        );
      }

      let archive: LegalArchiveBundle;
      try {
        archive = await loadArchive(env);
      } catch (err) {
        return jsonResponse(
          {
            jsonrpc: "2.0",
            id: null,
            error: {
              code: -32603,
              message: err instanceof Error ? err.message : "Failed to load legal archive",
            },
          },
          500,
          corsHeaders,
        );
      }

      // Support single JSON-RPC message or batch array
      if (Array.isArray(rawBody)) {
        if (rawBody.length === 0) {
          return jsonResponse(
            {
              jsonrpc: "2.0",
              id: null,
              error: { code: -32600, message: "Invalid Request: empty batch" },
            },
            400,
            corsHeaders,
          );
        }
        const responses = [];
        for (const item of rawBody) {
          const outcome = handleMcpJsonRpc((item ?? {}) as JsonRpcRequest, archive);
          if (outcome.body !== null) {
            responses.push(outcome.body);
          }
        }
        if (responses.length === 0) {
          return new Response(null, { status: 202, headers: corsHeaders });
        }
        return jsonResponse(responses, 200, corsHeaders);
      }

      const outcome = handleMcpJsonRpc((rawBody ?? {}) as JsonRpcRequest, archive);
      if (outcome.body === null) {
        return new Response(null, { status: outcome.status, headers: corsHeaders });
      }
      return jsonResponse(outcome.body, outcome.status, corsHeaders);
    }

    // Fallback to static Oksskolten SPA assets
    return env.ASSETS.fetch(request);
  },
} satisfies ExportedHandler<Env>;
