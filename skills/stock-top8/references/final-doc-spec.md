# Final Document Spec

Load before drafting the Top 8 Markdown report and JSON payload.

## Output set

- `outputs/YYYYMM/YYYYMMDD/stock-top8/stock-top8-YYYYMMDD.md`（中文人类可读）
- `outputs/YYYYMM/YYYYMMDD/stock-top8/stock-top8-YYYYMMDD.json`（结构化）
- 文件名用 signal date；`YYYYMM` 来自 signal date。

## Markdown structure (headings exact)

```markdown
# stock-top8 报告 YYYYMMDD（信号日）→ YYYY-MM-DD（下一交易日）

## 0. 报告摘要
## 1. Top 8 主表
## 2. 胜率/赔率诊断卡（Alpha）
## 3. 执行触发/取消/升级/降级矩阵（Beta）
## 4. 大盘-板块-赚钱效应环境卡（Gamma）
## 5. 备选观察池（如有 AVOID 补足）
## 6. 失效条件与风险提示
```

## Required content

- 主表列：排名、代码、名称、动作、信号、综合分、T+5/T+10/T+30 edge 与胜率、样本、节奏、赔率(下行)、市场门控；缺失 `—`；股票用 `代码 名称`。
- Alpha：regime 历史 winrate/多 horizon 行（带 as_of/staleness）、horizon 统计、Top8 平均 edge/winrate、胜率与赔率是否分化、样本 <20 警告。
- Beta：逐票 所属层、动作、触发/取消/升级/降级/回补条件、时段、成本/仓位约束；回显 `invalidation_reason`。
- Gamma：regime/market gate 与触发项、大盘风险、板块/题材/赚钱效应支撑、对保守/激进的含义；缺失写 `artifacts not available` / `context weak`。
- 备选区仅 AVOID 补足时出现；失效条件逐票汇总 + 数据时点 + 样本/horizon 警告。

## JSON payload

顶层至少：`signal_date`、`next_trade_date`、`market_regime`、`regime_as_of`、`regime_is_stale`、`buy_count`、`hold_count`、`avoid_count`、`top8`（数组）。每条至少含：`rank`、`ticker`、`name`、`action`、`signal_horizon`、`composite_score_gated`、`expected_returns`（t5/t10/t30）、`win_rates`（t5/t10/t30）、`bucket_sample_count`、`bucket_t30_mature_count`（缺失时回退并标注）、`bucket_t30_avg_negative_return`、`market_regime`、`invalidation_reason`。
