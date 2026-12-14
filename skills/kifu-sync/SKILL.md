---
name: kifu-sync
description: "Multi-device local session collector, startup context brief, rule sync, and distillation/consolidation workflow for Kifu. Works together with Kifu's Remote MCP (`/mcp`): use `kifu_push.py collect` or `kifu_push.py mcp-local` on each machine to push local coding-agent logs (Claude Code, Codex, Gemini CLI, Antigravity CLI/IDE, DSH, Cursor, Cline, Hermes, OpenCode) or import ChatGPT/Claude.ai exports, sync approved rules into `AGENTS.md`, fetch <300-token project startup context, and distill/consolidate ideas via Remote MCP."
---

# Kifu Multi-Device & Multi-Agent Sync / Distillation Skill

本 Skill 与 Kifu 服务端内置的 **远程 MCP（`/mcp`，支持 Streamable HTTP + OAuth 2.1）** 形成**最佳互补分工**：

| 层级 | 负责工具 | 职责 |
| --- | --- | --- |
| **本地多设备采集**（不可替代） | 本 Skill 的 `scripts/kifu_push.py collect` | 扫描各台 Windows / macOS / Linux 电脑本地硬盘上的 8 款 Agent 日志，增量推送至 Kifu 服务端脱敏并向量化 |
| **AI 提炼、汇总与查询**（首选） | **Kifu Remote MCP（`https://<你的域名>/mcp`）** | 供 **Google Gemini（网页版 / Windows 桌面端）**、Claude、Cursor、Antigravity 直接调用 `kifu_pull_pending` / `kifu_push_analysis` / `kifu_pull_links` / `kifu_push_links` 完成提炼与跨端归纳，免付费大模型 API |
| **纯内网/无 MCP 备选** | 本 Skill 的 `pull-pending` / `push-analysis` / `pull-links` / `push-links` | 当 Kifu 仅在局域网/Tailscale 内运行且当前 Agent 未配置 MCP 时，直接通过脚本完成同等提炼与汇总 |

> **多设备增量采集 8 款 Agent 日志 → 推送至 Kifu 脱敏并局部向量化 → 通过 Remote MCP（Gemini/Claude/IDE）或本机 Agent 拉取提炼线索/未完成项/决策/承诺 → 跨设备/跨工具自动聚类与高质量归纳 → 实时呈现在 Kifu 网页端**

---

## 一、多设备首次配置（支持 Windows / macOS / Linux）

脚本 `scripts/kifu_push.py` **仅依赖 Python 3.11+ 标准库**（由仓库 `kifu/parsers/` + `scripts/kifu_push_cli.py` 自动打包生成，可直接将整个 `skills/kifu-sync/` 目录复制到任意电脑独立运行）。

配置读取优先级：**命令行参数 (`--url` / `--key`，可放在子命令前或后) > 环境变量 (`KIFU_URL` / `KIFU_API_KEY` / `KIFU_INGEST_KEY`) > 本地持久化配置文件**。

> 注意：若同时使用外部 MCP 聚合网关（如 MCPHub），`KIFU_URL` 必须指向 **Kifu 服务端本体**（提供 `/api/ingest/*`），不要填成网关面板地址；日常编码常驻挂载远程 MCP 可使用轻量模式 `/mcp?mode=work`，集中提炼归纳可使用 `/mcp?mode=ingest` 或默认全功能 `/mcp`。

### 方式零（推荐统一 MCP 管理）：本地 `mcp-local` stdio 采集桥

如果你希望在 DSH、Claude Code、Codex、Antigravity、Cursor 中**统一以 MCP 方式触发本机增量采集**（且原始日志直接在本地通过 HTTP 推送、不占用大模型上下文），可在本地 Agent 的 MCP 配置中注册：

```json
{
  "mcpServers": {
    "kifu-local": {
      "command": "python3",
      "args": ["/path/to/skills/kifu-sync/scripts/kifu_push.py", "mcp-local"]
    }
  }
}
```

注册后仅暴露 2 个本地工具：`kifu_local_status` 与 `kifu_collect_local`，配合远程 Kifu `/mcp` 即可全流程 MCP 化管理。

