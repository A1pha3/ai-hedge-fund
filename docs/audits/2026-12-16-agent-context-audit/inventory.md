# 智能体面向非结构化文本盘点（2026-12-16）

原始指令快照：`main@77a2a737`（AGENTS.md 单文件 1,206,231 B）。全部逐块分类见 `statements.csv` / `inventory.json`。

## 汇总

| 层级 | 文件数 | 字节 | 载入方式 |
|---|---:|---:|---|
| Tier 1 指令/技能（会被注入或按触发读取） | 22 | 1,396,827 | 自动/按需 |
| Tier 2 被引用架构/规格/运行手册 | 163 | 2,660,397 | 默认不载入，仅在指路径时读 |
| Tier 3 归档/人类/研究文档 | 313 | 4,876,884 | 不载入 |

## 陈述分类（按字节）

| 类别 | 块数 | 字节 | 处理 |
|---|---:|---:|---|
| `duplicate_code_or_type` | 863 | 7,945,091 | 删除（代码/类型/git 历史已有） |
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
| `planInstitutionalMultiStrategyFramework.prompt.md` | 7,441 | 259 | historical_prompt | not_loaded | delete |
| `plan.md` | 6,892 | 142 | historical_plan | not_loaded | delete |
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

## Tier 2/3 完整文件清单（默认不进入上下文）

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
| `docs/old-zh-cn/level4-expert-design/07-data-flow-architecture.md` | 39,492 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-06-25-regime-gating-r5f-phase0-diagnosis.md` | 39,284 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/references/terminology.md` | 38,520 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level1-getting-started/03-cli-basics.md` | 38,482 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/03-layer-b-complete-beginner-guide.md` | 38,077 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/short_study/btst_early_runner_discovery_v3_20260525.md` | 38,039 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/level2-core-concepts/06-portfolio-optimization.md` | 36,342 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-10-system-robustness-priority-loop.md` | 35,709 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/pipeline-funnel-scan-202602-window-20260312.md` | 35,053 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-21-momentum-rollout-recheck.md` | 34,796 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-stock-selection-manual.md` | 34,516 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-06-25-multi-horizon-diagnosis.md` | 34,440 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/level1-getting-started/01-installation.md` | 34,208 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level2-core-concepts/05-risk-management.md` | 32,928 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level2-core-concepts/04-data-management.md` | 32,645 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/29-btst-factor-optimization-90-rounds-retrospective.md` | 32,129 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/arch_optimize.md` | 30,538 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-21-trend-continuation-activation-delta-governance.md` | 30,372 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/optimize0415/glm5.1-analyze-0415.md` | 30,074 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level2-core-concepts/07-backtesting.md` | 29,236 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/arch_replay_artifacts_workspace_redesign.md` | 28,960 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-07-14-auto-daily-readiness-separation-design.md` | 28,652 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/level1-getting-started/02-first-run.md` | 27,944 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/features/optimizations.md` | 27,411 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-08-09-btst-regime-gate-forward-paired-shadow-trial-design.md` | 26,582 | authority_spec | historical_record_prune_candidate |
| `docs/cn/product/changelog/v2.1.8-onwards.md` | 26,540 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/13-btst-command-cookbook.md` | 26,365 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-22-btst-boundary-without-explainability-quarantine.md` | 26,078 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-22-btst-boundary-upstream-contract-repair.md` | 25,842 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/product/archive/institutional_multi_strategy_framework_v1.0.md` | 25,752 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-21-momentum-rerun-rollout-check.md` | 25,698 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-13-daily-action-ledger-execution.md` | 24,981 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-28-btst-rollout-report-integration.md` | 24,881 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/26-layer-b-parameter-tuning-playbook.md` | 24,872 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/short_study/btst_early_runner_discovery_v2_20260525.md` | 24,869 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/optimize0415/gpt-5.4-analyze-0415.md` | 24,543 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/optimize0330/03-0330-btst-tradeable-opportunity-pool-plan.md` | 24,489 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-21-momentum-cross-window-stability-retune.md` | 24,378 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/07-fundamental-factor-professional-guide.md` | 24,344 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-06-02-btst-payoff-first-review-lane-v1.md` | 24,063 | decision_or_plan | historical_record_prune_candidate |
| `docs/plans/2026-06-03-btst-doc-decision-system-improvement-plan.md` | 23,725 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-06-btst-candidate-pool-frontier.md` | 23,596 | decision_or_plan | historical_record_prune_candidate |
| `docs/cn/product/changelog/v2.1.0-v2.1.7.md` | 23,588 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-21-momentum-threshold-governance.md` | 22,886 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/references/quick-reference.md` | 22,734 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-payoff-first-selected-rerank-runner-recall-2026-05-28.md` | 22,565 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/01-btst-complete-guide.md` | 22,490 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/dual_target_system/arch_dual_target_selection_system.md` | 22,227 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/analyst-batch-barrier-optimization-options-20260311.md` | 22,162 | legacy_archive | archive_or_delete_candidate |
| `docs/bugs/2026-06-05-alpha-beta-gamma-backlog.md` | 21,840 | decision_or_plan | historical_record_prune_candidate |
| `docs/prompt/often/alpha_loop.md` | 21,275 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-16-btst-runtime-activation-admission-rollout.md` | 20,779 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/16-layer-c-complete-beginner-guide.md` | 20,775 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-04-29-btst-event-catalyst-implementation.md` | 20,683 | decision_or_plan | historical_record_prune_candidate |
| `docs/cn/02-user-manual/cli-reference.md` | 20,508 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-21-momentum-rollout-blocker-triage.md` | 20,496 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-06-02-btst-single-date-output-dirs.md` | 20,222 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-07-12-auto-daily-action-adversarial-audit-design.md` | 20,216 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-13-auto-data-integrity.md` | 20,215 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-boundary-snapshot-attachment-contract-repair.md` | 20,087 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-26-btst-early-runner-gap-closure.md` | 20,026 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-missing-core-features-noise-compression.md` | 19,874 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-13-btst-optimized-profile-autoselect.md` | 19,855 | decision_or_plan | historical_record_prune_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-corridor-prior-pipeline-2026-05-24.md` | 19,669 | research_prompt | archive_or_delete_candidate |
| `docs/runbooks/v3-btst-regime-forward-trial.md` | 19,635 | runbook | keep_authority_not_in_context |
| `docs/superpowers/plans/2026-07-19-growth-kernel-01-contracts-policy-trust.md` | 19,554 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-08-08-plan08-broker-runtime-fence-wiring.md` | 19,480 | decision_or_plan | historical_record_prune_candidate |
| `docs/cn/maunal/user-manual.md` | 19,446 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-boundary-contract-inspection.md` | 19,366 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-09-btst-next-three.md` | 19,108 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-04-27-btst-formal-truth-next-cycle.md` | 19,011 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-near-trend-threshold-recovery.md` | 18,878 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/test/btst-comprehensive-test-plan.md` | 18,785 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-round1-unclassified-split.md` | 18,768 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-18-btst-win-rate-first-runtime-adoption.md` | 18,563 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-08-17-theme-momentum-research.md` | 18,536 | decision_or_plan | historical_record_prune_candidate |
| `docs/runbooks/v3-trial-launch.md` | 18,306 | runbook | keep_authority_not_in_context |
| `docs/old-zh-cn/references/faq.md` | 18,258 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-07-09-auto-feature-store-zero-network-io-design.md` | 18,084 | authority_spec | historical_record_prune_candidate |
| `docs/cn/04-design/btst-breakout-design.md` | 17,877 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/level2-core-concepts/01-agents-overview.md` | 17,860 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/02-btst-tuning-playbook.md` | 17,824 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-boundary-source-contract-repair.md` | 17,811 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/product/arch/dual_target_system/dual_target_implementation_plan.md` | 17,524 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-boundary-contract-fill-path.md` | 17,381 | decision_or_plan | historical_record_prune_candidate |
| `docs/cn/product/features/MATRIX.md` | 17,156 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-13-exit-shadow-research.md` | 17,127 | decision_or_plan | historical_record_prune_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-boundary-contract-noise-cleanup-2026-05-28.md` | 17,114 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/09-profitability-subfactor-professional-guide.md` | 17,073 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level1-getting-started/04-web-interface.md` | 16,994 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/minimax-volcengine-load-sharing-evidence-20260321.md` | 16,899 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-25-btst-legacy-upstream-shadow-fallback.md` | 16,615 | decision_or_plan | historical_record_prune_candidate |
| `docs/runbooks/daily-action-ops.md` | 16,614 | runbook | keep_authority_not_in_context |
| `docs/old-zh-cn/level3-advanced-analysis/03-performance.md` | 16,580 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-newcomer-training-guide.md` | 16,501 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-22-btst-5d15-boundary-missing-six-core-keys.md` | 16,426 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/default-workflow-rolling-scheduler-design-20260312.md` | 16,207 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level4-expert-design/01-architecture.md` | 16,116 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/optimize0330/02-0330-march-btst-minimal-backtest-plan.md` | 15,878 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/28-paper-trading-tday-t1-timing-guide.md` | 15,819 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-06-btst-admission-edge-recovery.md` | 15,775 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-19-growth-kernel-roadmap.md` | 15,634 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/optimize0330/01-0330-research-execution-checklist.md` | 15,564 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-08-17-theme-momentum-setup-design.md` | 15,523 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-19-growth-kernel-03-evidence-stat-governance.md` | 15,482 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-06-01-btst-gate-propagation-state-machine.md` | 15,422 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/product/arch/pre_layer_short_trade_score_frontier_priority_summary_20260329.md` | 15,361 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/longer-window-validation-plan-20260318.md` | 15,285 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-25-btst-upstream-repeat-saturation-guard.md` | 15,063 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-16-btst-watchlist-filter-diagnostics-selected-only-shrink.md` | 14,962 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-29-btst-decision-system-upgrade-design.md` | 14,621 | authority_spec | historical_record_prune_candidate |
| `docs/prompt/short_study/btst_early_trend_discovery_plan_20260525.md` | 14,619 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/17-factors-overview-home.md` | 14,614 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-09-btst-ignition-staged-calibration.md` | 14,506 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-feedback-labeling-handbook.md` | 14,398 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/validation-scoreboard-20260318.md` | 14,340 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-16-btst-structural-promotion-guardrail.md` | 14,233 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-06-01-btst-gate-propagation-state-machine-design.md` | 14,067 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-19-growth-kernel-06-migration-shadow-canary.md` | 13,998 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-15-btst-trend-continuation-strength-v2.md` | 13,915 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-06-02-btst-regime-gate-gap-overlay-v1.md` | 13,682 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-19-growth-kernel-04-kernel-proxy-execution.md` | 13,651 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-19-growth-kernel-05-services-cli-reporting.md` | 13,552 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/level2-core-concepts/02-investment-styles.md` | 13,528 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/selection-gate-minimal-experiment-plan-20260323.md` | 13,523 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/01-agent-development.md` | 13,476 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-19-growth-kernel-07-broker-gateway.md` | 13,471 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/level2-core-concepts/03-workflow.md` | 13,306 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/03-architecture/daily-action-system.md` | 13,269 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-17-btst-winrate-first-medium-route.md` | 13,241 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/06-layer-b-source-code-walkthrough.md` | 13,226 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/research/ux-best-practices-2025-2026.md` | 13,187 | human_doc | archive_or_delete_candidate |
| `docs/prompt/generate_file/btst-weak-structure-candidate-entry-shadow-rollout-2026-05-20.md` | 13,135 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-19-growth-kernel-02-sealed-capital-ledger.md` | 13,108 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/07-btst-factor-metric-dictionary.md` | 12,978 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/architecture/data-layer.md` | 12,912 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/test/btst-comprehensive-test-execution-20260406.md` | 12,782 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-06-25-multi-horizon-diagnosis-design.md` | 12,728 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-06-22-btst-skill-redesign.md` | 12,726 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/exercises/README.md` | 12,691 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-16-btst-runtime-activation-admission-rollout-design.md` | 12,676 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-14-daily-action-operator-summary.md` | 12,636 | decision_or_plan | historical_record_prune_candidate |
| `docs/plans/2026-05-27-early-runner-adoption-plan.md` | 12,587 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-window-20260326-20260402-issue-log.md` | 12,564 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/08-btst-current-window-case-studies.md` | 12,450 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/level3-advanced-analysis/IMPROVEMENT_REPORT.md` | 12,441 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/llm-routing-and-minimax-config-20260319.md` | 12,347 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-06-25-regime-gating-r5f-design.md` | 12,175 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-weekly-review-workflow.md` | 12,102 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/dual_target_system/dual_target_data_contract_and_artifact_schema.md` | 11,985 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/changelog/completed-roadmap-phases.md` | 11,938 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-07-08-daily-action-data-alignment.md` | 11,931 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-onboarding-readiness-scorecard.md` | 11,711 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/research/composite-score-reweighting-decision-pack.md` | 11,689 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/layer-b-minimal-rule-change-proposal-20260312.md` | 11,670 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-22-btst-boundary-upstream-contract-repair-design.md` | 11,634 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/01-aggregation-semantics-and-factor-traps.md` | 11,597 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-24-upstream-shadow-unknown-prior-coverage-audit-design.md` | 11,597 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/execution-score-floor-review-20260324.md` | 11,589 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-window-20260326-20260402-summary.md` | 11,436 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-13-btst-20pct-runner-design.md` | 11,365 | authority_spec | historical_record_prune_candidate |
| `docs/plans/2026-05-27-early-runner-scheme-a-operations.md` | 11,322 | decision_or_plan | historical_record_prune_candidate |
| `docs/winrate_payoff_optimization_charter.md` | 11,262 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-21-trend-continuation-activation-delta-governance-design.md` | 11,184 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-boundary-snapshot-attachment-contract-repair-design.md` | 11,180 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-10-system-robustness-priority-loop-design.md` | 11,071 | authority_spec | historical_record_prune_candidate |
| `docs/cn/04-design/paper-trading-design.md` | 10,974 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-06-btst-admission-edge-validation.md` | 10,912 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-24-upstream-shadow-fnfp-dossier-design.md` | 10,901 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/research-conclusion-to-optimization-backlog-handbook.md` | 10,814 | legacy_archive | archive_or_delete_candidate |
| `docs/runbooks/v3-shadow-services.md` | 10,714 | runbook | keep_authority_not_in_context |
| `docs/cn/02-user-manual/troubleshooting.md` | 10,688 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-21-momentum-rollout-blocker-triage-design.md` | 10,674 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-04-29-btst-event-catalyst-design.md` | 10,670 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-17-btst-winrate-first-medium-route-design.md` | 10,583 | authority_spec | historical_record_prune_candidate |
| `docs/cn/product/research/model-scoring-investigation-packet.md` | 10,566 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-21-momentum-cross-window-stability-retune-design.md` | 10,471 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/15-btst-onboarding-readiness-scorecard.md` | 10,439 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/24-execution-bridge-professional-guide.md` | 10,417 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-acceptance-plan.md` | 10,380 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-06-btst-admission-edge-recovery-design.md` | 10,231 | authority_spec | historical_record_prune_candidate |
| `docs/cn/04-design/risk-framework.md` | 10,190 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-09-btst-next-three-design.md` | 10,123 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-08-08-plan08-broker-runtime-fence-wiring-design.md` | 10,118 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/historical-edge-sample-library-expansion-20260318.md` | 10,027 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/300724-lifecycle-review-20260318.md` | 10,024 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-07-15-readiness-v2-hardening-design.md` | 10,014 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-06-22-btst-system-hardening.md` | 9,962 | decision_or_plan | historical_record_prune_candidate |
| `docs/cn/04-design/factor-scoring-design.md` | 9,960 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-04-27-btst-formal-truth-next-cycle-design.md` | 9,807 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/data-cache-reuse-manual.md` | 9,799 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-08-11-two-layer-factor-vocabulary-unification-design.md` | 9,770 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-22-btst-boundary-without-explainability-quarantine-design.md` | 9,703 | authority_spec | historical_record_prune_candidate |
| `docs/cn/product/features/cli-reference.md` | 9,701 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-boundary-source-contract-repair-design.md` | 9,699 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/system/06-btst-visibility-gap-replay-comparison.md` | 9,599 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-21-momentum-threshold-governance-design.md` | 9,567 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/14-btst-newcomer-30-minute-guide.md` | 9,553 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-missing-core-features-noise-compression-design.md` | 9,530 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-21-momentum-rollout-recheck-design.md` | 9,495 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-round1-unclassified-split-design.md` | 9,493 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/reentry-quality-review-20260318.md` | 9,486 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/01-introduction/design-philosophy.md` | 9,398 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/level4-expert-design/04-contributing.md` | 9,391 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-boundary-missing-six-core-keys-design.md` | 9,320 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/optimize0415/gpt-5.4-review-glm5.1-0415.md` | 9,276 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-boundary-contract-fill-path-design.md` | 9,262 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/system-work-roadmap-20260318.md` | 9,187 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-window-20260326-20260402-observations.md` | 9,147 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-06-btst-admission-edge-validation-design.md` | 9,078 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/single-provider-session-probe-20260320.md` | 9,058 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/maunal/glossary.md` | 9,032 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-06-btst-candidate-pool-frontier-design.md` | 9,031 | authority_spec | historical_record_prune_candidate |
| `docs/cn/product/research/industry-2025-2026.md` | 9,015 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/17-btst-sample-workbook.md` | 9,013 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-evidence-inventory-20260318.md` | 9,012 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/02-user-manual/glossary.md` | 9,003 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-artifact-index-20260318.md` | 8,984 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-boundary-contract-inspection-design.md` | 8,976 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/suppress-mechanism-taxonomy-20260318.md` | 8,958 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-date-coverage-matrix-20260318.md` | 8,950 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/llm-routing-observability-usage-guide-20260321.md` | 8,940 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/single-provider-ark-volcengine-matrix-20260320.md` | 8,930 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-21-active-baseline-bridge-design.md` | 8,883 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/15-fundamental-subfactor-joint-review-manual.md` | 8,882 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/04-design/kelly-position-sizing.md` | 8,871 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-28-btst-5d15-runner-payoff-realignment-design.md` | 8,801 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-09-btst-ignition-staged-calibration-design.md` | 8,784 | authority_spec | historical_record_prune_candidate |
| `docs/runbooks/v3-broker-gateway.md` | 8,675 | runbook | keep_authority_not_in_context |
| `docs/old-zh-cn/factors/BTST/16-btst-trainer-handbook.md` | 8,625 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/04-design/principles.md` | 8,591 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-28-btst-layer-c-governed-rollout-design.md` | 8,578 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/10-growth-subfactor-professional-guide.md` | 8,561 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-22-btst-5d15-near-trend-threshold-recovery-design.md` | 8,552 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/22-layer-b-c-joint-review-manual.md` | 8,542 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/03-architecture/three-layer-pipeline.md` | 8,429 | human_doc | archive_or_delete_candidate |
| `docs/cn/03-architecture/data-layer.md` | 8,346 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-06-22-layer-a-market-context-builder.md` | 8,341 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-case-study-20260311-300724.md` | 8,178 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/dual_target_system/short_trade_target_rule_spec.md` | 8,162 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/09-btst-variant-acceptance-checklist.md` | 8,133 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-05-13-btst-optimized-profile-publisher.md` | 8,125 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/23-factors-task-navigation.md` | 8,122 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-21-momentum-rerun-rollout-check-design.md` | 8,109 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-28-btst-rollout-report-integration-design.md` | 8,027 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/replay-summary-template-20260318.md` | 8,000 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-window-20260326-20260402.md` | 7,974 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-13-btst-optimized-profile-autoselect-design.md` | 7,937 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/system/01-core-backend.md` | 7,927 | legacy_archive | archive_or_delete_candidate |
| `docs/plans/2026-06-26-ns9-qfq-drain-design.md` | 7,910 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/10-btst-artifact-reading-manual.md` | 7,909 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/06-btst-troubleshooting-playbook.md` | 7,865 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-observation-sheet.md` | 7,860 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/dual_target_system/short_trade_target_metrics_and_validation.md` | 7,817 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/capital-deployment-concentration-20260318.md` | 7,789 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/03-architecture/overview.md` | 7,734 | human_doc | archive_or_delete_candidate |
| `docs/cn/02-user-manual/interpreting-reports.md` | 7,684 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/12-growth-valuation-subfactor-professional-guide.md` | 7,676 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/14-fundamental-topic-reading-path.md` | 7,675 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-06-02-btst-single-date-output-dir-design.md` | 7,555 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/paper-trading-agent-conflict-diagnosis-20260318.md` | 7,539 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/03-architecture/llm-system.md` | 7,416 | human_doc | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-layer-c-watchlist-tradeable-block-2026-06-02.md` | 7,370 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/05-btst-ai-optimization-runbook.md` | 7,341 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/02-user-manual/daily-workflow.md` | 7,282 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/11-financial-health-subfactor-professional-guide.md` | 7,247 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/04-design/candidate-pool-design.md` | 7,221 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-18-btst-win-rate-first-runtime-adoption-design.md` | 7,182 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/product/archive/stock_selection_mvp_design_v0.md` | 7,155 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/13-industry-pe-subfactor-professional-guide.md` | 7,094 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/18-fundamental-faq.md` | 6,993 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/stock_selection_mvp_design.md` | 6,993 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-06-02-btst-regime-gate-v1-design.md` | 6,981 | authority_spec | historical_record_prune_candidate |
| `docs/cn/product/research/round6-product-analysis.md` | 6,960 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-window-20260326-20260402-day1-checklist.md` | 6,922 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/single-provider-session-extended-window-stability-20260320.md` | 6,871 | legacy_archive | archive_or_delete_candidate |
| `docs/plans/2026-04-19-backtesting-engine-refactor.md` | 6,830 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/603993-mechanism-supplement-20260318.md` | 6,668 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/plans/2026-08-12-adversarial-review-remediation.md` | 6,665 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/BTST/18-btst-workbook-quick-review-card.md` | 6,510 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/m2-5-vs-m2-7-bridge-summary-20260319.md` | 6,495 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/300065-mechanism-supplement-20260318.md` | 6,441 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/11-btst-optimization-decision-tree.md` | 6,404 | legacy_archive | archive_or_delete_candidate |
| `docs/runbooks/autodev-runtime-upgrade.md` | 6,328 | runbook | keep_authority_not_in_context |
| `docs/old-zh-cn/factors/BTST/optimize0422/README.md` | 6,241 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-16-btst-structural-promotion-guardrail-design.md` | 6,221 | authority_spec | historical_record_prune_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-catalyst-close-strength-confirmation-boundary-2026-05-23.md` | 6,206 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-duty-cheatsheet.md` | 6,204 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/often/beta_loop.md` | 6,176 | research_prompt | archive_or_delete_candidate |
| `docs/prompt/generate_file/btst-trend-continuation-governed-rollout-2026-05-20.md` | 6,067 | research_prompt | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-layer-c-formal-precision-rollout-2026-05-28.md` | 6,065 | research_prompt | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-upstream-shadow-profitability-extension-gate-2026-05-25.md` | 6,063 | research_prompt | archive_or_delete_candidate |
| `docs/cn/product/research/r20-31-next-phase-analysis.md` | 6,055 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/paper-trading-reentry-validation-20260317.md` | 6,009 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/03-btst-one-page-cheatsheet.md` | 5,945 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/edge-sample-benchmark-20260318.md` | 5,894 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/12-btst-five-minute-brief.md` | 5,884 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/04-btst-experiment-template.md` | 5,879 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/QUICKSTART.md` | 5,814 | human_doc | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-regime-gap-overlay-2026-06-02.md` | 5,794 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-refresh-run-log-20260318.md` | 5,744 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-13-evidence-store-schema-v2.md` | 5,722 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/paper-trading-candidate-suppression-20260317.md` | 5,709 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-16-btst-watchlist-filter-diagnostics-selected-only-shrink-design.md` | 5,708 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/05-layer-b-one-page-cheatsheet.md` | 5,676 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-06-02-btst-payoff-first-lane-v1-design.md` | 5,634 | authority_spec | historical_record_prune_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-trend-gate-dedup-oos-sample-expansion-2026-05-23.md` | 5,631 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/system/02-web-backend.md` | 5,575 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/aapl-analysis.md` | 5,564 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-07-08-daily-action-data-alignment-design.md` | 5,512 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/nvda-analysis.md` | 5,511 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/msft-analysis.md` | 5,509 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/w2_minimax_m2_7_live_frozen_contaminated_probe_20260319.md` | 5,499 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/w2_minimax_m2_7_branch_decision_gate_20260320.md` | 5,484 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-upstream-shadow-low-trend-proof-gate-2026-05-25.md` | 5,410 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/system/04-infra-config.md` | 5,398 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/paper-trading-edge-candidate-list-20260318.md` | 5,342 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-15-btst-trend-continuation-strength-v2-design.md` | 5,271 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/688498-mechanism-supplement-20260318.md` | 5,262 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/27-layer-b-parameter-tuning-one-page-cheatsheet.md` | 5,250 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-followup-scan-20260318.md` | 5,241 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/single-provider-session-validation-plan-20260320.md` | 5,196 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/08-fundamental-factor-one-page-cheatsheet.md` | 5,194 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-08-12-strategy-unbiased-audit-deweights.md` | 5,163 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-summary-template.md` | 5,131 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/02-layer-b-quick-read-for-non-developers.md` | 5,111 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-relief-alpha-quality-gate-2026-05-24.md` | 5,084 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/layer_c_bearish_conflict_release_queue_summary_20260329.md` | 4,974 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/autodev-contract.md` | 4,934 | human_doc | archive_or_delete_candidate |
| `docs/cn/01-introduction/positioning.md` | 4,890 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-23-btst-trend-gate-confirmation-mining-design.md` | 4,887 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-06-07-p0-1-batch-data-fetcher-design.md` | 4,861 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-07-13-task5-recovery-hardening.md` | 4,851 | decision_or_plan | historical_record_prune_candidate |
| `docs/cn/01-introduction/overview.md` | 4,803 | human_doc | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-07-14-daily-action-operator-summary-design.md` | 4,799 | authority_spec | historical_record_prune_candidate |
| `docs/cn/02-user-manual/installation.md` | 4,777 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/btst_recurring_shadow_split_summary_20260401.md` | 4,751 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/21-layer-c-faq.md` | 4,749 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/short_trade_layer_b_split_decision_summary_20260329.md` | 4,743 | legacy_archive | archive_or_delete_candidate |
| `docs/decisions/decision_log_v1.md` | 4,737 | decision_or_plan | keep_authority_not_in_context |
| `docs/old-zh-cn/analysis/historical-edge-new-candidate-triage-checklist-20260318.md` | 4,734 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/system/03-frontend.md` | 4,715 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/pre_layer_short_trade_boundary_coverage_expansion_summary_20260329.md` | 4,695 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-05-13-btst-optimized-profile-publisher-design.md` | 4,682 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/factors/20-layer-c-topic-reading-path.md` | 4,634 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-stock-selection-quickstart.md` | 4,542 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/analysts-overview.md` | 4,491 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/system/05-remediation-roadmap.md` | 4,462 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/w1_minimax_m2_7_live_frozen_validation_20260319.md` | 4,449 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/02-user-manual/getting-started.md` | 4,445 | human_doc | archive_or_delete_candidate |
| `docs/runbooks/v3-governance-identity.md` | 4,401 | runbook | keep_authority_not_in_context |
| `docs/old-zh-cn/analysis/historical-edge-candidate-closure-summary-20260318.md` | 4,383 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/often/btst_daily_report.md` | 4,360 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/BTST/README.md` | 4,349 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-10-policy-v2-shadow-decision-v3.md` | 4,339 | decision_or_plan | historical_record_prune_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-boundary-contract-fill-path-2026-05-22.md` | 4,322 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/19-layer-c-one-page-cheatsheet.md` | 4,289 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/layer-b-p1-pr-summary-20260316.md` | 4,244 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/w2_minimax_m2_7_clean_strict_route_validation_20260320.md` | 4,166 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/layer-b-long-trend-default-on-validation-20260327.md` | 4,042 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-minimal-acceptance-reading-list-20260318.md` | 3,986 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-overview-home-20260318.md` | 3,982 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/specs/2026-08-11-trend-strategy-deweight-design.md` | 3,962 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-05-20-btst-trend-continuation-governed-rollout-design.md` | 3,957 | authority_spec | historical_record_prune_candidate |
| `docs/old-zh-cn/product/arch/pre_layer_short_trade_catalyst_floor_zero_partial_live_summary_20260329.md` | 3,938 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/generate_file/win-rate-first-rollout-governance-2026-05-17.md` | 3,759 | research_prompt | archive_or_delete_candidate |
| `docs/runbooks/v3-migration-and-canary.md` | 3,722 | runbook | keep_authority_not_in_context |
| `docs/old-zh-cn/analysis/portfolio-decision.md` | 3,719 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-boundary-missing-six-core-keys-2026-05-22.md` | 3,674 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-mechanism-samples-reading-list-20260318.md` | 3,667 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/pre_layer_short_trade_boundary_score_fail_frontier_summary_20260329.md` | 3,641 | legacy_archive | archive_or_delete_candidate |
| `docs/decisions/decision-pack-conditional-order-verdict-gate.md` | 3,558 | decision_or_plan | keep_authority_not_in_context |
| `docs/old-zh-cn/analysis/pipeline-funnel-observability-20260312.md` | 3,551 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/reasoning/peter-lynch.md` | 3,536 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/pre_layer_short_trade_candidate_outcome_summary_20260329.md` | 3,526 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/manual/replay-artifacts-trial-issue-log-template.md` | 3,520 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/factors/25-execution-bridge-one-page-cheatsheet.md` | 3,500 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/generate_file/btst-optimized-profile-manifest-stability-2026-05-18.md` | 3,452 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-refresh-protocol-20260318.md` | 3,444 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15pct-round1-candidate-pack-2026-05-22.md` | 3,398 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-handoff-note-20260318.md` | 3,293 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/features/core-pipeline.md` | 3,291 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/README.md` | 3,280 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/generate_file/win-rate-first-runtime-precision-2026-05-17.md` | 3,266 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/system/README.md` | 3,255 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/03-architecture/README.md` | 3,186 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-conflict-suppression-reading-list-20260318.md` | 3,185 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/reasoning/bill-ackman.md` | 3,131 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/historical-edge-triage-decision-tree-20260318.md` | 3,115 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/pre_layer_short_trade_catalyst_floor_zero_full_live_summary_20260329.md` | 3,097 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-missing-core-features-noise-compression-2026-05-22.md` | 3,095 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-13-shadow-capital-mutation-withdrawal.md` | 3,085 | decision_or_plan | historical_record_prune_candidate |
| `docs/superpowers/specs/2026-06-02-btst-gap-overlay-v1-design.md` | 3,015 | authority_spec | historical_record_prune_candidate |
| `docs/superpowers/plans/2026-05-23-btst-trend-gate-confirmation-mining.md` | 2,940 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/product/arch/arch_optimized_prompt.md` | 2,930 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/replay-artifact-api-20260318.md` | 2,908 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/reasoning/warren-buffett.md` | 2,878 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-13-shadow-economic-input-v4.md` | 2,796 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/layer-b-p1-short-templates-20260316.md` | 2,794 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/01-introduction/README.md` | 2,712 | human_doc | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15pct-unclassified-split-board-2026-05-22.md` | 2,701 | research_prompt | archive_or_delete_candidate |
| `docs/old-zh-cn/analysis/reasoning/README.md` | 2,647 | legacy_archive | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-boundary-contract-inspection-2026-05-22.md` | 2,632 | research_prompt | archive_or_delete_candidate |
| `docs/cn/02-user-manual/README.md` | 2,625 | human_doc | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-boundary-without-explainability-quarantine-2026-05-22.md` | 2,587 | research_prompt | archive_or_delete_candidate |
| `docs/cn/product/features/web-app.md` | 2,549 | human_doc | archive_or_delete_candidate |
| `docs/cn/04-design/README.md` | 2,460 | human_doc | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15pct-round1-research-spec-2026-05-21.md` | 2,448 | research_prompt | archive_or_delete_candidate |
| `docs/feature-flags.md` | 2,432 | architecture_doc | historical_record_prune_candidate |
| `docs/superpowers/migrations/2026-08-12-btst-runner-input-integrity.md` | 2,399 | decision_or_plan | historical_record_prune_candidate |
| `docs/prompt/find_actor_methord/btst-boundary-upstream-contract-repair-2026-05-22.md` | 2,367 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-12-btst-raw-candidate-payload-v1.md` | 2,357 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/w3_data_readiness_check_20260320.md` | 2,286 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/features/execution-system.md` | 2,200 | human_doc | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-near-trend-threshold-recovery-2026-05-22.md` | 2,192 | research_prompt | archive_or_delete_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-boundary-source-contract-repair-2026-05-22.md` | 2,115 | research_prompt | archive_or_delete_candidate |
| `docs/cn/product/features/agents.md` | 2,110 | human_doc | archive_or_delete_candidate |
| `docs/cn/product/features/data-infrastructure.md` | 2,075 | human_doc | archive_or_delete_candidate |
| `docs/prompt/generate_file/optimize_methord/btst-5d15-runner-payoff-realignment-2026-05-28.md` | 2,036 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-13-shadow-lot-origin-v2.md` | 1,957 | decision_or_plan | historical_record_prune_candidate |
| `docs/prompt/generate_file/btst-win-rate-first-governed-runtime-adoption-2026-05-18.md` | 1,956 | research_prompt | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-13-outcome-finalizer-publication-intent.md` | 1,850 | decision_or_plan | historical_record_prune_candidate |
| `docs/old-zh-cn/analysis/layer-b-p1-pr-description-20260316.md` | 1,831 | legacy_archive | archive_or_delete_candidate |
| `docs/superpowers/migrations/2026-08-13-shadow-arm-capital-checkpoint-v2.md` | 1,804 | decision_or_plan | historical_record_prune_candidate |
| `docs/prompt/find_actor_methord/btst-5d15-boundary-snapshot-attachment-contract-repair-2026-05-22.md` | 1,546 | research_prompt | archive_or_delete_candidate |
| `docs/cn/product/features/backtesting.md` | 1,450 | human_doc | archive_or_delete_candidate |
| `docs/cn/product/research/r20.6-roadmap-gap-analysis.md` | 1,431 | human_doc | archive_or_delete_candidate |
| `docs/cn/product/features/paper-trading.md` | 1,387 | human_doc | archive_or_delete_candidate |
| `docs/cn/maunal/often.md` | 1,364 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/strategy/often.md` | 1,341 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/features/llm-system.md` | 1,277 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/product/arch/dual_target_system/README.md` | 1,139 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/strategy/role.md` | 1,109 | legacy_archive | archive_or_delete_candidate |
| `docs/cn/product/features/cli-tools.md` | 1,009 | human_doc | archive_or_delete_candidate |
| `docs/old-zh-cn/product/auth_prompt.md` | 780 | legacy_archive | archive_or_delete_candidate |
| `docs/old-zh-cn/product/archive/institutional_multi_strategy_framework_v1.1.md` | 445 | legacy_archive | archive_or_delete_candidate |

逐块分类与理由见 `statements.csv` / `inventory.json`。
