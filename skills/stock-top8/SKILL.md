---
name: stock-top8
description: 在本仓库处理"未来 5-10 天（T+5/T+10 horizon）胜率和盈亏比最佳的 8 只股票 / top8 / 短期反弹 8 只"类请求时触发；输出 1 份 Markdown 报告 + 1 份 JSON。与 ai-hedge-fund-btst（次日计划）互补，不混用。
---

# stock-top8

短期 horizon（T+5/T+10）规则版选股，输出 8 只股票的中文报告与 JSON。阈值与 BUY/HOLD/AVOID gate 真源在 `src/screening/`，本 skill 不重复实现。

## 流程

1. 解析 signal date 与真实 next trade date；无收盘数据或候选池为空/数据获取失败则停止并报 blocker。
2. 生成 payload：
   ```python
   from src.main import compute_auto_screening_results
   payload = compute_auto_screening_results(trade_date="YYYYMMDD", top_n=20)
   ```
3. regime 真源：`detect_market_state(trade_date).regime_gate_level`（不要从 payload.market_state 直接读 regime）。
4. 逐条 `build_front_door_verdict(rec, market_regime=regime)` 得 action/signal_horizon/invalidation_reason（crisis/risk_off 下 BUY 自动降级 HOLD 等逻辑已在代码内）。
5. 排序取前 8：BUY 优先 → composite_score_gated → max(T+5,T+10) edge → max(T+5,T+10) winrate → bucket_sample_count → ticker 升序。不足 8 只按 HOLD 补足，再不足用 AVOID 并标注“备选观察”。
6. 渲染并落盘：`outputs/YYYYMM/YYYYMMDD/stock-top8/stock-top8-YYYYMMDD.md` 与 `.json`（`YYYYMM` 来自 signal date）。用户未给路径时默认用此目录。
7. 报告结构与必需区块见 `references/final-doc-spec.md`；字段/缺失降级见 `references/artifact-reading.md`。

## 判断规则

- 全中文；首次出现股票用 `代码 名称`（如 `300750 宁德时代`）。
- 所有数字/字段直接读 payload 与 verdict，不重算、不编造、不把 HOLD/AVOID 写成 BUY。
- 样本量 < 20 标注“样本不足”；regime 历史 winrate 用 `render_regime_winrate_line`/`render_regime_multihorizon_line`（传 `today=signal_date`）自动带 as_of 与 staleness ⚠。
- T+5/T+10 是短期 horizon；T+30 是长期衰退参考，不作 BUY 依据。
- 三硬区块 Alpha / Beta / Gamma 缺证据时写 `artifacts not available` / `context weak`，不能整块消失。
- 文件名用 signal date，不写 `N/A` 日期。
