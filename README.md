# Kifu（棋谱）· AI 会话归档与想法回顾

**找回你在 AI 编程助手会话中遗落的想法、未完成事项、关键决策与工作习惯。**

> 🚀 **在线交互 Demo（GitHub Pages）**：[https://gaomenggu.github.io/kifu/](https://gaomenggu.github.io/kifu/)（基于合成数据生成，无需部署即可体验全部看板、时间线、会话与习惯图表）
>
> 本项目基于上游开源项目 **[gweber/kifu](https://github.com/gweber/kifu)** 进行深度中文重构与架构扩展。非常感谢原作者 **Taro ([gweber](https://github.com/gweber))** 提出将围棋「**棋谱（Kifu）**」与「**余味 / 潜力（Aji）**」概念引入 AI 编程会话复盘的绝佳创意与扎实基础。

Kifu 能够汇聚来自 **Claude Code、Codex CLI、Gemini CLI、Antigravity（反重力 CLI / IDE）、DSH、Cline、Hermes Agent、OpenCode** 以及任意自定义 Agent 的历史会话，自动脱敏、向量化并提炼其中尚未完成的想法——那些深夜提出的设计、答应要做却中途切走的事项、只完成了一半的清单——并跨会话、跨工具持续追踪，直到它们交付、放弃或沉寂，同时直观呈现你的工作节奏与使用习惯。

![待继续的想法（Aji）](docs/aji.png)

*「棋谱（Kifu）」是一盘围棋的完整记录；「余味（Aji）」是棋盘上尚未死透、随时可能重新盘活的潜能。Kifu 留存你的开发棋谱，并为每份余味排序。*

---

## 本版本重构亮点

相比上游 `0.4.1`，本仓库（[GaoMengGu/kifu](https://github.com/GaoMengGu/kifu)）重点完成了以下四项架构与体验重构：

1. **向量模型解耦，由用户自行部署**
   - 移除容器内嵌的本地 `ollama` 服务与强依赖，轻量化部署。
   - 支持任意兼容 OpenAI `/v1/embeddings` 的外部向量服务（自建 Ollama、vLLM、OneAPI/网关、SiliconFlow、OpenAI 等），支持环境变量 `KIFU_EMBED_URL` / `KIFU_EMBED_MODEL` / `KIFU_EMBED_API_KEY` 配置，并提供瞬态重试与 `kifu probe-embed` / 网页一键连通性测试。
2. **访问密钥登录门户与令牌鉴权**
   - 彻底告别浏览器原生 HTTP Basic 弹窗，改为美观的**访问密钥登录页**。
   - 登录后签发 HMAC-SHA256 签名 `HttpOnly` 会话 Cookie（支持 30 天记住登录与登录防爆破限流）；API 同时支持 `Authorization: Bearer <key>`、`X-Management-Key`、`X-API-Key` 鉴权。
   - 支持可选的独立推送密钥 `KIFU_INGEST_KEY`（仅授权 `/api/ingest/*`，方便远程 Agent / Skill 安全推送而不暴露管理权限）。
3. **全新美化与模块化的 Web UI**
   - 前端重构拆分为 `kifu/web/`（`index.html`、`styles.css`、`app.js`），同时保持 `kifu report` 静态单文件离线导出完全可用。
   - 「和纸玄石」视觉体系，支持 **浅色 / 深色 / 跟随系统** 一键切换；新增动态任务横幅与可展开实时日志抽屉、多维度排序（潜力分 / 最近活跃 / 沉寂天数 / 投入时长）、模态框重命名与实时搜索合并、Toast 轻提示、会话轮次预览以及**「Agent 接入中心」**弹窗。
4. **多 Agent 原生接入与通用 Skill（不强依赖大模型 API）**
   - 新增完整的 HTTP 接入与自主提炼管线（`/api/ingest/*`）及零依赖通用 Agent Skill 套件 **[skills/kifu-sync/](skills/kifu-sync/)**。
   - 不仅支持服务端大模型 API 分析，更支持 **Gemini CLI、DSH、Claude Code、Codex、Antigravity** 等 Agent **自身作为采集器与提炼引擎**：自动收集本机或当前对话提交向量化、拉取待提炼摘要、由 Agent 亲自提炼想法/未完成项/决策/承诺并回传，免服务端大模型 API 费用即可自动聚类并汇总展示到网页端。
   - 新增 **Antigravity（反重力 CLI / IDE）** 与 `dsh`（JSON/JSONL）、`generic` 原生适配器，增强 Codex `.jsonl.zst` / `.jsonl.zstd` 及新版事件、Gemini CLI 解析，支持 `kifu link --no-llm` 免模型聚类，并完成多设备去重（Claude UUID 对齐、非 UUID 主机防撞、Windows 路径兼容、并发增量 `moves` 更新）。

---

## 核心功能

### Web 控制台（`kifu serve`）
- **待继续的想法（Aji）**：按潜力分、最近活跃、沉寂天数或投入时长排序；展示 AI 判词、未完成清单、你的原始原话、Git 后续提交核实状态、跨工具流转旅程、活跃时长与 Token 消耗；支持标记完成/忽略、重命名、合并、拆分线索（所有人工校正均在重建后保留，且标记数量足够后会自动校准评分权重）。
- **时间线（Timeline）**：按项目泳道直观展示每个想法从提出到最近活跃的生命轨迹。
- **会话记录（Sessions）**：按日归档各工具与各主机上的会话，支持按工具/项目/关键词检索、一键复制续聊命令，并可直接点击**「查看轮次」**浏览完整问答记录。
- **使用习惯（Habits）**：活跃时段热力图、每周提问模式分布、连续专注时长、回复间隔、多会话切换频率、被落下的助手提问、时间投入去向与跨工具流转统计。

| | |
|---|---|
| ![时间线](docs/timeline.png) | ![会话记录](docs/sessions.png) |

![使用习惯](docs/habits.png)

### 深度集成与研发工具
- **Claude Code 原生集成（`kifu install claude`）**：会话启动自动提示当前项目未完成想法、**Déjà vu** 相似旧想法提醒、会话结束自动入队增量分析，以及内置 stdio **MCP Server**（`kifu_ideas`、`kifu_idea`、`kifu_brief`、`kifu_decisions`、`kifu_why`、`kifu_mark`）。
- **意图溯源（`kifu blame file:line`）**：类似 `git blame`，但直接追溯写出这行代码的 AI 会话、你的原始提示词和所属想法。
- **决策与承诺（`kifu decisions` / `kifu promises`）**：提取架构选型背后的原因，以及助手曾说「稍后再做」却遗忘的承诺。
- **规则沉淀与记忆体检（`kifu rules` / `kifu memory-check`）**：将反复纠正助手的偏好归纳为可写入 `CLAUDE.md` 的规则，并检查已失效的路径与孤立记忆文件。
- **Hermes Agent 插件**：详见 [hermes-plugin/](hermes-plugin/)。

---

## 快速开始

### 方式一：Docker Compose 部署（推荐）

1. 克隆仓库并准备配置文件：

```bash
git clone https://github.com/GaoMengGu/kifu.git
cd kifu
cp .env.example .env
cp deploy/config.example.toml deploy/config.toml
```

2. 编辑 `.env`，填写访问密钥与**自行部署的外部向量化服务**信息（服务端大模型分析 API 为可选项）：

```dotenv
# 网页与 API 访问密钥（门户登录与 Bearer 鉴权）
KIFU_AUTH_KEY=请替换为强随机密钥
# 可选：为外部 Agent Skill 分配独立推送密钥
# KIFU_INGEST_KEY=

# 外部向量化服务（兼容任意 OpenAI /v1/embeddings 接口）
KIFU_EMBED_URL=http://your-embedding-host:11434/v1/embeddings
KIFU_EMBED_MODEL=bge-m3
KIFU_EMBED_API_KEY=

# 可选：服务端大模型分析 API（如完全采用 Agent Skill 自主提炼，可留空）
KIFU_LLM_URL=https://api.openai.com/v1/chat/completions
KIFU_LLM_MODEL=
KIFU_OPENAI_API_KEY=
```

3. 如需挂载本机 Agent 日志目录或额外监听局域网/Tailscale 端口，可创建 `compose.override.yml`（已被 `.gitignore` 忽略），并在 `deploy/config.toml` 的 `allowed_hosts` 中添加对应 IP 或域名。

4. 拉取 GitHub 自动构建的多架构镜像（支持 `linux/amd64` 与 `linux/arm64`）并启动服务：

```bash
docker compose pull
docker compose up -d
# 如需改为本地源码构建，可执行：docker compose build app && docker compose up -d
# 验证外部向量服务连通性
docker compose exec -T app kifu probe-embed
```

> 本仓库已配置 GitHub Actions 自动化工作流：
> - **镜像构建（[.github/workflows/docker.yml](.github/workflows/docker.yml)）**：仅在 `main` 分支更新、推送 `v*` 标签或发布 Release 时（且通过测试门禁后）才构建并推送多架构镜像 `ghcr.io/gaomenggu/kifu`（支持 `linux/amd64` 与 `linux/arm64`）；功能分支与 PR 推送不会触发镜像构建。
> - **版本发布（[.github/workflows/release.yml](.github/workflows/release.yml)）**：在 GitHub Actions 手动触发 `release` 工作流，即可从 `0.0.1` 起自动打 `vX.Y.Z` 版本 Tag、生成 GitHub Release 并同步构建对应版本镜像。
> - **静态 Demo（[.github/workflows/pages.yml](.github/workflows/pages.yml)）**：合并至 `main` 时自动生成单文件离线 Demo 并部署到 GitHub Pages（[https://gaomenggu.github.io/kifu/](https://gaomenggu.github.io/kifu/)）。

访问 `http://127.0.0.1:18765`，在登录页输入 `KIFU_AUTH_KEY` 即可进入控制台。

### 方式二：零模型 Demo 本地体验

无需配置任何模型或真实会话，即可用内置合成数据体验全部功能：

```bash
pip install -e ".[web]"
kifu demo /tmp/kifu-demo
KIFU_CONFIG=/tmp/kifu-demo/config.toml kifu serve
```

---

## Agent Skill 接入与自主提炼（Gemini / DSH / Claude Code / Codex）

Kifu 提供标准化、零第三方依赖的通用 Skill 套件 **[skills/kifu-sync/](skills/kifu-sync/)**（仅需 Python 3.11+ 标准库），可直接安装到 **Gemini CLI、DSH、Claude Code、Codex、Antigravity** 等任意支持 Skill 或命令行调用的 Agent 中：

```bash
# 推荐：一次持久化配置（Windows / macOS / Linux 及 IDE 内 Agent 均立即可用，Windows 请用 python 或 py -3）
python3 skills/kifu-sync/scripts/kifu_push.py config --set-url "http://127.0.0.1:18765" --set-key "你的 KIFU_AUTH_KEY 或 KIFU_INGEST_KEY"
# （也可改用环境变量：Linux/macOS 用 export KIFU_URL=...；Windows PowerShell 用 $env:KIFU_URL="..."）

# 1. 检查连通性与待提炼数量
python3 skills/kifu-sync/scripts/kifu_push.py status

# 2. 增量采集本机全部 8 款 Agent 会话（claude / codex / gemini / antigravity / dsh / cline / hermes / opencode）并提交向量化
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool all
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool antigravity
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool gemini
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool dsh --path ~/.dsh/sessions

# 3. 拉取待提炼的会话摘要，由当前 Agent 亲自提炼想法/决策/承诺（零大模型 API 费用）
python3 skills/kifu-sync/scripts/kifu_push.py pull-pending --limit 5

# 4. 提交 Agent 提炼结果（服务端自动线程向量化并聚类更新网页端）
python3 skills/kifu-sync/scripts/kifu_push.py push-analysis result.json --analyzer agent:gemini

# 5. （可选）拉取跨会话候选聚类簇，由 Agent 归纳后回传
python3 skills/kifu-sync/scripts/kifu_push.py pull-links --limit 10
python3 skills/kifu-sync/scripts/kifu_push.py push-links consolidated.json

# 6. 或直接一站式提交当前对话 + 提炼结果
python3 skills/kifu-sync/scripts/kifu_push.py push-bundle bundle.json
```

### 开放的 Agent 接入 HTTP API

所有 `/api/ingest/*` 接口均支持 `Authorization: Bearer <KEY>` 或 `X-Management-Key: <KEY>` 鉴权：

| 接口 | 说明 |
| --- | --- |
| `GET /api/ingest/status` | 查询各 Agent 工具接入统计、待提炼会话数与向量配置状态 |
| `POST /api/ingest/sessions` | 推送标准化会话（自动密钥脱敏、构建 moves 并调用外部向量服务） |
| `GET /api/ingest/pending` | 拉取待 Agent 自主提炼的会话摘要与目标 Schema |
| `POST /api/ingest/analysis` | 提交 Agent 提炼的 `threads` / `decisions` / `promises` 并自动聚类发布 |
| `GET /api/ingest/pending-links` | 拉取待合并的跨会话候选聚类簇 |
| `POST /api/ingest/links` | 提交 Agent 归纳的跨会话合并结果并重建想法看板 |
| `POST /api/ingest/bundle` | 一站式提交会话与提炼结果，一次完成入库、向量化与上墙 |

详细字段规范与示例请参阅 [skills/kifu-sync/SKILL.md](skills/kifu-sync/SKILL.md) 和 [skills/kifu-sync/references/schema.md](skills/kifu-sync/references/schema.md)。

---

## 隐私与安全

- **入库前自动脱敏（[kifu/redact.py](kifu/redact.py)）**：所有会话文本在写入 SQLite、向量化或发送分析前，都会自动识别并替换常见 API Key（OpenAI、Anthropic、GitHub、AWS、Google、JWT、私钥、URL 凭证及敏感键值对）为 `[redacted:<kind>]`。
- **主机与跨站防护**：强制校验 `Host`（防御 DNS Rebinding）和写请求的 `Origin`（防御 CSRF）；登录接口内置单 IP 失败限流。
- **公网发布建议**：当前内置服务为 HTTP，建议仅在可信本机、局域网或 Tailscale 内网使用；如需公网访问，请置于 HTTPS 反向代理之后，详见 [SECURITY.md](SECURITY.md)。

---

## 开发与测试

```bash
pip install -e ".[dev]"
pytest -q tests/
ruff check kifu tests hermes-plugin skills/kifu-sync/scripts/kifu_push.py
```

测试完全基于合成 Demo 数据集运行，不依赖外网和真实大模型 API。

---

## 致谢

衷心感谢原项目 **[gweber/kifu](https://github.com/gweber/kifu)** 及其作者 **Taro** 的开源贡献。原项目用围棋「棋谱」与「余味（Aji）」来重新审视人类与 AI 编程助手协作过程的设计哲学令人深受启发，本项目的所有重构与中文扩展均建立在原仓库的优雅架构之上。

## License

MIT — 详见 [LICENSE](LICENSE)。
