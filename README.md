# Kifu（棋谱）· AI 会话归档与想法回顾

**找回你在 AI 编程助手会话中遗落的想法、未完成事项、关键决策与工作习惯。**

> 🚀 **在线交互 Demo（GitHub Pages）**：[https://gaomenggu.github.io/kifu/](https://gaomenggu.github.io/kifu/)（内置本地内存沙箱，无需部署即可直接体验全部看板、时间线、会话、习惯图表、详情抽屉、快捷键与 4 页签设置中心）
>
> 本项目基于上游开源项目 **[gweber/kifu](https://github.com/gweber/kifu)** 进行深度中文重构与架构扩展。非常感谢原作者 **Taro ([gweber](https://github.com/gweber))** 提出将围棋「**棋谱（Kifu）**」与「**余味 / 潜力（Aji）**」概念引入 AI 编程会话复盘的绝佳创意与扎实基础。

Kifu 能够汇聚来自多台设备（Linux / macOS / Windows）上 **Claude Code、Codex CLI、Gemini CLI、Antigravity（反重力 CLI / IDE）、DSH、Cline、Hermes Agent、OpenCode** 以及任意自定义 Agent 的历史会话，自动脱敏、增量向量化并提炼其中尚未完成的想法——那些深夜提出的设计、答应要做却中途切走的事项、只完成了一半的清单——并跨设备、跨会话、跨工具持续追踪，直到它们交付、放弃或沉寂，同时直观呈现你的工作节奏与使用习惯。

![待继续的想法（Aji）](docs/aji.png)

*「棋谱（Kifu）」是一盘围棋的完整记录；「余味（Aji）」是棋盘上尚未死透、随时可能重新盘活的潜能。Kifu 留存你的开发棋谱，并为每份余味排序。*

---

## 本版本架构与体验亮点

相比上游 `0.4.1`，本仓库（[GaoMengGu/kifu](https://github.com/GaoMengGu/kifu)）已完成五阶段系统化重构：

1. **轻量架构与高性能增量管线**
   - **纯 NumPy 层次聚类**：彻底移除 `scikit-learn`/`scipy` 依赖，以精确连通分量预分桶 + UPGMA 算法实现等价聚类，多架构容器镜像从 `758MB` 瘦身至 **`469MB`**。
   - **增量计算与全文检索**：按会话 `digest_hash` 增量构建与局部向量化 `moves`（自动清理孤立向量）；内置 SQLite FTS5 trigram 全文检索（`ideas_fts`）与响应 `GZip` + `ETag`/`304` 协商缓存。
   - **外部向量服务解耦**：支持任意兼容 OpenAI `/v1/embeddings` 的外部向量服务（自建 Ollama、vLLM、OneAPI/网关、SiliconFlow、OpenAI 等），支持 `KIFU_EMBED_URL` / `KIFU_EMBED_MODEL` / `KIFU_EMBED_API_KEY` 配置、`Retry-After` 退避重试与 `kifu probe-embed` / 网页一键连通性测试。
2. **模块化后端、统一领域语义与零漂移解析器**
   - 后端 Web 服务拆分为清晰的 `kifu/server/` 子包（缓存、后台任务与超时/取消控制、定时整理调度器、7 组领域路由），同时保留 `kifu.api` 兼容门面。
   - 通过 `kifu/domain.py` 统一 Web API、CLI、MCP、Hooks 的「待继续想法 / 归档项目 / 个人对话 / 项目归属覆盖」口径。
   - 提取纯标准库 `kifu/parsers/`，并通过 `scripts/build_skill_push.py` 自动打包生成零依赖单文件 [skills/kifu-sync/scripts/kifu_push.py](skills/kifu-sync/scripts/kifu_push.py)（含 `--check` CI 零漂移校验与文件解析/`zstd` 解压前置 `mtime` 过滤）。
3. **零 Node 构建模块化 Web UI、指纹缓存与严格 CSP**
   - 前端按职责拆分为 `kifu/web/js/`（`00-core.js` 至 `09-jobs-boot.js`）10 个模块；Live 服务模式下自动生成带内容指纹的 `/assets/styles.<hash>.css` 与 `/assets/app.<hash>.js`（`immutable` 强缓存），首页 HTML 仅 **`~12KB`** 并启用严格 `script-src 'self'` CSP；`kifu report` 则内联导出带交互沙箱的独立单文件离线 HTML。
   - 「和纸玄石」视觉体系（CSS `light-dark()` 自动适配浅色/深色/跟随系统）；提供右侧滑出详情抽屉与单键快捷键（`←/→/D/X/P/R/M/Esc`）、时间线滚轮缩放与 `Shift+滚轮`/拖拽横向移动、支持 `~`/`?` 未归类项目筛选、后台定时整理调度、项目管理与归档、以及 4 页签「设置中心」。
4. **多设备、多 Agent 协同采集、自主提炼与跨端汇总（免服务端大模型 API）**
   - 提供零第三方依赖的通用 Agent Skill 套件 **[skills/kifu-sync/](skills/kifu-sync/)** 与开放 `/api/ingest/*` HTTP 管线。
   - 支持 **Mac / Windows（含 `D:\` 等非用户盘目录）/ Linux** 多台设备分别采集 8 款 Agent 日志推送至同一 Kifu 服务端：自动按 `project_roots` 统一项目名、UUID 自动去重、非 UUID 短 ID 自动按主机名防撞、Gemini 自动跨工具恢复 `projectHash`。
   - 任意一台设备上的 **Antigravity、Claude Code、Codex、Gemini CLI、DSH** 均可拉取全库待提炼会话由 Agent 自身完成提炼与跨设备聚类归纳，零额外大模型 API 费用即可自动汇总上墙。
5. **访问密钥登录门户与容器安全加固**
   - 美观的访问密钥登录页，签发带随机 nonce 的 HMAC-SHA256 `HttpOnly` 会话 Cookie（反代 HTTPS 自动加 `Secure`、支持登出单端/全端吊销与单 IP 防爆破限流）；API 支持 `Authorization: Bearer`、`X-Management-Key`、`X-API-Key` 与最小权限独立推送密钥 `KIFU_INGEST_KEY`。
   - 容器采用非 root 独立用户 `kifu (1000:1000)`、多架构 SHA-256 校验锁文件（`pip --require-hashes`）、内置 `openssh-client` 与 `HEALTHCHECK`，Compose 默认开启 `cap_drop: [ALL]`、`no-new-privileges:true` 与 `tmpfs: [/tmp]`。

---

## 核心功能

### Web 控制台（`kifu serve`）
- **待继续的想法（Aji）**：支持双栏紧凑 / 单栏完整视图切换与右侧滑出详情抽屉（键盘 `←/→/D/X/P/R/M/Esc`）；按潜力分、最近活跃、沉寂天数或投入时长排序；展示 AI 判词、未完成清单、用户原话、Git 后续提交核实状态、跨工具流转旅程、活跃时长与 Token 消耗；支持标记完成/忽略、调整项目归属、重命名、合并与拆分线索。
- **时间线（Timeline）**：按项目泳道直观展示每个想法从提出到最近活跃的生命轨迹，支持鼠标滚轮定点缩放、`Shift+滚轮` / 拖拽横向平移及键盘聚焦激活。
- **会话记录（Sessions）**：按日归档各设备与各工具会话，顶部提供流水线状态筛选胶囊（已汇总 / 待汇总 / 待提炼 / 待向量化 / 无线索 / 已拒答 / 已归档），支持批量归档无线索会话、重置重新提炼、调整项目归属、一键复制续聊命令与「查看轮次」预览。
- **使用习惯（Habits）**：活跃时段热力图、每周提问方式分布、连续专注时长与回复间隔折线图、多会话切换频率、被落下的助手提问、时间投入去向与跨工具流转统计。
- **设置中心（4 页签）**：常规与外观/向量连通性测试、定时同步整理策略（按间隔或每日定时）、项目管理与归档、Agent 接入指南（自动区分 Windows / Linux / macOS 命令）。

| | |
|---|---|
| ![时间线](docs/timeline.png) | ![会话记录](docs/sessions.png) |

![使用习惯](docs/habits.png)

### 深度集成与研发工具
- **Claude Code 原生集成（`kifu install claude`）**：会话启动自动提示当前项目未完成想法、**Déjà vu** 相似旧想法提醒、会话结束自动入队增量分析，以及内置 stdio **MCP Server**（`kifu_ideas`、`kifu_idea`、`kifu_brief`、`kifu_decisions`、`kifu_why`、`kifu_mark`）。
- **意图溯源（`kifu blame file:line`）**：类似 `git blame`，直接追溯写出某行代码的 AI 会话、用户原始提示词与所属想法。
- **决策与承诺（`kifu decisions` / `kifu promises`）**：提取架构选型背后的原因，以及助手曾承诺「稍后再做」却遗忘的事项。
- **规则沉淀与记忆体检（`kifu rules` / `kifu memory-check`）**：从反复纠正中归纳可写入 `CLAUDE.md` 的中英文规则建议，并检查失效路径与孤立记忆文件。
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
# 推荐：为远程多设备 Agent Skill 分配最小权限推送密钥（仅可调用 /api/ingest/*）
# KIFU_INGEST_KEY=请替换为独立推送密钥

# 外部向量化服务（兼容任意 OpenAI /v1/embeddings 接口）
KIFU_EMBED_URL=http://your-embedding-host:11434/v1/embeddings
KIFU_EMBED_MODEL=bge-m3
KIFU_EMBED_API_KEY=

# 可选：服务端大模型分析 API（支持 KIFU_LLM_API_KEY 或 KIFU_OPENAI_API_KEY；若采用 Agent Skill 自主提炼可留空）
KIFU_LLM_URL=https://api.openai.com/v1/chat/completions
KIFU_LLM_MODEL=
KIFU_LLM_API_KEY=
```

3. 编辑 `deploy/config.toml`：
   - 如跨设备访问，在 `allowed_hosts` 中添加服务端的局域网 IP、Tailscale IP 或域名。
   - 如多台电脑使用不同代码根目录（例如 macOS `~/code`、Windows `D:/code`、Linux `/srv/repos`），在 `project_roots` 中一并列出，Kifu 会自动将同一项目统一归类。
   - 如需挂载本机 Agent 日志目录或额外端口，可创建 `compose.override.yml`（已被 `.gitignore` 忽略）。

4. 拉取多架构镜像（`linux/amd64` + `linux/arm64`）并启动服务：

```bash
docker compose pull
docker compose up -d
# 如需本地源码构建：docker compose build app && docker compose up -d
# 验证外部向量服务连通性：
docker compose exec -T app kifu probe-embed
```

> 本仓库已配置 GitHub Actions 自动化工作流：
> - **质量测试（[.github/workflows/test.yml](.github/workflows/test.yml)）**：在 Python 3.11/3.12/3.13 上运行全仓 `ruff`、`build_skill_push.py --check`、全量 `pytest`，并执行主 Web UI 与 Hermes 面板的 `jsdom` 真实渲染冒烟测试。
> - **镜像构建（[.github/workflows/docker.yml](.github/workflows/docker.yml)）**：仅在 `main` 更新、推送 `v*` 标签或发布 Release 且通过测试门禁后，构建并推送多架构镜像 `ghcr.io/gaomenggu/kifu`。
> - **版本发布（[.github/workflows/release.yml](.github/workflows/release.yml)）**：手动触发即可从 `0.0.1` 起自动打 `vX.Y.Z` Tag、生成 GitHub Release 并同步构建对应版本镜像。
> - **静态 Demo（[.github/workflows/pages.yml](.github/workflows/pages.yml)）**：合并至 `main` 时自动生成单文件交互式 Demo 并部署至 GitHub Pages（[https://gaomenggu.github.io/kifu/](https://gaomenggu.github.io/kifu/)）。

访问 `http://127.0.0.1:18765`，在登录页输入 `KIFU_AUTH_KEY` 即可进入控制台。

### 方式二：零模型 Demo 本地体验

```bash
pip install -e ".[web]"
kifu demo /tmp/kifu-demo
KIFU_CONFIG=/tmp/kifu-demo/config.toml kifu serve
```

---

## 多设备、多 Agent 协同同步与自主提炼（`skills/kifu-sync`）

Kifu 提供零第三方依赖的通用 Agent Skill 套件 **[skills/kifu-sync/](skills/kifu-sync/)**（仅需 Python 3.11+ 标准库，支持直接复制部署到任意设备），适用于 **Antigravity（反重力 CLI / IDE）、Claude Code、Codex CLI、Gemini CLI、DSH、Cline、Hermes Agent、OpenCode** 等全部 8 款工具：

### 典型多设备协同流程

1. **在每台设备执行一次持久化配置**（分别设置清晰的主机名 `--set-host`，推荐使用最小权限 `KIFU_INGEST_KEY`）：

```bash
# macOS / Linux 示例（Windows 请改用 python 或 py -3，局域网/Tailscale 有代理时建议加 --set-no-proxy）
python3 skills/kifu-sync/scripts/kifu_push.py config \
  --set-url "http://你的Kifu服务地址:18765" \
  --set-key "你的 KIFU_INGEST_KEY 或 KIFU_AUTH_KEY" \
  --set-host "macbook-pro"
```

2. **各设备增量采集并推送本机全部 Agent 会话**（先按 `mtime`/增量状态预过滤，未变更文件零解析、零解压）：

```bash
# 预览将同步哪些新增/变更会话
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool all --dry-run

# 增量采集并推送本机全部 8 款 Agent（自动脱敏、跨设备项目名对齐、多设备防 ID 冲突）
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool all
# 仅采集最近 7 天或指定工具：
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool antigravity --since-days 7
```

3. **在任意一台设备上由 Agent 自主提炼待分析会话**（可同时提炼其他设备推送来的会话，无需服务端大模型 API）：

```bash
# 拉取待提炼会话摘要（已自动跳过网页端已归档会话）
python3 skills/kifu-sync/scripts/kifu_push.py pull-pending --limit 5

# 由当前 Agent 阅读 digest 提炼 threads/decisions/promises 后提交（服务端自动向量化并跨设备聚类上墙）
python3 skills/kifu-sync/scripts/kifu_push.py push-analysis result.json --analyzer agent:antigravity
```

4. **（可选）跨设备/跨工具候选簇高质量归纳**：

```bash
python3 skills/kifu-sync/scripts/kifu_push.py pull-links --limit 10
python3 skills/kifu-sync/scripts/kifu_push.py push-links consolidated.json
```

5. **一站式提交当前对话与提炼结果**（适合无本地日志文件的自定义/网页 Agent）：

```bash
python3 skills/kifu-sync/scripts/kifu_push.py push-bundle bundle.json
```

### 开放的 Agent 接入 HTTP API

所有 `/api/ingest/*` 接口均支持 `Authorization: Bearer <KEY>`、`X-Management-Key`、`X-API-Key` 或 `X-Kifu-Key` 鉴权（接受 `KIFU_INGEST_KEY` 或 `KIFU_AUTH_KEY`）：

| 接口 | 说明 |
| --- | --- |
| `GET /api/ingest/status` | 查询各 Agent 工具接入统计、待提炼会话数与向量配置状态 |
| `POST /api/ingest/sessions` | 推送标准化会话（自动脱敏、增量构建 `moves` 并局部向量化） |
| `GET /api/ingest/pending` | 拉取待 Agent 自主提炼的会话摘要与目标 Schema（自动跳过已归档会话） |
| `POST /api/ingest/analysis` | 提交 Agent 提炼的 `threads` / `decisions` / `promises` 并自动聚类发布 |
| `GET /api/ingest/pending-links` | 拉取待合并的跨设备/跨会话候选聚类簇（成员含 `host` 与 `tool`） |
| `POST /api/ingest/links` | 提交 Agent 归纳的跨会话合并结果并重建想法看板 |
| `POST /api/ingest/bundle` | 一站式提交会话与提炼结果，一次完成入库、向量化与上墙 |

详细工作流、多设备配置与字段规范见 [skills/kifu-sync/SKILL.md](skills/kifu-sync/SKILL.md) 和 [skills/kifu-sync/references/schema.md](skills/kifu-sync/references/schema.md)。

---

## 隐私与安全

- **入库前自动脱敏（[kifu/redact.py](kifu/redact.py)）**：所有会话文本在写入 SQLite、向量化或分析前，都会自动将常见 API Key、JWT、私钥、URL 凭证及敏感键值对替换为 `[redacted:<kind>]`。
- **访问与跨站防护**：强制校验 `Host`（防 DNS Rebinding）与写请求 `Origin`（防 CSRF）；全接口失败凭据限流；Web 控制台启用 `script-src 'self'` 严格 CSP 与安全响应头；`/api/ingest/*` 限制请求体上限（默认 32MB，可通过 `KIFU_MAX_INGEST_BYTES` 调整）。
- **公网发布建议**：内置服务为 HTTP，建议仅在可信本机、局域网或 Tailscale 内网使用；如需公网暴露，请置于 HTTPS 反向代理之后，详见 [SECURITY.md](SECURITY.md)。

---

## 开发与测试

```bash
pip install -e ".[dev]"

# 1. 代码规范与 Skill 零漂移校验
ruff check kifu tests hermes-plugin scripts skills/kifu-sync/scripts/kifu_push.py
python scripts/build_skill_push.py --check

# 2. 全量单元测试与多设备端到端测试（基于合成数据，不依赖外网和付费 API）
NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost pytest -q tests/

# 3. 前端组装语法校验与 jsdom 渲染冒烟测试
python -c "from kifu import report; open('/tmp/kifu-app-check.js','w').write(report.assemble_js())"
node --check /tmp/kifu-app-check.js && node --check hermes-plugin/dashboard/dist/index.js
```

> 若修改了 `kifu/parsers/` 或 `scripts/kifu_push_cli.py`，请运行 `python scripts/build_skill_push.py` 重新生成 `skills/kifu-sync/scripts/kifu_push.py`。

---

## 致谢

衷心感谢原项目 **[gweber/kifu](https://github.com/gweber/kifu)** 及其作者 **Taro** 的开源贡献。原项目用围棋「棋谱」与「余味（Aji）」来重新审视人类与 AI 编程助手协作过程的设计哲学令人深受启发，本项目的所有重构与中文扩展均建立在原仓库的优雅架构之上。

## License

MIT — 详见 [LICENSE](LICENSE)。
