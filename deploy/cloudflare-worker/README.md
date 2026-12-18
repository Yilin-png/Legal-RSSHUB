# ☁️ Cloudflare Workers 免费全自动部署指南（GitHub 联动）

本目录实现了 **$0/月 Cloudflare Workers 免费版** 的全自动「法规动态阅读器（Oksskolten UI）+ 边缘远程 HTTP MCP（`POST /mcp`）」部署方案，与 GitHub 仓库原生联动，**无需任何 VPS 或付费容器套餐**。

---

## 架构与自动更新闭环

```mermaid
flowchart LR
    GHA["GitHub Actions (每日 08:30 CST)<br/>RSSHub + AMAC PDF + 红圈律所 + Gemini"] -->|git push main| Repo["GitHub: Yilin-png/Legal-RSSHUB<br/>data/reader_archive.json + digests/*.md"]
    Repo -->|GitHub App 自动触发| CFBuild["Cloudflare Workers Builds<br/>npm run build -> Oksskolten SPA + 边缘数据"]
    CFBuild -->|npx wrangler deploy| Edge["Cloudflare Workers ($0/月 免费版)"]
    Edge -->|静态资源 无限流量| UI["Oksskolten 网页阅读器<br/>37个源 · 7大板块 · AI摘要直显 · 全文检索"]
    Edge -->|POST /mcp| MCP["远程 MCP 客户端<br/>Claude Code / Cursor / Codex / Claude Desktop"]
    Edge -->|GET /opml & /api/health| Tools["OPML 订阅导出 / 健康状态"]
```

---

## 第一步：在 Cloudflare 控制台绑定 GitHub 仓库（约 2 分钟）

