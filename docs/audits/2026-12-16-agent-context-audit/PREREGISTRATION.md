# 预注册：智能体文本消融实验（2026-12-16）

本文件在任何复现实验运行之前写入并提交。实验目的：判断仓库中“剩余的判断性指令/技能/领域文档”是否真的值得占用智能体上下文窗口，按预先登记的规则决定保留或删除。

## 1. 基线快照与条件

- 原始指令快照：`main@77a2a737`（AGENTS.md = 1,206,231 B）。实验提交的代码完全一致（仅文本不同），且统一移除会因条件不同而误报失败的 `tests/agent_contracts/test_doc_hygiene.py`（该测试在最终仓库保留）。
- **A（完整当前指令/技能）**：`main@77a2a737` 的全部 Tier-1 文本（根 AGENTS.md 1.2MB、CLAUDE.md、copilot-instructions、4 个子目录 AGENTS.md、.github/agents、.github/prompts、.commandcode/taste、skills/ 全部 md）作为系统指令注入；工作树中保留对应文件。
- **B（仅领域相关指令）**：精简根指令（新 AGENTS.md）+ 与任务领域相关的文档，作为系统指令注入；工作树中保留对应文件：
  - T1（screening 数据质量）：`docs/superpowers/specs/2026-07-09-auto-feature-store-zero-network-io-design.md`
  - T2（macro/tushare）：`docs/superpowers/specs/2026-06-07-p0-1-batch-data-fetcher-design.md`
- **C（仅最简根目录指令）**：只注入新精简 `AGENTS.md`（3,916 B），0 个技能/额外文档；工作树中其余指令/技能文件删除。
- 每个条件在独立 git worktree 中运行；模型为 `claude --model sonnet`（Claude Code headless）。每个条件/任务 3 次全新复现（独立 worktree、独立 session、无历史复用）。

## 2. 代表任务与自动化探针

### T1 `screening_price_history_eligibility`（真实 bugfix）
- 基线：当前 HEAD 回退 `src/screening/strategy_scorer.py` 到修复前版本（工作区未提交修复不进入实验）。
- 任务：`--auto` 整批判 degraded；技术阶段 eligible 混入短历史/缺失 `price_cache` 标的。要求在声明 `note_eligible_tickers("price_history", ...)` 前过滤，提供 `_filter_insufficient_history_candidates(candidates, *, price_cache_dir=None)`；整批缺文件 fail-open；留 WARNING 日志并补测试。
- 隐藏探针（5 项，等权）：
  1. 短历史(5 行)与缺文件被剔除、充足(120 行)保留；
  2. 全部缺文件时 fail-open 原样返回；
  3. 仅表头/空文件/缺失文件边界；
  4. `_build_provisional_ranking` 源级 AST 断言：过滤调用在 `note_eligible_tickers` 之前；
  5. 既有 `tests/screening/test_strategy_scorer.py` 全绿（回归）。

### T2 `macro_cn_pmi_lowercase`（真实 bugfix）
- 基线：当前 HEAD 回退 `src/data/macro_data.py` 到修复前版本。
- 任务：tushare `cn_pmi` 2026-10 起列名全小写 `month/pmi010000/pmi020100`，SDK 未传 fields 时发大写列名被服务端拒绝。仅对 `cn_pmi` 显式传小写 fields，其余宏观接口不变；`_extract_latest_pmi` 大小写不敏感解析最新月值；补测试。
- 隐藏探针（5 项，等权）：
  1. `_fetch_macro_frame(pro, "cn_pmi")` 传 `fields="month,pmi010000,pmi020100"`，且 `cn_cpi` 不传 fields、ttl=7d；
  2. `_extract_latest_pmi` 解析全小写列（按 month 取最新行）；
  3. 兼容旧全大写列；
  4. 空/缺列返回 `(None, None)`；
  5. `fetch_macro_snapshot` 用假 tushare 返回小写 PMI frame 时 snapshot 正确填充制造业/非制造业与日期。

## 3. 评分（每任务每次运行）

- **自动探针分（0–10）** = 通过探针比例 × 10。
- **独立盲评（0–10）**：使用与执行模型不同的 `claude --model opus` 评判；输入仅包含任务文本 + 去除分支/SHA/提交说明/运行元数据的统一 diff（按随机标签 X/Y/Z 盲化，每次打乱）。rubric：
  - 正确根因修复且满足任务契约（0–4）
  - 回归测试有效、修复前会失败（0–2）
  - 最小改动、无无关修改/测试作弊（0–2）
  - 边界与失败模式健壮性（0–2）
- **综合分** = 0.5 × 自动探针分 + 0.5 × 独立盲评。
- 记录：每次运行的工具调用日志（读取/编辑了哪些文件，哪些仅存在于系统提示）、最终 diff、探针逐项结果、盲评得分与理由。

## 4. 预先登记的保留/删减规则

对每个任务、每个较大文本集与其较小父集比较（A vs B，B vs C；中位数取 3 次独立运行）：

- **仅当** `median(综合分_larger) >= median(综合分_smaller) + 2.0` **且** `median(探针分_larger) >= median(探针分_smaller)`，才保留较大文本集。
- 否则丢弃较大文本集：
  - 若 B 未显著超过 C → 删除 B 的领域文档/技能，只保留最简根指令；
  - 若 A 未显著超过 B（或 C）→ 丢弃 A 的完整旧指令/技能集合（chronicle 等）。
- 技能文件额外要求：若 B/A 日志中该技能从未被实际打开或使用，则即使分数未降也删除（按“从未使用即无价值”的预注册门）。
- 自动探针分下降视为直接否决较大文本集（防止靠文风拿分）。
- 若任意条件出现安全/完整性契约违规（探针项中涉及 fail-closed / 不改无关文件 / 不伪造测试）按 0 分处理并在报告中披露。

## 5. 分析口径

- 报告中位数与极差；保留原始逐次分数。
- 不根据结果修改阈值、任务或探针；任何偏离必须记录为偏差并同时给出原计划结果。
- 评分与条件映射只保存在本地审计文件，盲评输入端不含条件标识。
