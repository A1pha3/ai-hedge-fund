# Final Response Template

Load before final Chinese reply when BTST deliverables are ready.

- If a same-day decision card exists: start with `今日执行倾向` → `核心理由` → `文件位置` → `主线摘要` → `方案 A 状态`（激活时）。
- Reuse the same conservative/aggressive conclusion as `BTST-YYYYMMDD.md` / `BTST-LLM-YYYYMMDD.md`; do not invent a different judgment.
- `核心理由` 保留 1 条统计质量理由（样本/区间/胜率赔率/分化）+ 1 条市场或 gate 理由；无 artifact 支持就写 `artifacts not available`。
- `文件位置` 优先列决策卡、规则版、多智能体版、执行清单。
- `主线摘要` 保持简短，与顶部结论不冲突；无决策卡时从 `文件位置` 开始。
- 若 `operator_summary.json` 为 degraded/failed，先说明原因/blocker；不得让摘要覆盖 canonical contract。
- early-runner 贡献写“证据不足”/“sufficient”等时只依据 `incremental_evidence.status`，不得写“无增量价值”。
- profile 比较 scope 是 `doc_bundle_rendering` 且 `effective_decision_diff=false`；不得声称某 profile 已被证明更优。