### 方式一：本地持久化配置（推荐，跨终端与 IDE Agent 免重启即生效）

请在**每台参与同步的设备**上分别执行一次，建议为每台机器设置清晰易辨的 `--set-host`（如 `macbook-pro`、`win-pc`、`ubuntu-dev`），并优先使用最小权限的推送密钥 `KIFU_INGEST_KEY`（仅授权 `/api/ingest/*`）：

```bash
# Linux / macOS 使用 python3；Windows 使用 python 或 py -3
python3 scripts/kifu_push.py config \
  --set-url "http://你的Kifu服务地址:18765" \
  --set-key "你的 KIFU_INGEST_KEY 或 KIFU_AUTH_KEY" \
  --set-host "你的设备名称"

# Windows 若开启了系统代理/Clash 且访问局域网或 Tailscale 地址，建议启用直连绕过代理：
python scripts\kifu_push.py config --set-no-proxy

# 查看当前生效配置（不会回显明文密钥）
python3 scripts/kifu_push.py config
```

配置自动保存在 `%APPDATA%\kifu-sync\config.json`（Windows）或 `~/.config/kifu-sync/config.json`（macOS/Linux，权限 `600`）。

### 方式二：按平台设置环境变量

- **Linux / macOS（bash / zsh）**：
  ```bash
  export KIFU_URL="http://127.0.0.1:18765"
  export KIFU_API_KEY="你的访问密钥或推送密钥"
  ```
- **Windows PowerShell（当前窗口）**：
  ```powershell
  $env:KIFU_URL = "http://你的Kifu服务地址:18765"
  $env:KIFU_API_KEY = "你的访问密钥或推送密钥"
  ```
- **Windows PowerShell（用户级永久生效，需重开窗口/IDE）**：
  ```powershell
  [Environment]::SetEnvironmentVariable("KIFU_URL", "http://你的Kifu服务地址:18765", "User")
  [Environment]::SetEnvironmentVariable("KIFU_API_KEY", "你的访问密钥或推送密钥", "User")
  ```

### 多设备服务端对齐检查

- **`allowed_hosts`**：若从其他设备通过局域网 IP、Tailscale IP 或域名访问 Kifu，请确保服务端 `deploy/config.toml` 的 `allowed_hosts` 包含该主机地址（否则返回 `421 host not allowed`）。
- **`project_roots`**：若不同电脑的代码目录不同（例如 macOS `~/code`、Linux `~/code`、Windows `D:/code`），在服务端 `deploy/config.toml` 中配置 `project_roots = ["~/code", "D:/code"]`，同一项目跨设备会自动归一为相同的项目名。

---

## 二、标准工作流（同步 → 提炼 → 跨端归纳）

### 步骤 1：检查连通性与待提炼队列

```bash
python3 scripts/kifu_push.py status
```

确认 `health.ok == true`、`ingest.embed_configured == true`，并查看当前 `ingest.pending_sessions`（全库待提炼会话数）及各工具已同步数量。

### 步骤 2：增量收集本机全部 Agent 会话并提交向量化

- **方式 A：一键增量采集本机全部 8 款 Agent 历史日志**

```bash
# 先预览本次将推送的新增/变更会话（不实际发送）
python3 scripts/kifu_push.py collect --tool all --dry-run

# 增量采集并推送（claude / codex / gemini / antigravity / dsh / cline / hermes / opencode）
python3 scripts/kifu_push.py collect --tool all

# 首次同步历史较多时，可按最近 N 天与较小批次稳步推送：
python3 scripts/kifu_push.py collect --tool all --since-days 14 --batch 5

# 或仅采集指定 Agent：
python3 scripts/kifu_push.py collect --tool antigravity
python3 scripts/kifu_push.py collect --tool codex
python3 scripts/kifu_push.py collect --tool gemini
python3 scripts/kifu_push.py collect --tool dsh --path ~/.dsh/sessions
```

