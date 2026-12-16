# Artifact Reading Guide

Load before constructing verdicts and rendering the Top 8 report.

## Source priority

0. `compute_auto_screening_results(trade_date="YYYYMMDD", top_n=20)` payload：`recommendations` → `market_state` → `industry_rotation` → `signal_decay_summary` → `consecutive_recommendation`。
1. `detect_market_state(trade_date).regime_gate_level` 是 regime 唯一真源（不要从 payload.market_state 直接读）。
2. `build_front_door_verdict(rec, market_regime=regime)` 给出 `{action, market_regime, invalidation_reason, signal_horizon}`。
3. regime 历史胜率用 `src/screening/regime_winrate.py` 的渲染函数（带 `today=signal_date` 自动处理 as_of/staleness）。

## Field rules / missing fallbacks

- `ticker` 必填，缺失跳过；`name` 缺失用 ticker。
- `composite_score_gated` 缺失回退 `composite_score`；再无回退 `score_b`；`composite_score` 缺失时排序键回退 `score_b * 0.9`（与 verdict/ranker 一致）。
- `expected_returns`/`win_rates` 缺失键视为 0.0；`bucket_sample_count` 缺失视为 0。
- `bucket_t30_mature_count` 缺失回退 `bucket_sample_count` 并标注“mature 字段缺失”；`bucket_t30_avg_negative_return` 缺失显示 `—`。
- `signal_horizon` 为空时不展示该字段；`composite_verified=False` 在综合分后标 `(估)`。
- 字段缺失省略，但三硬区块无证据时显式写 `artifacts not available` / `context weak`。
- 上游抛错：停止并报告对应 blocker（候选池为空 / 数据获取失败 / market state 检测失败），不伪造交付物。
