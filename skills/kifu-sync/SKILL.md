---
name: kifu-sync
description: Collect all local coding-agent sessions (Claude Code, Codex, Gemini CLI, Antigravity CLI/IDE, DSH, Cline, Hermes, OpenCode, or current conversation), push them to Kifu for vectorization, distill ideas/loose-ends/decisions/promises using the Agent itself (no paid LLM API required), and publish consolidated ideas to the Kifu web dashboard.
---

# Kifu Agent Sync & Distillation Skill

使用本 Skill，任何具备工具调用能力的 AI Agent（**Gemini CLI**、**DSH**、**Claude Code**、**Codex**、**Antigravity** 等）都可以直接作为 Kifu 的「会话采集器 + 智能提炼引擎」，无需 SSH/rsync，也无需在 Kifu 服务端配置付费大模型 API，即可完成：

> **自动采集会话 → 推送至 Kifu 脱敏并向量化 → Agent 自主提炼线索/未完成项/决策/承诺 → 跨会话聚类与归纳 → 自动呈现在 Kifu 网页端**

## 配置连接信息（支持 Windows / macOS / Linux）

脚本读取连接参数的优先级为：**命令行参数 (`--url` / `--key`) > 环境变量 (`KIFU_URL` / `KIFU_API_KEY`) > 本地持久化配置文件**。

### 方式一：本地持久化配置（推荐，Windows / IDE Agent 免重启即生效）

只需执行一次，配置会自动保存到 `%APPDATA%\kifu-sync\config.json`（Windows）或 `~/.config/kifu-sync/config.json`（macOS/Linux，权限 `600`），所有终端、PowerShell、CMD 以及 GUI 启动的 Agent（Antigravity IDE、VS Code、Cursor 等）都能立刻读取：

```bash
# Linux / macOS 用 python3；Windows 用 python 或 py -3
python scripts/kifu_push.py config --set-url "http://你的Kifu地址:18765" --set-key "你的访问密钥或 KIFU_INGEST_KEY"

# 若 Windows 开启了 Clash/系统代理且访问局域网或 Tailscale 地址，建议加上 --set-no-proxy：
python scripts/kifu_push.py config --set-no-proxy

# 查看当前生效配置（不会回显明文密钥）
python scripts/kifu_push.py config
```

### 方式二：按平台设置环境变量

- **Linux / macOS（bash / zsh）**：
  ```bash
  export KIFU_URL="http://127.0.0.1:18765"
  export KIFU_API_KEY="你的访问密钥或推送密钥"
  ```
- **Windows PowerShell（当前窗口）**：
  ```powershell
  $env:KIFU_URL = "http://你的Kifu地址:18765"
  $env:KIFU_API_KEY = "你的访问密钥或推送密钥"
  ```
- **Windows PowerShell（用户级永久生效，需重开窗口/IDE）**：
  ```powershell
  [Environment]::SetEnvironmentVariable("KIFU_URL", "http://你的Kifu地址:18765", "User")
  [Environment]::SetEnvironmentVariable("KIFU_API_KEY", "你的访问密钥或推送密钥", "User")
  ```
- **Windows CMD**：
  ```cmd
  setx KIFU_URL "http://你的Kifu地址:18765"
  setx KIFU_API_KEY "你的访问密钥或推送密钥"
  ```

助手脚本位于本 Skill 目录的 `scripts/kifu_push.py`（仅使用 Python 标准库，零外部依赖；Windows 下如无 `python3` 命令请改用 `python` 或 `py -3`）。

## 工作流

### 1. 检查连通性与待处理状态

```bash
python3 scripts/kifu_push.py status
```

确认认证通过、外部向量化服务可用，并查看当前 `pending_sessions`（待提炼会话数）。

### 2. 收集本机全部 Agent 会话并提交向量化

- **方式 A：自动扫描本机全部 8 款已支持的 Agent 历史日志（跨平台增量，支持 Linux / macOS / Windows）**

```bash
# 一键增量扫描并推送本机全部 Agent（claude / codex / gemini / antigravity / dsh / cline / hermes / opencode）
python3 scripts/kifu_push.py collect --tool all

# 先预览将采集哪些会话（不实际推送）
python3 scripts/kifu_push.py collect --tool all --dry-run

# 或仅采集指定 Agent（例如 Antigravity 反重力、Gemini CLI、DSH）
python3 scripts/kifu_push.py collect --tool antigravity
python3 scripts/kifu_push.py collect --tool gemini
python3 scripts/kifu_push.py collect --tool dsh --path ~/.dsh/sessions
```

说明：
- `antigravity` 会自动扫描 `~/.gemini/antigravity-cli/brain` 与 `~/.gemini/antigravity/brain` 中的 `transcript.jsonl`。
- Claude / Codex / Antigravity 的 UUID 会话会自动与服务端去重；非 UUID 短 ID 会自动带上设备主机名前缀防多设备撞 ID。

- **方式 B：直接提交当前对话（适用于没有本地日志文件的 Agent，如网页/自定义 Agent）**

将当前对话整理为标准会话 JSON（或直接包含提炼好的 `threads`），通过 `push-bundle` 一步提交：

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
          "files": ["/path/to/project/kifu/auth.py"]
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

### 3. Agent 自主提炼待分析会话（替代服务端大模型 API）

1. 拉取待提炼会话摘要（每次建议 `limit=5`）：

```bash
python3 scripts/kifu_push.py pull-pending --limit 5
```

2. 阅读返回的每条会话 `digest`（其中 `[M1]`, `[M2]` 为 move 编号），按 `references/schema.md` 中的规范，**由你（当前 Agent）亲自提炼**：
   - `threads`：该会话中每一个独立的想法/功能/调研/修复/决策线索。
     - 同一目标的连续轮次合并为一条 thread，不要每个 move 拆一条。
     - `status` 必须基于真实产出证据（writes/commits）：`shipped` / `started` / `proposed` / `parked` / `dropped` / `answered`。
     - `loose_ends`：具体、可执行的未完成事项（包含已接受但未做的建议、列表漏项、延后事项）。
     - `quote`：保留用户原话（原语言，不超过 200 字）。
     - 标题、摘要、未完成项、下一步使用返回的 `language` 字段指定语言（如简体中文）。
   - `decisions`（可选）：架构/方案选择及其原因（`text`、`because`、`quote`）。
   - `promises`（可选）：助手自己延后/跳过未做的事项（`text`、`because`、`quote`）。

3. 提交提炼结果（服务端会自动完成线程向量化与聚类更新，直接展示到网页端）：

```bash
python3 scripts/kifu_push.py push-analysis - --analyzer agent:gemini <<'EOF'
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

### 4. 跨会话聚类归纳（可选，进一步提升多会话合并质量）

如果存在跨多个会话的候选想法簇，可以拉取后由 Agent 亲自判断 `same_idea` 并汇总：

```bash
python3 scripts/kifu_push.py pull-links --limit 10
# 归纳后提交：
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

## 注意事项

- 提交前切勿包含真实密码或 API Key（Kifu 服务端也会自动执行 `redact` 脱敏）。
- 优先使用增量 `collect`，重复执行是幂等的，不会产生重复会话。
- 详细字段定义见 `references/schema.md`。
