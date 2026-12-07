---
description: Kifu 项目核心工程约束、打包同步与提交前门禁
---

# Kifu 项目开发规范

## 依赖与纯标准库约束
- 保持零新增运行时依赖，不随意修改 `deploy/requirements.txt`。
- `kifu/parsers/` 必须保持纯标准库可静态导入（受 `test_parsers_package_is_stdlib_only` 约束）；引用高版本标准库或可选包（如 `compression.zstd`、`zstandard`）时须使用 `importlib.import_module` 动态加载。

## Skill 单源打包与 YAML Frontmatter
- 不要直接编辑 `skills/kifu-sync/scripts/kifu_push.py`；修改 `kifu/parsers/*` 或 `scripts/kifu_push_cli.py` 后，必须运行 `.venv/bin/python scripts/build_skill_push.py` 重新生成并通过 `--check` 校验。
- `skills/*/SKILL.md` 的 YAML frontmatter 字段值若包含 `: `，必须整体加双引号，避免严格 YAML 解析器静默跳过加载。

## 本地测试与提交前门禁
- 提交前必须全部通过：
  1. `docker compose config --quiet`
  2. `.venv/bin/python scripts/build_skill_push.py --check`
  3. `.venv/bin/ruff check kifu tests hermes-plugin scripts skills/kifu-sync/scripts/kifu_push.py`
  4. 合并前端 JS 语法校验（`report.assemble_js()` + `node --check`）
  5. `NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost .venv/bin/pytest -q tests/`
