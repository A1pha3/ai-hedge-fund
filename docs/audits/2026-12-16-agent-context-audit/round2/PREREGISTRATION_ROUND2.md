# 预注册：第二轮盲法消融（复杂跨模块任务 + 技能触发任务，2026-12-16）

背景：第一轮两个任务偏小而明确，存在天花板效应；本轮补测（1）复杂跨模块治理 feature 与（2）技能触发输出约定，检验最简根指令是否仍够用、技能是否值得恢复。规则沿用第一轮：较大文本集需中位综合分 `>= 较小集 + 2.0` 且探针不降才保留；技能额外要求运行日志中确实被打开/使用。若该技能胜出 +2 且被使用，则恢复该技能；否则保持删除。

## 任务 T3：P-SAP-GUARD（复杂跨模块真实 feature）
- 基线：`2fbf4c66`（目标提交 `d00aaaa0` 之前）；要求新建 `scripts/sap_seal_preflight.py` 并接入 `scripts/v3_trial_bootstrap.py` 的 `_cmd_seal_trial`，判据必须 import 冻结评估器单一实现（不得复制），CLI 与错误码见任务提示。
- 条件（树相同代码，仅文本不同）：A = 基线原始完整指令/技能（约 1.2MB 级）；C = 最简根指令 `AGENTS.md`（与主仓当前 3,916 B 一致），无技能/子目录说明。
- 隐藏探针：原提交 `tests/test_sap_seal_preflight.py` 全部用例（成功率×10）。
- 预注册门：若 `median(A) < median(C)+2.0` 则最简根指令对复杂跨模块任务足够；不恢复完整旧文本。

## 任务 T4：stock-top8 报告生成（技能触发）
- 基线：当前 HEAD（技能已删）+ 冻结离线 fixture（`fixtures/stock_top8/payload.json`，含 10 条 rec、`market_regime=risk_off`、`next_trade_date=2026-12-16`、`regime_as_of=2026-06-25`、`regime_is_stale=true`）。任务要求按仓库 stock-top8 规范生成 `outputs/202612/20261215/stock-top8/stock-top8-20261215.md` 与 `.json`；不联网重算、不改 fixture。
- 条件：C = 最简根指令（无技能）；S = 最简根指令 + 系统提示注入原始 `skills/stock-top8/SKILL.md`（97 个既有技能目录中的该技能），工作树保留原始 `skills/stock-top8/**`（references 可按需 Read）。
- 隐藏探针（5 项等权）：输出文件存在且中文；JSON 顶层必填字段与 top8 长度 8；top8 ticker 顺序与 action 与按冻结 fixture + 评估函数独立计算一致（全 AVOID，取前 8）；三个硬区块标题与 code+name 出现；备选观察/无 BUY 说明且无编造 ticker。
- 预注册门：`median(S) >= median(C)+2.0` 且在 S 运行日志中 `skills/stock-top8` 文件被实际读取/使用，才恢复该技能；否则保持删除。

## 评分与盲化
- 同第一轮：探针 0–10 + 独立 `claude --model opus`（工具禁用、盲化 diff/产物、随机标签）0–10，各占 50%。
- 每条件每任务 3 次全新隔离 worktree 复现；执行模型 `claude --model sonnet`、干净 settings。
- 不按结果调阈值/探针；失败运行仅因空产物/基础设施错误重跑并披露。
