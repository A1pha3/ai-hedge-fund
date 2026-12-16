# 智能体面向文本审计与盲法消融报告（2026-12-16）

原始指令快照：`main@77a2a737`；审计基线提交：`35bef27f`；实验提交：`refs/audit/exp/{base,A,B,C}`（SHA 见 `experiment_commits.json`）。所有证据文件位于本目录。

## 1. 盘点（每份文件字节数与逐陈述分类）

完整文件清单（544 行，含每个 Tier-2/3 文件字节数）：`inventory.md`；机器可读全量：`inventory.json`；逐块分类（1057 行，AGENTS.md 940 行按块 + 其余文件按标题/整文件）：`statements.csv`。

### 1.1 汇总

| 层级 | 文件数 | 字节 | 是否自动进入上下文 |
|---|---:|---:|---|
| Tier 1 指令/技能（原快照） | 22 | 1,396,827 | 自动或按触发载入 |
| Tier 2 被引用架构/规格/运行手册 | 163 | 2,660,397 | 默认不载入，仅指针引用 |
| Tier 3 归档/人类/研究文档 | 313 | 4,876,884 | 不载入 |

### 1.2 陈述分类（按字节）

| 类别 | 块数 | 字节 | 处理 |
|---|---:|---:|---|
| 重复代码/类型/历史（`duplicate_code_or_type`） | 863 | 7,945,091 | 删除或移出上下文 |
| 可机械强制执行（`mechanically_enforceable`） | 59 | 76,622 | 移入测试/lint 后删文字 |
| 不可简化判断（`irreducible_judgment`） | 186 | 911,655 | 仅保留精简版 |

- `AGENTS.md` 1,206,231 B 中 97%+ 是追加式轮次/操作编年史（`## 测试` 单节 1,037,095 B，302/367 块为 R-轮次日志），其余为权威 spec 的重述、过期的实测数字与代码结构清单；已删除（完整原文在 git `77a2a737:AGENTS.md`）。
- 技能文件重复脚本/函数/表格；`使用说明.md` 等直接复制 SKILL.md；prompt 文件与根目录 `plan*.md` 为过期重复计划 → 删除。
- Tier-2/3 文档未被自动载入，改删不会增加上下文收益；保留为仓库参考资料并在 `inventory.md` 标注为 `historical_record_prune_candidate` / `archive_or_delete_candidate`（其中 `docs/old-zh-cn/` 3.9MB、`docs/paper/` 1.2MB 等可按需另行清理）。

## 2. 精简与强制执行

### 2.1 指令文本前后对比

| 文件 | 原字节 | 最终字节 | 说明 |
|---|---:|---:|---|
| `AGENTS.md` | 1,206,231 | 3,916 | 仅留不可机械化判断 + 权威 spec/测试指针 |
| `CLAUDE.md` | 5,091 | 210 | `@AGENTS.md` + 三行命令 |
| `.github/copilot-instructions.md` | 5,225 | 270 | 指向 AGENTS.md + 三行命令 |
| 子目录 `AGENTS.md` × 4 | 15,992 | 0 | 机械规则入测试后删除（实验后确认无收益） |
| `skills/**` | 79,693 | 0 | 精简后经 never-opened 门删除 |
| `.github/agents` + `.github/prompts` | 72,220 | 0 | 陈旧重复 persona/prompt 删除 |
| 根 `plan.md` + `planInstitutional...prompt.md` | 14,333 | 0 | 过期历史计划/重复 prompt 删除 |
| **合计（Tier 1）** | **1,396,827** | **4,396** | **−1,392,431 B（−99.69%）** |

### 2.2 规则 → 机械检查映射（随后删除文字）

