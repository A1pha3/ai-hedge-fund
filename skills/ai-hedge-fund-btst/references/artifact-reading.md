# Artifact Reading Guide

Load before drafting BTST outputs. Artifacts are truth; never fill gaps with generic market commentary.

## Source priority

0. `operator_summary.json`（若存在且 schema_version=1）：运行状态/降级原因/路径索引的派生视图，不覆盖 canonical execution contract；`failed` 时停止报 blocker。
1. 规则版：`data/reports/btst_full_report_YYYYMMDD.json` → 同名 Markdown。
2. 多智能体版：`session_summary.json` → 其 `btst_followup`/artifacts 索引；provenance 与 optimized/fallback 以 `optimization_profile_resolution` 为准（缺失时回退 legacy profile 字段并如实写明证据不足）。
3. 候选语义：`btst_next_day_priority_board_latest.json`、`btst_next_day_trade_brief_latest.json`。
4. 执行语义：`btst_premarket_execution_card_latest.json`、`btst_opening_watch_card_latest.json`。
5. 仅背景补充：catalyst_theme_frontier、close validation、control tower artifacts。

## Rules

- JSON 用于计数/层级/来源路径；Markdown 用于叙述原文。artifact 冲突时：候选语义信下游 BTST artifact，文件位置信 `session_summary.json`。
- 只允许从 artifacts 提取 Alpha（sample_size / interval_or_shrinkage / payoff / win-rate-vs-payoff divergence）、Beta（entry/cancel/upgrade/downgrade/time_window/cost）、Gamma（regime/gate/breadth/sector/赚钱效应）；拿不到就写 `artifacts not available` 或 `context weak`。
- lane 不混：primary/selected、backup/near_miss、opportunity、research、shadow/upstream-shadow 保持分层，不压平成一张交易清单。
- next trade date 必须真实可核；无法恢复则停止。
