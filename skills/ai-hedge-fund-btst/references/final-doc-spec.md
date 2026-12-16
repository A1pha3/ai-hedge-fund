# Final Document Spec

Load before drafting BTST deliverables.

## Output set (signal date in every name)

1. `BTST-YYYYMMDD.md`（规则版详细计划）
2. `BTST-LLM-YYYYMMDD.md`（多智能体详细计划）
3. `YYYYMMDD-两套交易计划通俗说明.md`
4. `YYYYMMDD-两套交易计划论坛短版.md`
5. `BTST-YYYYMMDD-EXEC-CHECKLIST.md`
6. 方案 A / 明确要求时：`BTST-YYYYMMDD-EARLY-WARNING.md`、`BTST-YYYYMMDD-EARLY-WARNING-CARD.md`

## Required blocks (exact names in 1/2; checklist must include Beta)

- `胜率/赔率诊断卡（Alpha）`：样本量、Wilson/收缩谨慎、赔率质量、胜率与赔率是否分化。
- `执行触发/取消/升级/降级矩阵（Beta）`：逐票覆盖 所属层/动作/触发/取消/升级/降级/回补/时段/成本仓位；来自 artifacts。
- `大盘-板块-赚钱效应环境卡（Gamma）`：market gate、大盘风险、板块/题材/赚钱效应、对保守/激进的实际含义。

若 artifacts 不支持某字段写 `artifacts not available` / `context weak`，不得静默省略三块。

## Writing rules

- 全中文；首次出现股票用 `代码 名称`；不编造数字、原因、执行规则。
- `BTST-YYYYMMDD.md` 锚定规则报告；LLM 版与执行清单锚定多智能体层级，不得静默升级 research/shadow 名称。
- provenance/optimized/override/fallback 只写 artifacts 支持的；`default_fallback` 必须披露原因。
- early-runner：exact 重叠可作交集优先复审；stale_fallback/unavailable 只能写历史参考/不可用，不得消失。
- 同日 profile 对照/决策卡存在时，主文档采用同一段“今日执行倾向”结论（1 条 Alpha 理由 + 1 条 Gamma 理由）。
- 通俗说明/论坛短版按当日 artifacts 重写，口气冷静事实化；执行清单每行要具体回答何时做/不做/升级/降级/成本上限。
