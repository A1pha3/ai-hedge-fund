---
name: ai-hedge-fund-btst
description: 在本仓库处理次日（T+1）BTST 计划、5+2 份文档、执行清单、交集票高亮、early-runner 观察期、双 profile 对照与交易前决策卡时触发。"BTST/明天/次日/交易计划/全套文档/执行清单/early-runner/scheme_a/profile/决策卡"。
---

# ai-hedge-fund-btst

负责 BTST 次日文档流与方案 A 观察期选股流。真源在代码与脚本，本文件只留流程与判断规则。

## 默认输出

- 5 份核心文档 + （方案 A 激活或明确要求时）2 份 early-runner 预警；文件名用 signal date `YYYYMMDD`，真实 next trade date 不得写 `N/A`。
- 默认目录 `outputs/YYYYMM/YYYYMMDD_scheme_a/`（观察期）或 `outputs/YYYYMM/YYYYMMDD/`；用户给了自定义目录则不再追问。
- 阈值共享基线 `config/btst_strategy_thresholds.json`，除非用户明确要求试验值。

## 流程

1. 解析 signal date；无收盘数据就停止并报告 blocker。
2. 规则报告：`uv run python scripts/btst_full_report.py --trade-date YYYYMMDD`。
3. 统一文档包入口（优先）：
   ```bash
   uv run python scripts/generate_btst_doc_bundle.py --signal-date YYYYMMDD \
     --output-dir outputs/YYYYMM/<signal_dir> \
     --strategy-thresholds-config config/btst_strategy_thresholds.json \
     --no-refresh-early-runner
   ```
   用户要求保守 vs 激进/profile 比较/决策卡时加 `--compare-profiles conservative aggressive`，并桥接同一结论到主文档与最终回复。
4. 起草前按需加载 `references/artifact-reading.md`、`references/final-doc-spec.md`、`references/final-response-template.md`。
5. 分层：正式执行层（仅 `selected_actions`/`primary_entry`）→ 交集优先复审（仅 exact-date overlap）→ 补充复审（only early-runner/watchlist）→ 回补机会（`second_entry_reentry` 单列）。early-runner 只做观察/优先级增强，不抢正式主票决策权。
6. 交付前验证：文件齐全、中文、首次出现股票用 `代码 名称`；Alpha（样本+区间/收缩+赔率质量+分化）、Beta（逐票触发/取消/升级/降级/回补/时段/成本）、Gamma（market gate/板块/赚钱效应）证据来自当前 artifacts。

## 判断规则

- 不编造股票名、原因、排序、执行规则、交集关系或 provenance；缺失字段省略，但三个诊断区块缺失证据时必须显式写 `artifacts not available` 或 `context weak`，不能整块消失。
- `exact` 交集可优先复审；`stale_fallback` 只能历史参考；`unavailable` 按正式 BTST 走。任何 `shadow/research/opportunity/near_miss` 不得升为正式交易票。
- 低样本/高胜率低赔率/弱 market gate/弱板块语境必须降级，不得包装成稳定 alpha。
- 运行 provenance 以 `session_summary.json` / `optimization_profile_resolution` 为准；`default_fallback` 或 blocked 结论必须如实写出。
- 产物缺失时停止并报告 blocker，不伪造交付物。

参考：`references/artifact-reading.md`、`references/final-doc-spec.md`、`references/final-response-template.md`。
