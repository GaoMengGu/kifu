# Kifu Agent Ingestion & Distillation Schema

所有 HTTP 请求均通过以下任一方式鉴权：
- `Authorization: Bearer <KIFU_API_KEY>`
- `X-Management-Key: <KIFU_API_KEY>`

## 1. 会话结构（`POST /api/ingest/sessions`）

```json
{
  "tool": "gemini | dsh | claude | codex | cursor | custom",
  "host": "machine-name",
  "auto_embed": true,
  "sessions": [
    {
      "id": "optional-stable-id",
      "tool": "dsh",
      "host": "ubuntu",
      "cwd": "/home/user/code/my-app",
      "project": "optional-if-no-cwd",
      "branch": "main",
      "title": "会话标题",
      "started": "2026-12-01T09:00:00Z",
      "ended": "2026-12-01T09:45:00Z",
      "turns": [
        {
          "ts": "2026-12-01T09:00:00Z",
          "ended": "2026-12-01T09:05:00Z",
          "prompt": "用户提问原文",
          "reply": "助手回复内容（保留首尾关键信息即可）",
          "files": ["/home/user/code/my-app/src/app.py"],
          "commits": ["feat: add endpoint"],
          "queued": false
        }
      ]
    }
  ]
}
```

## 2. 提炼结果结构（`POST /api/ingest/analysis`）

```json
{
  "analyzer": "agent:gemini",
  "auto_embed": true,
  "auto_link": true,
  "analyses": [
    {
      "session_id": "gemini-abc123",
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
          "quote": "网页授权认证改为 cliproxyapi 以及 magpie 那种形式"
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

## 3. 跨会话聚类归纳结构（`POST /api/ingest/links`）

```json
{
  "consolidations": [
    {
      "input_hash": "cluster-hash-from-pull-links",
      "same_idea": true,
      "title": "合并后的想法标题",
      "summary": "跨会话的演变过程（起因、推进、停留位置）",
      "status": "shipped | started | proposed | parked | dropped | answered",
      "loose_ends": ["仅保留最新会话结束后仍未完成的事项"],
      "next_step": "继续推进的具体第一步",
      "verdict": "一句话判断是否值得继续捡起及原因"
    }
  ]
}
```

## 4. 一站式提交（`POST /api/ingest/bundle`）

支持在同一个请求内提交 `sessions`（每条 session 内可直接嵌套 `threads` / `decisions` / `promises`）或顶层 `analyses`，服务端一次完成入库、脱敏、向量化、线程向量化与聚类更新，直接展示到网页端。
