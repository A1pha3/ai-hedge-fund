# 智能体面向非结构化文本盘点（2026-12-16）

原始指令快照：`main@77a2a737`（AGENTS.md 单文件 1,206,231 B）。全部逐块分类见 `statements.csv` / `inventory.json`。

## 汇总

| 层级 | 文件数 | 字节 | 载入方式 |
|---|---:|---:|---|
| Tier 1 指令/技能（会被注入或按触发读取） | 20 | 1,382,494 | 自动/按需 |
| Tier 2 被引用架构/规格/运行手册 | 163 | 2,660,397 | 默认不载入，仅在指路径时读 |
| Tier 3 归档/人类/研究文档 | 313 | 4,876,884 | 不载入 |

## 陈述分类（按字节）

| 类别 | 块数 | 字节 | 处理 |
|---|---:|---:|---|
| `duplicate_code_or_type` | 811 | 7,930,758 | 删除（代码/类型/git 历史已有） |
| `irreducible_judgment` | 186 | 911,655 | 仅保留精简判断规则 |
| `mechanically_enforceable` | 59 | 76,622 | 移入测试/lint 后删除 |

## AGENTS.md 按章节分类（字节）

| 章节 | 总字节 | duplicate | enforceable | irreducible |
|---|---:|---:|---:|---:|
| 测试 | 1,037,095 | 1,031,757 | 1,446 | 3,892 |
| 长期目标架构宪章（Revision 2 于 2026-07-26 已批准，尚未全部实现） | 111,238 | 100,354 | 9,469 | 1,415 |
| 当前选股系统状态（截至 2026-08-16） | 20,725 | 11,709 | 8,640 | 376 |
| 已知数据/逻辑陷阱（避坑） | 16,915 | 15,655 | 1,220 | 40 |
| 数据完整性（⚠ 最重要，曾因此误判） | 9,771 | 6,577 | 3,010 | 184 |
| 关键文件速查 | 5,991 | 21 | 5,970 | 0 |
| 每日自动调度（2026-08-18 起；2026-08-28 R54 双触发） | 1,410 | 740 | 408 | 262 |
| 分支卫生（autodev 会话收尾必做，勿让用户手动清理） | 1,200 | 421 | 0 | 779 |
| 当前 legacy 项目概览 | 957 | 286 | 671 | 0 |
| (preamble) | 189 | 152 | 0 | 37 |

## Tier 1 文件明细

| 文件 | 字节 | 行 | 角色 | 载入 | 处置 |
|---|---:|---:|---|---|---|
| `AGENTS.md` | 1,206,231 | 939 | root_instruction | auto_injected | trim_and_enforce |
| `.github/prompts/plan-institutionalMultiStrategyFramework.prompt.md` | 65,687 | 1191 | historical_prompt | not_loaded | delete |
| `skills/ai-hedge-fund-btst/SKILL.md` | 15,095 | 232 | skill | on_trigger | ablate_then_trim |
| `skills/stock-top8/SKILL.md` | 13,340 | 191 | skill | on_trigger | ablate_then_trim |
| `skills/stock-top8/references/final-doc-spec.md` | 12,614 | 260 | skill_reference | on_trigger | ablate_then_trim |
| `skills/ai-hedge-fund-btst/references/final-doc-spec.md` | 9,368 | 110 | skill_reference | on_trigger | ablate_then_trim |
| `skills/stock-top8/references/artifact-reading.md` | 6,471 | 97 | skill_reference | on_trigger | ablate_then_trim |
| `src/agents/AGENTS.md` | 6,166 | 126 | sub_instruction | on_demand | shrink_to_pointer |
| `skills/ai-hedge-fund-btst/使用说明.md` | 5,732 | 166 | skill_duplicate | not_loaded | delete |
| `skills/ai-hedge-fund-btst/references/artifact-reading.md` | 5,489 | 91 | skill_reference | on_trigger | ablate_then_trim |
| `.github/copilot-instructions.md` | 5,225 | 69 | root_instruction | auto_loaded_by_copilot | dedupe_into_agents_md |
| `CLAUDE.md` | 5,091 | 106 | root_instruction | auto_loaded_by_claude_code | dedupe_into_agents_md |
| `skills/stock-top8/references/trigger-examples.md` | 4,629 | 85 | skill_reference | on_trigger | delete |
| `app/frontend/AGENTS.md` | 4,556 | 87 | sub_instruction | on_demand | shrink_to_pointer |
| `.github/prompts/plan-dualTargetSystemDocumentationRefresh.prompt.md` | 4,513 | 111 | historical_prompt | not_loaded | delete |
| `skills/ai-hedge-fund-btst/references/final-response-template.md` | 3,704 | 87 | skill_reference | on_trigger | ablate_then_trim |
| `app/backend/AGENTS.md` | 3,436 | 62 | sub_instruction | on_demand | shrink_to_pointer |
| `.github/agents/btst-optmizer.agent.md` | 2,020 | 8 | persona_prompt | on_demand | delete |
| `src/backtesting/AGENTS.md` | 1,834 | 39 | sub_instruction | on_demand | delete_or_pointer |
| `skills/ai-hedge-fund-btst/references/trigger-examples.md` | 1,293 | 31 | skill_reference | on_trigger | delete |