多设备与增量机制说明：
- **前置增量预过滤**：在读取文件正文或 `zstd` 解压 Codex 归档前，脚本会先核对 `mtime` + `size`（SQLite 工具核对消息数与最新时间戳），未变更会话直接跳过；状态文件位于 `~/.local/share/kifu-sync/state.json`（Windows 在 `%LOCALAPPDATA%\kifu-sync\state.json`）。
- **多设备防重与防撞**：
  - Claude Code、Codex、Antigravity 的全局 UUID 会话自动与服务端去重（本地扫描 + 远程推送不会重复建会话）。
  - Cline、Gemini、DSH、Hermes、OpenCode 等非 UUID 短 ID 会自动带上 `--host` 设备前缀（如 `win-pc-1775` 与 `macbook-pro-1775`），不同设备绝不撞 ID。
- **跨工具 `known_cwds` 恢复**：执行 `--tool all` 时会先采集携带明确 `cwd` 的工具，再把已知目录传给 Gemini CLI / Antigravity 用于 `projectHash` 与路径恢复。
- **续聊自动触发重提炼**：某会话后续新增轮次后再次 `collect`，服务端会检测到 `digest_hash` 变化并自动将其重新放回 `pull-pending` 队列。

- **方式 B：直接一站式提交当前对话与提炼结果（适用于无本地日志的自定义/网页 Agent）**

```bash
python3 scripts/kifu_push.py push-bundle - <<'EOF'
{
  "tool": "dsh",
  "host": "my-laptop",
  "sessions": [
    {
      "id": "session-20261201-01",
      "cwd": "/path/to/project",
      "title": "重构认证与向量配置",
      "turns": [
        {
          "ts": "2026-12-01T10:00:00Z",
          "prompt": "把认证改成密钥登录页，移除本地 Ollama",
          "reply": "已完成 auth.py 与登录页重构，剩余测试待补全。",
          "files": ["/path/to/project/kifu/auth.py"],
          "commands": ["pytest -q tests/"]
        }
      ],
      "threads": [
        {
          "title": "密钥登录认证重构",
          "kind": "feature",
          "status": "started",
          "summary": "将网页 Basic Auth 改造为访问密钥登录页与 HttpOnly Cookie。",
          "first_move": 1,
          "last_move": 1,
          "quote": "把认证改成密钥登录页，移除本地 Ollama",
          "loose_ends": ["补充端到端登录测试"],
          "next_step": "在 tests/test_kifu.py 中增加登录与 Cookie 校验测试",
          "keywords": ["auth", "login", "cookie"]
        }
      ]
    }
  ]
}
EOF
```

### 步骤 3：AI 提炼待分析会话（优先使用 Remote MCP，备选 CLI 脚本）

- **方式 A（推荐，已连接 Kifu Remote MCP 时）**：直接使用 MCP 工具完成提炼与跨会话归纳，无需落盘临时 JSON 文件（适用于 **Gemini 网页版 / Windows 桌面端**、Claude、Cursor、Antigravity）：
  1. 调用 `kifu_ingest_status` 查看全库 `pending_sessions`、`pending_links` 与目标 `language`；
  2. 调用 `kifu_pull_pending(limit=3..5)` 拉取待提炼会话摘要；
  3. 阅读每条 `digest` 按 `references/schema.md` 规范提炼 `threads` / `decisions` / `promises` 后，调用 `kifu_push_analysis(analyzer="agent:<客户端名>", analyses=[...])`；
  4. 若 `pending_links > 0`，调用 `kifu_pull_links(limit=10)` 并在判断 `same_idea` 与整理判词后调用 `kifu_push_links(consolidations=[...])`。

- **方式 B（纯内网 / 未配置 MCP 时的 CLI 备选）**：任意一台设备上的 Agent 均可拉取全库（包含其他设备同步上来的）待提炼会话，按批提炼：

1. 拉取待提炼会话摘要（已自动跳过网页端手动归档的会话，每次建议 `--limit 5`）：

```bash
python3 scripts/kifu_push.py pull-pending --limit 5
# 也可按工具或指定会话过滤：
python3 scripts/kifu_push.py pull-pending --tool antigravity --limit 5
```