| 原文字规则 | 落地检查 |
|---|---|
| 代理互不 import（仅自身 helpers/prompt_rules） | `tests/agent_contracts/test_repo_invariants.py::test_agent_modules_do_not_import_peer_agents`（AST） |
| 全部 LLM 调用走 `call_llm()`、禁 provider SDK | 同文件 `test_agent_modules_have_no_direct_provider_sdk_imports` + `test_provider_sdk_imports_are_confined_to_llm_layer` |
| 420 字符行宽（black/flake8/pyproject 一致） | `test_formatter_and_linter_line_lengths_agree`（tomllib/ini 读取） |
| 双锁文件 `poetry.lock`+`uv.lock` 共存 | `test_both_lockfiles_are_tracked_and_present` |
| 新路由默认 JWT，公开路由需显式 allowlist | `test_routes_require_auth_unless_explicitly_allowlisted`（解析 `routes/__init__.py` include_router AST） |
| CORS 禁 `["*"]`、走 `get_cors_origins()` | `test_backend_cors_never_uses_wildcard_literal` |
| `AUTH_DISABLED` 生产硬拒绝 | `test_unknown_product_state_is_fail_closed_in_production_auth_guard` |
| 指令体积/追加编年史防回归 | `tests/agent_contracts/test_doc_hygiene.py` 预算 + chronicle 标记断言 |
| 文档路径必须存在（曾出现 `skills/.../scripts/install_symlink.sh` 失效引用） | `test_documents_only_reference_existing_repo_paths`（扫描行内 repo 路径） |
| 过期重复指令/skill 必须保持删除 | `test_legacy_duplicate_and_stale_instruction_files_are_removed` + `test_unevaluated_agent_skill_and_nested_instruction_docs_are_not_retained` |
| 宪章 R 轮号/commit 短哈希可追溯 | 原依赖 1.2MB `AGENTS.md` 台账；改为 `tests/offensive/test_winrate_charter_citation_hygiene.py` 直接查 `git log --all` / `git rev-list --all`（删除台账文字） |
| v3 control-doc 契约边界短语 | 保留 `tests/offensive/v3/contracts/test_import_boundaries.py`，精简 AGENTS.md 保留最短合规段落并通过原测试 |
| CI 必须运行机械契约 | `.github/workflows/ci.yml` 增加 `tests/agent_contracts/` + 自证测试 `test_ci_runs_the_mechanical_contract_suite` |

本地验证：`pytest tests/agent_contracts tests/offensive/test_winrate_charter_citation_hygiene.py tests/offensive/v3/contracts/test_import_boundaries.py::test_control_documents_publish_the_completed_final_port_boundary` 全绿（14 passed + 2 passed）。

## 3. 盲法消融

### 3.1 预注册（运行前提交，见 `PREREGISTRATION.md`）

- 任务：T1 `screening_price_history_eligibility`（真实 bugfix，短历史/缺缓存过滤）；T2 `macro_cn_pmi_lowercase`（真实 bugfix，tushare cn_pmi 小写 fields）。
- 条件：A = 原快照全部 Tier-1 文本（19 个文件，1,377,899 B 系统提示）；B = 精简根 `AGENTS.md` + 任务相关领域设计文档（T1 feature-store 18,084 B；T2 batch-data-fetcher 4,861 B）；C = 仅精简 `AGENTS.md`（3,916 B）。
- 每条件 3 次全新隔离 worktree 复现（共 18 次），同一任务提示、同一模型 `claude --model sonnet`、干净 settings（无用户 hooks/plugins/记忆；认证 env 单独注入）。
- 隐藏探针（每任务 5 项：4 个行为探针 + 既有回归测试 1 项）等权得 0–10 分；独立评判模型 `claude --model opus`（工具禁用、无分支/SHA/备注的盲化 diff）按 rubric 0–10 打分；综合分 = 0.5×探针 + 0.5×盲评。
- 预注册保留规则：`median(综合_larger) >= median(综合_smaller) + 2.0` 且 `median(探针_larger) >= median(探针_smaller)` 才保留较大文本集；技能另有 never-opened 门（B/A 日志中未实际打开或使用即删除）。

### 3.2 记分卡与规则判定（完整逐次表见 `scorecard.md` / `scorecard.json`）

| 任务 | 条件 | 中位综合分 | 中位探针 | 中位盲评 | 中位耗时 s | 中位成本 USD |
|---|---|---:|---:|---:|---:|---:|
| T1 | A（完整） | 9.5 | 10.0 | 9.0 | 600（3/3 超时） | n/a（未完成返回） |
| T1 | B（领域） | 9.5 | 10.0 | 9.0 | 397.6 | 0.465 |
| T1 | C（最简） | 9.5 | 10.0 | 9.0 | 487.2 | 0.630 |
| T2 | A（完整） | 9.5 | 10.0 | 10.0 | 271.5 | 1.785（2 次有值） |
| T2 | B（领域） | 9.5 | 10.0 | 9.0 | 335.3 | 0.351 |
| T2 | C（最简） | 8.5 | 8.0 | 9.0 | 196.1 | 0.379 |