## Tier 2/3 最大文件（默认不进入上下文）

| 文件 | 字节 | 角色 | 处置 |
|---|---:|---|---|
| `docs/cn/product/feature-proposals.md` | 239,074 | human_doc | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15pct-factor-mining-method-2026-05-22.md` | 145,203 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-07-19-evidence-gated-growth-kernel-design.md` | 114,813 | authority_spec | keep_authority_not_in_context |
| `docs/old-zh-cn/product/arch/arch_optimize_implementation.md` | 109,738 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level4-expert-design/03-extensions.md` | 84,120 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-08-10-btst-regime-forward-paired-shadow-trial.md` | 81,711 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/07-deployment.md` | 81,100 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/changelog/r20-audit-history.md` | 77,616 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/product/institutional_multi_strategy_framework_v1.3.md` | 72,367 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/institutional_multi_strategy_framework_v1.4.md` | 72,082 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-report-terminology-guide.md` | 70,628 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/feature-proposals.md` | 69,759 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-07-convexity-phase0a-setup1-validation.md` | 68,633 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/02-backtesting-deep.md` | 68,159 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level4-expert-design/01-architecture-improved.md` | 67,571 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level4-expert-design/02-state-graph.md` | 65,363 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/institutional_multi_strategy_framework_v1.2.1.md` | 62,964 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-09-auto-feature-store-zero-network-io.md` | 60,265 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/05-advanced-risk.md` | 57,319 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-29-btst-decision-system-upgrade.md` | 56,444 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/optimize0330/README.md` | 53,057 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-15-readiness-v2-hardening.md` | 52,701 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/03-performance-improved.md` | 52,092 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/06-data-sources.md` | 51,595 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level2-core-concepts/03-workflow-improved.md` | 50,970 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level2-core-concepts/08-llm-integration.md` | 50,968 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-26-btst-early-runner-mvp.md` | 50,919 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/product/auth_design.md` | 50,879 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/04-troubleshooting.md` | 50,477 | legacy_archive | archive_or_delete_candidate |
| `docs/data_quality_improvement_plan.md` | 50,369 | architecture_doc | historical_record_prune_candidate |
| `docs/prompt/short_study/btst_early_runner_discovery_v4_20260526.md` | 48,282 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-21-active-baseline-bridge.md` | 47,904 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/layer-b-rule-variant-validation-20260312.md` | 45,283 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/ab-walk-forward-runtime-analysis-20260308.md` | 45,263 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-14-auto-daily-readiness-separation.md` | 45,233 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-07-07-convexity-setups-offensive-alpha-design.md` | 42,917 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/product/arch/dual_target_system/dual_target_real_run_review_20260326.md` | 42,359 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-execution-governance-unblock-2026-05-24.md` | 41,931 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/level4-expert-design/05-agent-design-patterns.md` | 41,055 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level4-expert-design/06-decision-engine.md` | 39,876 | legacy_archive | archive_or_delete_candidate |

完整文件清单与逐块理由见 `inventory.json` / `statements.csv`。
