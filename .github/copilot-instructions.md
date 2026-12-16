# Copilot Instructions

项目指令的唯一真源是 `AGENTS.md`；机械规则由 `tests/agent_contracts/` 与领域测试执行，不在本文件重复。

```bash
uv run python src/main.py --auto
uv run python src/main.py --daily-action
uv run pytest tests/ -q
```