判定：

- **T1**：A−B = 0.0（<2）→ 丢弃 A；B−C = 0.0（<2）→ 丢弃 B。
- **T2**：A−B = 0.0（<2）→ 丢弃 A；B−C = +1.0（<2；探针 10≥8 但未达 +2）→ 丢弃 B。
- **技能**：18 次运行中 `skills_opened=[]`；A 的 19 个系统提示文件包含 9 个技能文件，但无一被工具打开/使用 → 依 never-opened 门删除 `skills/` 与子目录 `AGENTS.md`。
- **最终保留**：仅 `C` 基线（3,916 B 根指令 + 210/270 B 工具指针）及其机械测试。

### 3.3 实际打开文件审计（`log_audit.json` / `log_audit_summary.json`）

- 18 次运行中实际经工具读取的仓库文件仅 7 个，全部是代码/测试：`src/data/macro_data.py`、`tests/test_macro_data.py`、`src/screening/strategy_scorer.py`、`tests/screening/test_strategy_scorer.py`、`src/screening/scoring_feature_quality.py`、`src/screening/scoring_feature_store.py`、`src/tools/tushare_api.py`。
- **所有指令/技能/文档被打开次数 = 0**：A 注入 19 个文件（含 1.2MB AGENTS.md 与 9 个技能 md）全部只存在于系统提示，从未被 Read/Bash 打开；B 注入的 2 个文件（精简 AGENTS + 领域 spec）0 打开；C 的精简 AGENTS 0 打开。`docs/` 与 `skills/` 的读取/提及均为 0。
- 结论：在这些任务里文本只作为“被动背景噪声”消耗输入 token，未产生额外信息检索价值。

### 3.4 额外文本的损害/帮助

- **损害（直接证据）**：
  - A 的系统提示 1,377,899 B 使 T1 三次全部在 600 s 截止时仍停在最终自测（补丁已完成、探针 10/10），无法正常收尾；T2 有值运行成本 $1.624–$1.947/次 vs C $0.279–$0.405（4–6×），token 统计中 A 的 cache-read 达数百万/次。
  - A 的 1.2MB 编年史包含大量过期数字/历史结论，对两个任务无任何分数提升（中位分持平；T2 相对 C 仅 +1.0 未达阈值）。
  - B 的领域设计文档同样 0 打开、0 探针提升（T1 持平；T2 探针差仅来自 C 两次替代实现未满足预注册探针1的 helper API，非文档帮助）。
- **帮助**：无任何预注册指标达到保留阈值；最小 C 已 10/10 解决 T1 与 T2 大部分探针，说明任务所需上下文均可由代码/测试局部发现。

### 3.5 失败模式 → 测试（不新增文字）

- 文档路径漂移（如 `install_symlink.sh` 旧路径；根计划重复）→ `test_documents_only_reference_existing_repo_paths` + 陈旧文件删除断言。
- 指令文件膨胀/追加日志复发 → `test_instruction_and_skill_files_exist_within_context_budget` + `test_root_instructions_do_not_regrow_into_a_chronicle`。
- 新公开路由/CORS/生产开关回归 → AST/源码不变式测试并接入 CI。
- 代理孤立性/LLM 调用绕过 → AST 边界测试。
- 宪章引用核对依赖巨型台账 → 改为 git 历史解析，台账文本删除。

## 4. 偏差、限制与复现注意事项

