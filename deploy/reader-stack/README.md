# 🏔️ Legal-RSSHUB Reader Stack（Oksskolten + legal-bridge + 远程 HTTP MCP）

本目录提供一套可自托管的**法规动态阅读与 AI 检索全栈方案**，将 [`config/feeds.yaml`](../../config/feeds.yaml) 中的全部金融监管、中基协（含 PDF 纪律处分决定书）与红圈律所信息源统一接入 AI 原生 RSS 阅读器 [Oksskolten](https://github.com/babarot/oksskolten)，并通过 **远程 Streamable HTTP MCP（`POST /mcp`）** 暴露给 Claude Code、Cursor、Codex 或 Claude Desktop 直接检索与问答。

---

## 系统拓扑

```mermaid
flowchart LR
    Config["config/feeds.yaml"] -->|OPML 同步| Sync["scripts/sync_opml.py"]
    Config -->|只读挂载| Bridge["legal-bridge (:8000)<br/>AMAC PDF + 律所官网 -> RSS 2.0"]
    RSSHub["RSSHub (:1200)<br/>证监会 / 金融监管总局 / 央行 / 市监 / 北交所 / 微信"] --> Ok["Oksskolten (:3000)<br/>已应用 3 项补丁 + SQLite"]
    Bridge --> Ok
    Sync -->|POST /api/opml| Ok
    Ok <--> Meili["Meilisearch (:7700)<br/>全文容错检索"]
    Ok -->|POST /mcp (Bearer Auth)| Clients["远程 MCP 客户端<br/>Claude Code / Cursor / Codex / Claude Desktop"]
    Tunnel["Cloudflared (可选 tunnel profile)"] --> Ok
```

---

## Oksskolten 三项补丁说明（`oksskolten/patches/`）

所有补丁均基于上游固定提交 `3d1504b7ad7b80bf411a9a0a048d5d07409d0ad6` 生成并在 Docker 构建阶段自动 `git apply`：

1. **[`0001-ssrf-allowlist-internal-hosts.patch`](oksskolten/patches/0001-ssrf-allowlist-internal-hosts.patch)** — **内网服务 SSRF 白名单放行**
   - 修改 `server/fetcher/ssrf.ts`，支持环境变量 `SSRF_ALLOWLIST_HOSTS`（逗号分隔主机名或 `host:port`，默认放行 `rsshub,legal-bridge,rsshub:1200,legal-bridge:8000`）。
   - 解决上游 `assertSafeUrl()` 默认拦截 Docker 内网 IP 导致无法订阅内部 `rsshub` 与 `legal-bridge` 的问题，同时保留对外部 URL 的完整 SSRF 防护。
2. **[`0002-cjk-pdf-and-rss-fulltext.patch`](oksskolten/patches/0002-cjk-pdf-and-rss-fulltext.patch)** — **中文正文误判修复 + PDF/内联全文直通**
   - 修复 `server/fetcher/content.ts` 中 `isGarbageExtraction()` 按空格分词（`split(/\s+/).length >= 3`）导致中文法规正文被误判为垃圾文本的问题（识别 `>= 10` 个 CJK 字符的句子为有效正文）。
   - 拦截 `.pdf` 链接与 `application/pdf` 响应进入 JSDOM/Readability，避免二进制乱码与内存飙升。
   - 在 `server/fetcher.ts` 中增加 `PREFER_RSS_CONTENT_HOSTS` 支持：对于 `.pdf` 附件（如中基协《纪律处分决定书》）及已由 `legal-bridge` / `rsshub` 提供完整 `<content:encoded>` 的站点（如 `amac.org.cn`、`mp.weixin.qq.com`、`csrc.gov.cn` 等），直接使用 RSS 内联全文，避免重复抓取触发反爬。
3. **[`0003-remote-streamable-http-mcp.patch`](oksskolten/patches/0003-remote-streamable-http-mcp.patch)** — **远程无状态 Streamable HTTP MCP 服务端点**
   - 新增 `server/chat/mcp-http.ts` 并在 `server/index.ts` 挂载 `POST /mcp`（可通过 `MCP_HTTP_PATH` 自定义，`MCP_HTTP_ENABLED=0` 可关闭），复用上游 `@modelcontextprotocol/sdk` 的 `StreamableHTTPServerTransport`（无状态模式）与全部 15 个阅读器工具（`search_articles`、`get_article`、`get_feeds`、`summarize_article` 等）。
   - 支持双模式鉴权：独立静态密钥 `Authorization: Bearer <MCP_AUTH_TOKEN>`（常量时间比对）或 Oksskolten 原生 API Key（`Authorization: Bearer ok_...`，自动遵循 `read`/`write` 权限范围）。

---

## 一键部署步骤

### 1. 准备环境变量并启动全栈

```bash
cd deploy/reader-stack
cp .env.example .env
# 编辑 .env，至少替换 MEILI_MASTER_KEY 与 MCP_AUTH_TOKEN
docker compose up -d --build
```

> 如需通过 Cloudflare Tunnel 零端口暴露公网 HTTPS（同时提供 Web UI 与 `https://<domain>/mcp`），在 `.env` 填入 `TUNNEL_TOKEN` 并执行：
> ```bash
> docker compose --profile tunnel up -d --build
> ```

### 2. 初始化管理员并创建 API Key

1. 访问 `http://127.0.0.1:3000` 完成首次密码/Passkey 初始化；
2. 进入 **Settings → API Keys** 创建一个带 `write` 权限的 API Key（形如 `ok_...`），用于 OPML 自动同步（也可同时用于 MCP 鉴权）。

### 3. 同步 `config/feeds.yaml` 全部订阅源（OPML 幂等同步）

```bash
# 先预览将导入的新增源数量
python deploy/reader-stack/scripts/sync_opml.py \
  --oksskolten-url http://127.0.0.1:3000 \
  --api-key "ok_your_key_here" \
  --preview

# 执行幂等同步（自动按监管/律所板块建分类，已存在源自动跳过）
python deploy/reader-stack/scripts/sync_opml.py \
  --oksskolten-url http://127.0.0.1:3000 \
  --api-key "ok_your_key_here"
```

也可以仅导出本地 OPML 文件手动在 Web 端导入：

```bash
python deploy/reader-stack/scripts/sync_opml.py --output /tmp/legal-rsshub.opml
```

或直接从运行中的 `legal-bridge` 拉取实时 OPML：`http://legal-bridge:8000/opml`。

---

## 远程 HTTP MCP 客户端接入

配置模板均位于 [`mcp/`](mcp/) 目录，将其中的 `https://reader.example.com/mcp` 替换为你的实际域名（本地测试可用 `http://127.0.0.1:3000/mcp`）：

- **Claude Code**：参考 [`mcp/.mcp.json.example`](mcp/.mcp.json.example)（或直接执行 `claude mcp add --transport http legal-rsshub https://reader.example.com/mcp --header "Authorization: Bearer $OKSSKOLTEN_MCP_TOKEN"`）
- **Cursor**：参考 [`mcp/cursor-mcp.example.json`](mcp/cursor-mcp.example.json)
- **Codex CLI**：参考 [`mcp/codex-config.example.toml`](mcp/codex-config.example.toml)
- **Claude Desktop**：参考 [`mcp/claude-desktop-config.example.json`](mcp/claude-desktop-config.example.json)（通过 `mcp-remote` 桥接远程 HTTP）

### 快速连通性自测

```bash
curl -fsS -X POST http://127.0.0.1:3000/mcp \
  -H "Authorization: Bearer ${MCP_AUTH_TOKEN}" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl-check","version":"1.0.0"}}}'
```

---

## 补丁维护与回归校验

上游更新时，可先修改 `OKSSKOLTEN_REF` 并运行补丁校验脚本确认三项补丁是否干净应用：

```bash
bash deploy/reader-stack/scripts/apply_patches_check.sh
```