2. 阅读返回的每条会话 `digest`（`[M1]`、`[M2]` 为 move 编号），按 `references/schema.md` 规范**由你（当前 Agent）亲自提炼**：
   - `threads`：该会话中每个独立的想法/功能/调研/修复/决策线索。
     - 同一目标的连续轮次合并为一条 thread，不要每个 move 拆一条；纯闲聊/一次性杂项可返回空数组 `[]`。
     - `status` 必须基于真实产出证据（文件写入/提交记录）：`shipped` / `started` / `proposed` / `parked` / `dropped` / `answered`。
     - `loose_ends`：具体、可执行的未完成事项（含已接受但未做的建议、列表漏项、延后事项）。
     - `quote`：保留用户原话（原语言，不超过 200 字）。
     - 标题、摘要、未完成项、下一步使用返回的 `language` 字段指定语言（如简体中文）。
   - `decisions`（可选）：架构/方案选择及其原因（`text`、`because`、`quote`）。
   - `promises`（可选）：助手延后/跳过未做的承诺事项（`text`、`because`、`quote`）。

3. 回传提炼结果（服务端自动线程向量化，并立即以免模型聚类将跨设备/跨工具线索合并展示到网页端）：

```bash
python3 scripts/kifu_push.py push-analysis - --analyzer agent:antigravity <<'EOF'
{
  "analyses": [
    {
      "session_id": "...",
      "threads": [...],
      "decisions": [...],
      "promises": [...]
    }
  ]
}
EOF
```

### 步骤 4：跨设备/跨会话聚类高质量归纳（可选）

当多个设备或多个 Agent 的会话被聚类到同一个候选想法簇时，服务端会先生成确定性汇总立即上墙，同时将该簇保留在 `pull-links` 队列中等待 Agent 撰写高质量演变摘要与判词：

```bash
python3 scripts/kifu_push.py pull-links --limit 10
```

返回的每个 `cluster` 均附带 `input_hash` 以及每条线索的 `host`、`tool`、`project`、`first_ts`、`summary`、`loose_ends`。判断 `same_idea` 并整理最新未完成清单后提交：

```bash
python3 scripts/kifu_push.py push-links - <<'EOF'
{
  "consolidations": [
    {
      "input_hash": "...",
      "same_idea": true,
      "title": "...",
      "summary": "...",
      "status": "started",
      "loose_ends": ["..."],
      "next_step": "...",
      "verdict": "..."
    }
  ]
}
EOF
```

提交后该归纳结果会持久化，后续增量重建看板也不会覆盖。

---

## 三、常见问题排查

| 现象 | 原因与处理 |
| --- | --- |
| `HTTP 421: host not allowed` | 服务端 `deploy/config.toml` 的 `allowed_hosts` 未包含当前访问的 IP 或域名，补充后重启服务端即可。 |
| Windows 连接局域网/Tailscale 超时或 502 | 系统代理劫持了内网请求，执行 `python scripts\kifu_push.py config --set-no-proxy` 或加 `--no-proxy`。 |
| `HTTP 413: ingest payload too large` | 单批会话体积超过 32MB 上限，降低 `--batch 3` 即可（或调整服务端 `KIFU_MAX_INGEST_BYTES`）。 |
| Codex `.jsonl.zst` 无法读取 | 需本机已安装 `zstd` 命令行工具并在 `PATH` 中可见。 |
| 同一项目在不同电脑拆成两个项目 | 在服务端 `deploy/config.toml` 的 `project_roots` 中补齐各机器根目录（如 `["~/code", "D:/code"]`）。 |
| 开发者修改解析逻辑 | 切勿直接编辑 `scripts/kifu_push.py`；请修改 `kifu/parsers/` 或 `scripts/kifu_push_cli.py` 后运行 `python scripts/build_skill_push.py` 重新生成并通过 `--check` 校验。 |

## 注意事项

- 提交前切勿包含真实密码或 API Key（Kifu 服务端入库前也会自动执行 `redact` 脱敏）。
- 优先使用增量 `collect`，重复执行完全幂等，不会产生重复会话。
- 详细字段定义与示例见 `references/schema.md`。
