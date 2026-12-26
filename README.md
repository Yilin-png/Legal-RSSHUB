# ⚖️ Legal-RSSHUB — 金融监管、中基协与红圈律所法规动态每日摘要

一套基于 **RSSHub（GitHub Actions 临时容器）+ Google Gemini API + GitHub Actions + 多端 Webhook 机器人** 搭建的**零服务器成本**法规动态自动化采集与每日合规摘要系统。

## 核心特性

- **权威金融与市场监管全覆盖**：内置经 `DIYgod/RSSHub` 主干源码核验的中国证监会（CSRC）、国家金融监督管理总局（NFRA）、中国人民银行（PBOC）、国家市场监督管理总局（SAMR）、国务院政策文件库及北交所（BSE）等核心路由。
- **中基协（AMAC）法规与纪律处分专项支持**：内置原生 `html_list` 网页适配器与 **PDF 决定书正文自动抽取**（`pypdf`），直接追踪中基协受处分机构/人员纪律处分决定书与私募/公募/资管自律规则。
- **中国红圈律所公众号与官网专栏双轨采集**：覆盖金杜、君合、中伦、方达、海问、环球、竞天公诚、通商及汉坤，同时支持 RSSHub 微信路由、律所官网同步研究专栏以及无缝接入 WeWe-RSS / Wechat2RSS。
- **Google Gemini 结构化合规研判**：基于官方 `google-genai` SDK 与 Pydantic Structured Outputs，自动剔除招聘/采购/律所纯业绩喜报等噪音，生成监管风向综述、重点关注、逐条合规影响分析与标签，并严格绑定原始 URL 防幻觉。
- **双通道交付**：自动归档 `digests/YYYY-MM-DD.md`、幂等更新下方最新日报索引，并向已配置的**飞书 / 钉钉 / 企业微信**群机器人推送精简摘要卡片（在 Git push 完成后触发，确保直链立即可访问）。

---

## 📅 最新法规与合规日报

<!-- DIGEST_INDEX_START -->
| 日期 | 动态统计 | 今日监管风向速览 |
| --- | :---: | --- |
| [2026-12-26](digests/2026-12-26.md) | 15 条（重点 6） | 今日监管与实务动态聚焦货币政策定调、预付卡与行政复议制度完善及私募基金从严清出。中国人民银行召开2026年第四季度例会定调适度宽松，并印发公告〔2026〕第34号规范多用途预付卡… |
| [2026-12-25](digests/2026-12-25.md) | 13 条（重点 3） | 今日监管风向呈现资本市场稳市深化、民营经济法治保障提速及境外投资穿透监管趋严三大特点。央行与证监会高层会谈拟进一步优化中央汇金类“平准基金”功能，并推动结构性货币政策工具落地保障… |
| [2026-12-24](digests/2026-12-24.md) | 8 条（重点 3） | 今日法规与实务动态聚焦于涉外司法适用、进出口管制与跨境算力风控、直播电商监管以及境内程序法与反不正当竞争合规。最高法正式发布《涉外民事关系法律适用法解释（三）》，针对跨境并购、十… |
| [2026-12-23](digests/2026-12-23.md) | 9 条（重点 0） | 今日（2026年12月23日）采集动态以红圈律所深度实务解读及宏观部门通知为主，无新增重磅金融立法或中基协纪律处分案例。政策层面，国家发改委等部门印发完善民营企业参与国家重大项目… |
| [2026-12-22](digests/2026-12-22.md) | 8 条（重点 0） | 今日动态以多家领先律所对近期重点新规与跨境前沿监管趋势的深度实务解读为主，同时涵盖金融监管总局与央行联合推进的普惠金融工作部署。在证券合规与司法执行领域，证监会《违规转让证券案件… |
| [2026-12-21](digests/2026-12-21.md) | 9 条（重点 2） | 今日实务动态聚焦于金融机构破产撤销风险防控、上市公司规范类退市治理及新修订《商标法》合规应对。在金融审判实务中，司法裁判明确破产临界期内新债与新保同步设立的“同时担保”原则上不可… |
| [2026-12-20](digests/2026-12-20.md) | 2 条（重点 0） | 今日监管动态聚焦跨境人民币清算体系建设与防范非法金融活动监管导向。中国人民银行正式指定中国银行澳门分行担任葡语国家人民币清算行，强化澳门中葡金融服务平台功能，推动跨境人民币清算便… |
| [2026-12-19](digests/2026-12-19.md) | 19 条（重点 4） | 今日金融与市场监管动态呈现“平台反垄断常态化、消保新规全面升级、私募自律穿透严管”三大特征。市场监管总局依法对未达申报标准但具排他效应的美团收购案实施附加限制性条件批准，强化平台… |
| [2026-12-18](digests/2026-12-18.md) | 2 条（重点 0） | 今日合规动态聚焦标准必要专利治理与跨境投资安全审查两大实务前沿。国内方面，国家知识产权局等三部门于2026年12月15日联合印发《标准必要专利许可指南》，与此前公开征求意见的行政… |
| [2026-12-17](digests/2026-12-17.md) | 2 条（重点 0） | 今日监管机构渠道暂无新增重磅法规，实务动态主要来自红圈律所涉外与知识产权合规前沿解读。中伦律师事务所同日发布两篇深度文章，分别评析《标准必要专利许可指南》软法规则对SEP许可谈判… |
| [2026-12-16](digests/2026-12-16.md) | 1 条（重点 0） | 今日监管动态以国务院部门行业规划政策为主，国家层面印发基层卫生健康发展“十五五”规划文件（国卫基层发〔2026〕30号）。整体来看，本日未涉及重磅金融证券监管新规、行政处罚或中基… |
| [2026-12-15](digests/2026-12-15.md) | 10 条（重点 2） | 今日重磅政策与涉外合规实务密集落地。国务院公布第853号令《生产安全事故隐患排查治理条例》（2027年1月1日起施行），外汇局印发汇发〔2026〕53号文进一步优化跨境投融资便利… |
| [2026-12-14](digests/2026-12-14.md) | 10 条（重点 1） | 今日监管动态聚焦宏观财税与金融监管年度部署。财政部、海关总署与税务总局联合发布2026年第31号公告调整部分消费税征收环节与税率，七部门同步发文强化职业技能评价协同监管；金融监管… |
| [2026-12-13](digests/2026-12-13.md) | 2 条（重点 0） | 今日合规动态聚焦内地与香港两项重要税务立法的律所实务解读。内地方面，围绕已公开征求意见的《税收征管法（修订草案）》，互联网平台涉税信息报送责任、跨部门信息共享以及穿透至实际控制人… |
| [2026-12-12](digests/2026-12-12.md) | 42 条（重点 12） | 今日宏观与涉外监管进一步织密安全防线，国务院公布《出境入境管理的规定》与《产业链供应链安全的规定》，将出口管制违法、反制清单及外方歧视性断供应对纳入刚性制度约束。市场监管领域迎来… |
<!-- DIGEST_INDEX_END -->

