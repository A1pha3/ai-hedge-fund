# src/agents/

独立的 LangChain/LangGraph 分析代理，注册表单一真源在 `src/utils/analysts.py` 的 `ANALYST_CONFIG`（新增代理：实现文件 + 注册表项；不要复制结构清单到文档）。

代理间不得互相 import（仅允许自己的 `*_helpers.py` 与共享 `prompt_rules`）；LLM 调用只能经 `src/utils/llm.py.call_llm()`，禁止直接 provider SDK。以上由 `tests/agent_contracts/test_repo_invariants.py` 强制执行。
