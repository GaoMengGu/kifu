# Kifu Agent Ingestion & Distillation Schema

所有 `/api/ingest/*` HTTP 请求均支持以下任一鉴权头（同时接受管理密钥 `KIFU_AUTH_KEY` 与最小权限推送密钥 `KIFU_INGEST_KEY`）：
- `Authorization: Bearer <KIFU_API_KEY>`
- `X-Management-Key: <KIFU_API_KEY>`
- `X-API-Key: <KIFU_API_KEY>`
- `X-Kifu-Key: <KIFU_API_KEY>`

默认单次请求体上限为 **32MB**（可通过环境变量 `KIFU_MAX_INGEST_BYTES` 调整）。

## 1. 会话结构（`POST /api/ingest/sessions`）

```json
{
  "tool": "claude | codex | gemini | antigravity | dsh | cline | hermes | opencode | custom",
  "host": "machine-name",
  "auto_embed": true,
  "sessions": [
    {
      "id": "optional-stable-id",
      "tool": "antigravity",
      "host": "win-pc",
      "cwd": "D:/code/my-app",
      "project": "optional-explicit-project-override",
      "branch": "main",
      "title": "会话标题",
      "started": "2026-12-01T09:00:00Z",
      "ended": "2026-12-01T09:45:00Z",
      "turns": [
        {
          "ts": "2026-12-01T09:00:00Z",
          "ended": "2026-12-01T09:05:00Z",
          "prompt": "用户提问原文",
          "reply": "助手回复内容（自动保留头 400 + 尾 1980 字符关键信息）",
          "files": ["D:/code/my-app/src/app.py"],
          "commands": ["pytest -q tests/"],
          "commits": ["feat: add endpoint"],
          "queued": false
        }
      ]
    }
  ]
}
```

- `id` 去重规则：
  - `claude` / `codex` / `antigravity` 的标准 UUID 会与服务端本地扫描对齐去重。
  - 短 ID（如 Cline 数字任务 ID、DSH/Gemini 自定义 ID）经 `kifu_push.py` 采集时会自动添加 `{host_slug}-` 前缀，避免多设备碰撞。
- `project`：可选。无 `cwd` 时直接作为项目名；同时提供 `cwd` 与 `project` 时会写入 `session_projects` 显式覆盖。

## 2. 拉取待提炼会话（`GET /api/ingest/pending`）

查询参数：`limit`（1–50，默认 10）、`tool`（可选）、`session_id`（可选）。
- 默认自动跳过网页端已归档会话（`session_marks.state = 'archived'`），除非显式指定 `session_id`。
- 返回 `total_pending`、`returned`、`language`、`sessions[]`（含 `[M1]`、`[M2]` 编号的 `digest`）、`thread_schema` 与 `notes_schema`。

## 3. 提炼结果结构（`POST /api/ingest/analysis`）

```json
{
  "analyzer": "agent:antigravity",
  "auto_embed": true,
  "auto_link": true,
  "use_server_llm": false,
  "analyses": [
    {
      "session_id": "antigravity-bbbbbbbb-1111-2222-3333-444444444444",
      "threads": [
        {
          "title": "简短清晰的想法名称",
          "kind": "project | feature | idea | research | question | fix | ops | chore | personal",
          "status": "shipped | started | proposed | parked | dropped | answered",
          "summary": "2-3 句概述起因、进展与现状",
          "first_move": 1,
          "last_move": 3,
          "quote": "最能代表该想法的用户原话（<=200字，保留原语言）",
          "loose_ends": ["具体未完成事项 1", "具体未完成事项 2"],
          "next_step": "下次捡起时的具体第一步",
          "keywords": ["关键词1", "关键词2"]
        }
      ],
      "decisions": [
        {
          "text": "采用访问密钥登录替代 Basic Auth",
          "because": "避免浏览器原生弹窗并支持多端 Agent Bearer 鉴权",
          "quote": "网页授权认证改为访问密钥登录门户形式"
        }
      ],
      "promises": [
        {
          "text": "补充远程电脑的 DSH 日志同步验证",
          "because": "当前先完成本机与 HTTP Skill 推送流程",
          "quote": "后续再验证另一台机器的同步"
        }
      ]
    }
  ]
}
```

- `auto_link: true`（默认）：提交后自动以 `backend="agent"` 立即重建想法看板，将同主题的跨设备/跨工具线索合并展示，且保留在 `pending-links` 中供后续精细归纳。

## 4. 跨会话聚类归纳结构（`GET /api/ingest/pending-links` & `POST /api/ingest/links`）

`GET /api/ingest/pending-links?limit=20` 返回 `total_pending`、`clusters[]`（每个 `cluster` 含 `input_hash`、`forced`、`thread_ids` 及包含 `host`/`tool`/`project`/`summary`/`loose_ends` 的 `members[]`）与 `schema`。

提交归纳结果至 `POST /api/ingest/links`：

```json
{
  "consolidations": [
    {
      "input_hash": "cluster-hash-from-pull-links",
      "same_idea": true,
      "title": "合并后的想法标题",
      "summary": "跨设备、跨会话的演变过程（起因、推进、停留位置）",
      "status": "shipped | started | proposed | parked | dropped | answered",
      "loose_ends": ["仅保留最新会话结束后仍未完成的事项"],
      "next_step": "继续推进的具体第一步",
      "verdict": "一句话判断是否值得继续捡起及原因"
    }
  ]
}
```

## 5. 一站式提交（`POST /api/ingest/bundle`）

支持在同一个请求内提交 `sessions`（每条 session 内可直接嵌套 `threads` / `decisions` / `promises`）或顶层 `analyses`，服务端一次完成入库、脱敏、增量向量化、线程向量化与聚类更新，直接展示到网页端。