> 历史完整归档目录见 [`digests/`](digests/)。

---

## 🚀 快速部署指南（约 5 分钟）

### 1. 配置 GitHub Actions Secrets 与 Variables

打开仓库 **Settings → Secrets and variables → Actions**，按需添加：

#### Secrets（敏感密钥）

| 名称 | 必需 | 说明 |
| --- | :---: | --- |
| `GEMINI_API_KEY` | ✅ | Google AI Studio API Key（在 [Google AI Studio](https://aistudio.google.com/apikey) 免费申请） |
| `FEISHU_WEBHOOK_URL` | 可选 | 飞书群自定义机器人 Webhook 地址（配置即自动启用飞书卡片推送） |
| `FEISHU_WEBHOOK_SECRET` | 可选 | 飞书机器人「签名校验」密钥（开启加签时填写） |
| `DINGTALK_WEBHOOK_URL` | 可选 | 钉钉群自定义机器人 Webhook 地址（配置即自动启用钉钉推送） |
| `DINGTALK_WEBHOOK_SECRET` | 可选 | 钉钉机器人「加签」密钥（`SEC...`，开启加签时填写） |
| `WECOM_WEBHOOK_URL` | 可选 | 企业微信群机器人 Webhook 地址（自动执行 4096 字节安全截断） |
| `RSSHUB_PROXY_URI` | 可选 | 注入 RSSHub 容器的出站代理（若个别 `.gov.cn` 站点偶发海外超时可配置） |
| `LEGAL_DIGEST_PROXY` | 可选 | Python 原生抓取器（如中基协/律所官网）的出站 HTTP/HTTPS 代理 |

#### Variables（可选运行参数）

| 名称 | 默认值 | 说明 |
| --- | --- | --- |
| `GEMINI_MODEL` | `gemini-4-hydrogen` | 可按需切换为 `gemini-3.5-flash-lite`（最低成本/最快）等 Gemini 模型 |
| `RSSHUB_IMAGE` | `ghcr.io/diygod/rsshub:latest` | 若后续添加依赖 Puppeteer 的路由，可改为 `ghcr.io/diygod/rsshub:chromium-bundled` |

### 2. 手动试运行与验收

1. 进入仓库 **Actions → Daily Legal Digest → Run workflow**；
2. 建议首次勾选 **`fetch_only = true`**（验证各信息源网络连通性）或 **`dry_run = true`**（完整跑通 Gemini 摘要但暂不提交仓库与推送群聊），在运行页的 **Summary** 中预览效果；
3. 确认无误后直接运行（`dry_run = false`），系统将自动归档日报、更新本 README 索引并推送至已配置的群机器人；
4. 之后每天 **北京时间 08:30**（`cron: "30 0 * * *"`）自动执行。

---

## ⚙️ 自定义订阅源与微信公众号增强

所有信息源均在 [`config/feeds.yaml`](config/feeds.yaml) 中声明，支持三种 `source_type`：

1. **`rsshub`**：填写相对路由 `rsshub_route`（例如 `/gov/csrc/zfxxgk_zdgk/c101953`）。
2. **`rss`**：填写任意标准 RSS / Atom 链接 `url`。
3. **`html_list`**：声明网页列表 CSS 选择器与链接过滤正则，可选开启 `fetch_detail: true` 与 `fetch_pdf_text: true` 自动抓取正文及 PDF 决定书内容。

### 关于红圈律所微信公众号的稳定采集建议

默认配置中已同时预置了红圈律所的 **RSSHub `/wechat/sogou/<微信号>` 路由** 与 **律所官网专业文章同步专栏（`html_list`）**。由于微信搜狗在海外 IP 环境下偶发限流，若您希望获得 100% 稳定、全量覆盖的微信公众号推文，推荐部署开源的 [WeWe-RSS](https://github.com/cooderl/wewe-rss) 或使用 Wechat2RSS，并在 `config/feeds.yaml` 中将对应律所条目改为：

```yaml
- id: wechat_kwm
  name: 金杜研究院（微信公众号）
  agency: 金杜律师事务所
  category: 律所实务解读
  source_type: rss
  url: https://your-wewe-rss.example.com/feeds/MP_WXS_xxxxxx.atom
  priority: medium
  enabled: true
```

---

## 🛠️ 本地开发与测试

```bash
# 安装依赖（含开发测试工具）
pip install -e ".[dev]"

# 复制环境变量模板并填入 GEMINI_API_KEY
cp .env.example .env

# 校验订阅源配置
python -m legal_digest validate-config

# 运行代码检查与单元测试
ruff check src tests
pytest -v

# 本地拉起临时 RSSHub 容器并执行 dry-run
docker run -d --name rsshub -p 127.0.0.1:1200:1200 -e CACHE_TYPE=memory ghcr.io/diygod/rsshub:latest
python -m legal_digest run --dry-run --lookback-hours 72
docker rm -f rsshub
```

---

## ☁️ Cloudflare Workers 免费全自动部署（GitHub 联动，$0/月）

无需 VPS 或付费容器，可在 [Cloudflare Dashboard](https://dash.cloudflare.com/) 的 **Workers & Pages → Import a repository** 中直接绑定本 GitHub 仓库（Workers Builds）：

- **零配置自动发布**：根目录已预置 [`wrangler.jsonc`](wrangler.jsonc)、[`package.json`](package.json) 与 [`.nvmrc`](.nvmrc)；每次每日 `Daily Legal Digest` 推送 `data/reader_archive.json` 到 `main` 后，Cloudflare 自动构建并发布最新版 **Oksskolten 网页阅读器**（静态资源不限流量）；
- **内置边缘远程 HTTP MCP（`POST /mcp`）**：提供 `search_articles`、`list_articles`、`get_article`、`get_feeds`、`list_digests`、`get_digest` 六个检索工具，可直接接入 Claude Code / Cursor / Codex；
- **标准导出与健康检查**：内置 `GET /opml` 与 `GET /api/health`。详见 [`deploy/cloudflare-worker/README.md`](deploy/cloudflare-worker/README.md)。

---

## 🏔️ 自托管 AI 阅读器与远程 HTTP MCP（Oksskolten Stack）

除 GitHub Actions 每日定时摘要与 Cloudflare 免费版外，本项目还在 [`deploy/reader-stack/`](deploy/reader-stack/README.md) 提供了完整的自托管实时阅读与检索栈：

- **Oksskolten（三项定制补丁）**：内网 SSRF 白名单（放行 `rsshub`/`legal-bridge`）、中文正文与 PDF/RSS 内联全文优化、以及远程无状态 Streamable HTTP MCP 端点（`POST /mcp`）；
- **`legal-bridge`**：将 `config/feeds.yaml` 中的中基协官网/PDF 纪律处分决定书与红圈律所官网专栏实时桥接为标准 RSS 2.0；
- **OPML 幂等同步脚本**：一键同步全部监管与律所订阅源到 Oksskolten，并附带 Claude Code / Cursor / Codex / Claude Desktop 远程 HTTP MCP 客户端配置模板。