1. 登录 [Cloudflare Dashboard](https://dash.cloudflare.com/)；
2. 左侧菜单进入 **Compute (Workers) → Workers & Pages**，点击 **Create application**；
3. 选择 **Import a repository** → 点击 **GitHub**（首次会跳转授权 `Cloudflare Workers & Pages` GitHub App）；
4. 选择仓库 **`Yilin-png/Legal-RSSHUB`**；
5. 核对构建配置（根目录已有 `wrangler.jsonc`、`package.json` 与 `.nvmrc`，保持默认即可）：
   - **Project / Worker name**：`legal-rsshub-reader`（需与根目录 `wrangler.jsonc` 中的 `name` 一致；若修改，Cloudflare 也会自动发 PR 同步）
   - **Production branch**：`main`
   - **Root directory**：`/`（保持默认）
   - **Build command**：`npm run build`（留空也可，因为 `wrangler.jsonc` 内置了幂等 `build.command`，两者不会重复构建）
   - **Deploy command**：`npx wrangler deploy`（保持默认）
6. 点击 **Save and Deploy**，等待约 1–2 分钟首次构建完成，即可获得公网 HTTPS 地址（形如 `https://legal-rsshub-reader.<your-subdomain>.workers.dev`）。

> 💡 **免费额度说明**：Oksskolten 前端页面与字体/JS 全部走 **Workers Static Assets**（免费版**不限静态请求与流量**），仅 `/mcp`、`/api/health`、`/opml` 消耗 Worker 调用（免费版每日 **100,000 次**请求，个人与团队法务日常检索完全充裕）。

---

## 第二步：配置 GitHub Actions 实现每日真数据更新

1. 打开 GitHub 仓库 **Settings → Secrets and variables → Actions**；
2. 至少添加 `GEMINI_API_KEY`（以及可选的飞书/钉钉/企业微信 Webhook Secrets）；
3. 进入仓库 **Actions → Daily Legal Digest → Run workflow**，保持 `dry_run = false` 手动跑一次（后续每天北京时间 08:30 自动定时执行）；
4. 流水线推送最新的 `data/reader_archive.json` 与 `digests/YYYY-MM-DD.md` 到 `main` 分支后，**Cloudflare Workers Builds 会自动触发重建并上线当日最新内容**，初始化引导条目也将自动被真实法规与中基协/律所数据替换。

---

## 第三步：在 Cloudflare 开启网页内置 Gemini 对话（及可选 `/mcp` 鉴权）

### 开启网页内置 AI 对话（推荐）

网页阅读器右上角/侧边栏的 **Chat（对话）** 功能直接调用边缘接口 `POST /api/chat`，基于全量归档法规、中基协 OCR 决定书与红圈律所文章做 RAG 问答，**全程运行在云端，无需本地电脑开机**。只需在 Cloudflare 配置一次 Secret：

1. 在 Cloudflare Dashboard 打开 `legal-rsshub-reader`；
2. 进入 **Settings → Variables and Secrets**；
3. 点击 **Add**，添加类型为 **Secret** 的变量：
   - **Variable name**：`GEMINI_API_KEY`
   - **Value**：填入你的 Google AI Studio API Key
   - （可选）可添加 Plaintext 变量 `GEMINI_MODEL`（默认 `gemini-3.8-flash`，自动故障切换至 `gemini-3.6-flash` / `gemini-3.5-flash-lite` / `gemini-4-hydrogen`）
4. 点击 **Save and Deploy**，刷新网页即可直接在网站内与 Gemini 对话。

### （可选）为远程 `/mcp` 启用 Bearer 鉴权

默认情况下，公开的法规归档接口允许只读访问 `/mcp`。如果你希望限制只有你自己的 AI 客户端能调用 `/mcp`：

1. 在同一页面 **Settings → Variables and Secrets** 点击 **Add**，添加类型为 **Secret** 的变量：
   - **Variable name**：`MCP_AUTH_TOKEN`
   - **Value**：填入随机强密钥（例如本地执行 `openssl rand -hex 32` 生成）
2. 保存并部署生效。

### 绑定自定义域名

在 Worker 页面进入 **Settings → Domains & Routes → Add → Custom domain**，填入托管在 Cloudflare DNS 下的域名（如 `legal.yourdomain.com`），Cloudflare 自动签发 HTTPS 证书。

---

## 第四步：接入远程 HTTP MCP 客户端

### 1. 快速连通性验证

```bash
# 检查服务状态与归档统计
curl -fsS https://legal-rsshub-reader.<your-subdomain>.workers.dev/api/health

# 测试 MCP initialize（若已设置 MCP_AUTH_TOKEN，请加上 Authorization 请求头）
curl -fsS -X POST https://legal-rsshub-reader.<your-subdomain>.workers.dev/mcp \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer ${MCP_AUTH_TOKEN}" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl-check","version":"1.0.0"}}}'
```

### 2. Claude Code 一行接入

```bash
# 未设置 MCP_AUTH_TOKEN 时：
claude mcp add --transport http legal-rsshub https://legal-rsshub-reader.<your-subdomain>.workers.dev/mcp

# 已设置 MCP_AUTH_TOKEN 时：
claude mcp add --transport http legal-rsshub https://legal-rsshub-reader.<your-subdomain>.workers.dev/mcp \
  --header "Authorization: Bearer $OKSSKOLTEN_MCP_TOKEN"
```

### 3. Cursor / Codex / Claude Desktop

直接复用 [`deploy/reader-stack/mcp/`](../reader-stack/mcp/) 中的客户端配置模板，将其中的 URL 替换为 `https://legal-rsshub-reader.<your-subdomain>.workers.dev/mcp` 即可。

### 内置 6 个边缘 MCP 只读工具

| 工具名 | 说明 |
| --- | --- |
| `search_articles` | 按关键词、监管板块、机构/律所、重要性检索全部归档法规、中基协 PDF 决定书与红圈律所文章 |
| `list_articles` | 按时间倒序分页浏览归档文章（可按 `category` / `feed_id` / `importance` 筛选） |
| `get_article` | 按 `id` 或 `url` 读取完整 Markdown 正文、中基协 PDF 抽取文本与 Gemini 合规摘要 |
| `get_feeds` | 列出当前监控的全部 37 个法规/律所源及文章计数 |
| `list_digests` | 列出历日《中国金融与市场监管法规日报》概览与看点 |
| `get_digest` | 获取指定日期（或最新一期）的完整 Markdown 日报 |