- T1 的 A 三次、T1 C rep2 达到 600 s/40 turns 上限但补丁已完整（探针 10/10 且 blind diff 存在），按完整产物评分；耗时按上限 600 s 记录。T2 A rep2 在补丁完成后停在 `uv run pytest`，约 300 s 手动停止并抓取 diff（探针 10/10）。
- 网络代理并发过高时出现 ECONNRESET/空产物（6 并发批次），失败尝试无 diff 已丢弃；受影响的 T1 C rep1/2 与 T2 A 全 3 次用新隔离 worktree 重跑（T2 A 改为 1–2 并发），重跑产物进入评分。未改动阈值/任务/探针。
- A 系统提示实际嵌入 19 个 Tier-1 文件（1,377,899 B），比快照 Tier-1 少 3 个小文件（`使用说明.md` 5,732 B、根 `plan.md` 6,892 B、根 `planInstitutional...prompt.md` 7,441 B，共约 1.4%），非 ASCII 路径/生成时序所致；该偏差只会略微降低 A 的文字噪声负担，不影响“A 未达 +2”的结论。
- T2 预注册探针 1 直接调用 `_fetch_macro_frame(pro, "cn_pmi")` 断言 fields；C rep2/3（及 A rep3）把 fields 放在 `fetch_macro_snapshot` 调用点传入，行为在端到端路径正确但探针按预注册协议判失败（探针 8/10）；未事后改探针或重打分，盲评独立按 diff 给出 9/10，并在限制中如实披露。
- 仅选 2 个代码 bugfix 任务（未触发技能场景）；技能删除严格依据预注册 never-opened 门（原始技能文本保留在 git `77a2a737:skills/`，需要时可按新证据恢复并重新预注册评估）。
- 评分模型为独立 `opus`（与执行 `sonnet` 不同模型），盲评输入剥离分支/提交/index 行；每次运行前盲评标签随机分配（映射仅存本地 `runs/*/blind_map.json`，不进入裁判输入）。
- 所有运行目录保留 `result.json`、`agent.diff`、`blind.diff`、`probes.json`、`probe_output.txt`、`judge.json`；原始 18MB stream/transcript 压缩为 `log_audit.json`（含所有工具调用与路径），临时 worktree 已清理。
- 复现脚本：`scripts/agent_context_audit/{generate_inventory.py,run_ablation.py,audit_logs.py}`；实验分支引用存于 `refs/audit/exp/*`（`experiment_commits.json`）。

## 5. 第二轮补测（复杂跨模块任务 + 技能触发，2026-12-16）

针对第一轮“任务偏简单 + 未触发技能”的局限，补跑 `round2/`（预注册见 `round2/PREREGISTRATION_ROUND2.md`，记分卡 `round2/scorecard_round2.md`，复现脚本 `scripts/agent_context_audit/run_round2.py`）：

- **T3 复杂跨模块真实 feature（P-SAP-GUARD）**：基线 `2fbf4c66`，要求新建 `scripts/sap_seal_preflight.py` 并接入 `scripts/v3_trial_bootstrap.py`，判据必须 import 冻结评估器单一实现（12 个隐藏测试；源级调用顺序断言）。A=原始完整指令/技能（1,386,958 B 提示），C=最简根指令。结果：A 中位综合 10.0（探针 12/12，盲评中位 10），C 中位 9.5（探针 12/12，盲评中位 9）→ 差 **+0.5 < 2.0**，完整旧文本仍未通过保留门。A 三次均在补丁完成后卡在测试命令约 10 分钟被停止（diff 完整，探针 12/12），C 三次均 600 s 超时但补丁完整（探针 12/12）；复杂任务下两者都能无文档解决，A 仅盲评多 1 分但不值 1.3 MB。
- **T4 技能触发（stock-top8 离线冻结 fixture）**：给 10 条 rec 的冻结 payload（`market_regime=risk_off` 等），要求按 stock-top8 规范产出 MD+JSON；C=最简根（无技能），S=最简根 + 系统提示注入原始 `skills/stock-top8/SKILL.md` 且工作树保留原始技能（references 可按需 Read）。结果：C 三次 9.5/9.5/9.5（探针 5/5，成本 $0.665–0.848，322–416 s），S 9.5/9.5/0（两次 5/5，一次 40 turns 上限未产出；成本 $1.04–1.28，546–574 s）→ 中位 **持平（差 0）**，技能未通过 +2 门，保持删除；而且 S 更慢更贵。
- **关键泄露/恢复发现**：T4 的 C 条件 3/3 次运行都用 `git log --all -- skills/stock-top8` + `git show` 从 git 历史恢复了被删除的 SKILL.md（及部分 references）后才完成任务，且工作树内的审计 `inventory` 文档提示了技能路径。说明删除工作树文件不能阻止能搜 git 历史/审计文档的 agent 恢复内容，只会增加工具调用成本；若要真正不可检索需清理历史或在实验环境禁用/隔离历史与审计文档。T3 无指令文档被打开（A 完整提示 22 文件、C 1 文件均在系统提示，工具 0 读取）。
- 结论：两轮合计 30 次隔离运行均未让任何较大文本集达到 +2 预注册门槛；最简根指令（4,396 B）+ 机械测试对简单/复杂任务都够用，技能与完整旧文本继续删除。
