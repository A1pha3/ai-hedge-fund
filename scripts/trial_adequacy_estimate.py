#!/usr/bin/env python3
"""封存前的「发散机会」估算器 (R315 C1) — 这个 trial 有可能产生对比吗。

## 为什么存在

`trial-btst-regime-r1` 死于**零对比**：两臂 champion(IGNORE) 与
challenger(NORMAL_ONLY) 只在「**阻断 regime 日** 且 **当日候选可成交**」同时
成立时才可能不同。r1 的 20 个会话里只有 2 天满足前者（09-02/09-03），而那
两天双臂都 `CAPACITY_EXHAUSTED` —— 2% 组合帽（¥100k × 2% ≈ ¥2,000/日）把
唯一的机会吃掉了。

**当时的决策链里没有任何一步问过这件事。** 本工具就是那一步：用 court 全候选
事件表（含 regime / gate_blocked / signal_close / trigger_strength）+ 与生产
同形的容量模型，回答「在给定 (genesis, 窗口) 下预期有几次发散机会」。

## 口径（不对称处全部写明）

- **发散机会** = 某个会话同时满足：存在 `gate_blocked=True`（阻断 regime）的
  候选，且**当日最高强度**的那只在该 genesis 下能成手（rank-1，100 股整手 —
  与 r1 实际产出的行形态一致）。
- **容量模型**：`cap = min(portfolio_gross_cap, per_ticker_cap) × NAV`，
  `NAV = genesis_units × unit_price_cents`；可成手 iff `floor(cap / 价格分) ≥ 100`。
  与生产 kernel 的 rank-1 单票情形同构；组合内多票分摊不计（rank-1 独占）。
- **外推**：每会话概率 = 有机会会话数 / 事件表覆盖会话数；窗口期望 = 概率 × 窗口长度。
  这是**同分布假设下的粗估**，不是预测；regime 分布随市场变化，工具把实际覆盖
  会话数与命中会话数一起打印，供判读。

## 输出的含义（不是治理阈值）

工具给 (`genesis scale` × `窗口`) 的期望次数，并在结论里区分三种可判读形态：

- `0` → **结构性退化**：该组合下试验不可能产生对比（r1 就是这一格）
- `1–4` → **弱**：即使出现对比也不足以支撑任何统计结论
- `≥5` → **有对比可能**（仍远低于 SAP 的 coverage 门，需 owner 判读）

阈值写在常量里并标注为**探索性**：它们不是本人能预注册的治理参数。

## 用法

    uv run python scripts/trial_adequacy_estimate.py \
        --genesis-units 10000 --unit-price-cents 1000 \
        --portfolio-cap 0.02 --per-ticker-cap 0.02

    # 或对某个 already-sealed 参数的 genesis 直接问
    uv run python scripts/trial_adequacy_estimate.py --genesis-scale 1 2 5 10
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
EVENT_TABLE = (
    REPO_ROOT / "data" / "research" / "btst_court" / "event_tables" / "event_table_v1.csv.gz"
)

LOT_SIZE = 100
#: 生产准入强度门 (与 dispatcher 的 trigger_strength>=0.50 同值)。低于它的候选
#: 永远不会被选中, 因此不构成「发散机会」—— 估算口径必须与生产消费面同形。
MIN_STRENGTH = 0.50
#: 探索性判读分界（非治理阈值；见模块 docstring「输出的含义」）。
ADEQUACY_STRONG = 5
ADEQUACY_NONE = 0
WINDOWS = (20, 60, 120)
SCALES = (1, 2, 5, 10)


def _price_cents(row: Mapping[str, Any]) -> int | None:
    raw = row.get("signal_close")
    try:
        price = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return int(round(price * 100))


def _truthy(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def session_opportunities(
    rows: Iterable[Mapping[str, Any]],
    *,
    nav_cents: int,
    portfolio_gross_cap: float,
    per_ticker_cap: float,
    min_trigger_strength: float = MIN_STRENGTH,
    session_universe: Iterable[str] | None = None,
    table_sessions: Iterable[str] | None = None,
) -> dict[str, Any]:
    """逐会话判定「最高强度阻断候选在该容量下能否成手」。

    Returns:
        ``{"sessions": 总覆盖会话数, "opportunity_sessions": [...], "blocked_sessions": n}``
    """
    cap_cents = int(min(portfolio_gross_cap, per_ticker_cap) * nav_cents)
    by_session: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        day = str(row.get("signal_date") or "")[:10]
        if not day:
            continue
        by_session.setdefault(day, []).append(dict(row))

    opportunities: list[dict[str, Any]] = []
    blocked_sessions = 0
    for day in sorted(by_session):
        candidates = [r for r in by_session[day] if _truthy(r.get("gate_blocked"))]
        if candidates:
            blocked_sessions += 1
        best = None
        for row in candidates:
            price = _price_cents(row)
            if price is None:
                continue
            shares = cap_cents // price
            if shares < LOT_SIZE:
                continue
            try:
                strength = float(row.get("trigger_strength") or 0.0)
            except (TypeError, ValueError):
                strength = 0.0
            if strength < min_trigger_strength:
                continue
            candidate = {"day": day, "ticker": row.get("ts_code"), "strength": strength}
            if best is None or (strength, str(candidate["ticker"])) > (
                best["strength"],
                str(best["ticker"]),
            ):
                best = candidate
        if best is not None:
            opportunities.append(best)

    # 分母: 优先用交易日全集 (court 表只含有信号的日, 用它做分母会高估概率)
    universe = sorted({str(day) for day in (session_universe or [])})
    if universe:
        denominator = len(universe)
        denominator_kind = "trading_sessions"
    else:
        denominator = len(by_session)
        denominator_kind = "candidate_days"
    return {
        "sessions": denominator,
        "denominator": denominator_kind,
        "candidate_days": len(by_session),
        "blocked_sessions": blocked_sessions,
        "opportunity_sessions": opportunities,
        "cap_cents": cap_cents,
        "min_trigger_strength": min_trigger_strength,
    }


def estimate(
    rows: Iterable[Mapping[str, Any]],
    *,
    genesis_units: int,
    unit_price_cents: int,
    portfolio_gross_cap: float,
    per_ticker_cap: float,
    windows: tuple[int, ...] = WINDOWS,
    min_trigger_strength: float = MIN_STRENGTH,
    session_universe: Iterable[str] | None = None,
) -> dict[str, Any]:
    """单 genesis 下的估算 (每会话概率 + 各窗口期望次数)。"""
    rows = list(rows)
    nav_cents = int(genesis_units) * int(unit_price_cents)
    base = session_opportunities(
        rows,
        nav_cents=nav_cents,
        portfolio_gross_cap=portfolio_gross_cap,
        per_ticker_cap=per_ticker_cap,
        min_trigger_strength=min_trigger_strength,
        session_universe=session_universe,
    )
    if base["sessions"] == 0:
        raise ValueError("event_table_empty")
    rate = len(base["opportunity_sessions"]) / base["sessions"]
    return {
        "genesis_units": int(genesis_units),
        "nav_cents": nav_cents,
        "cap_cents": base["cap_cents"],
        "sessions_covered": base["sessions"],
        "denominator": base["denominator"],
        "candidate_days": base["candidate_days"],
        "min_trigger_strength": base["min_trigger_strength"],
        "blocked_sessions": base["blocked_sessions"],
        "opportunity_sessions": len(base["opportunity_sessions"]),
        "opportunities_per_session": rate,
        "expected_by_window": {str(w): rate * w for w in windows},
        "sample": [item["day"] + " " + str(item["ticker"]) for item in base["opportunity_sessions"][:5]],
    }


def verdict(expected: float) -> str:
    """探索性三态判读 (见模块 docstring; 非治理阈值)。"""
    if expected <= ADEQUACY_NONE:
        return "structural_degeneracy"
    if expected < ADEQUACY_STRONG:
        return "weak"
    return "contrast_possible"


def estimate_scales(
    rows: Iterable[Mapping[str, Any]],
    *,
    base_genesis_units: int,
    unit_price_cents: int,
    portfolio_gross_cap: float,
    per_ticker_cap: float,
    scales: tuple[int, ...] = SCALES,
    windows: tuple[int, ...] = WINDOWS,
    min_trigger_strength: float = MIN_STRENGTH,
    session_universe: Iterable[str] | None = None,
) -> dict[str, Any]:
    rows = list(rows)
    return {
        "scales": [
            {
                **estimate(
                    rows,
                    genesis_units=base_genesis_units * scale,
                    unit_price_cents=unit_price_cents,
                    portfolio_gross_cap=portfolio_gross_cap,
                    per_ticker_cap=per_ticker_cap,
                    windows=windows,
                    min_trigger_strength=min_trigger_strength,
                    session_universe=session_universe,
                ),
                "scale": scale,
            }
            for scale in scales
        ]
    }


def load_event_table(path: Path) -> list[dict[str, Any]]:
    import pandas as pd

    frame = pd.read_csv(path)
    required = {"signal_date", "ts_code", "signal_close", "trigger_strength", "gate_blocked"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"event_table_columns_missing:{','.join(missing)}")
    return frame.to_dict("records")


def render(payload: dict[str, Any]) -> str:
    lines = ["发散机会估算 (阻断 regime 日 × 该日最高强度候选可成手):"]
    for entry in payload["scales"]:
        opportunities = entry["opportunity_sessions"]
        covered = entry["sessions_covered"]
        cap = entry["cap_cents"] / 100.0
        lines.append(
            f"  genesis ×{entry['scale']:<2} (NAV ¥{entry['nav_cents'] / 100:,.0f}"
            f" · 单票上限 ¥{cap:,.0f}):"
            f" 分母 {covered} ({entry['denominator']}, 含候选日 {entry['candidate_days']})"
            f" / 阻断日 {entry['blocked_sessions']}"
            f" / 有机会 {opportunities} 次"
        )
        for window, expected in entry["expected_by_window"].items():
            lines.append(
                f"      {window:>3} 会话窗口: 期望 {expected:.2f} 次"
                f" → {verdict(expected)}"
            )
    lines.append(
        f"  口径: 只计 strength>={payload['scales'][0]['min_trigger_strength']:.2f} 的候选"
        " (生产准入门); court 表只含有信号的日, 故分母优先取交易日历"
    )
    sample = payload["scales"][-1].get("sample") or []
    if sample:
        lines.append(f"  最大 genesis 下命中的会话样例: {', '.join(sample)}")
    lines.append("  判读: 0=结构性退化 (r1 即此格) · 1-4=弱 · ≥5=有对比可能 (探索性, 非治理阈值)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--event-table", default=str(EVENT_TABLE))
    parser.add_argument("--genesis-units", type=int, default=10000)
    parser.add_argument("--unit-price-cents", type=int, default=1000)
    parser.add_argument("--portfolio-cap", type=float, default=0.02)
    parser.add_argument("--per-ticker-cap", type=float, default=0.02)
    parser.add_argument("--min-strength", type=float, default=MIN_STRENGTH)
    parser.add_argument("--calendar", default=None, help="交易日历 (给定时分母=交易日)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    path = Path(args.event_table)
    if not path.is_file():
        print(json.dumps({"ok": False, "code": "event_table_missing", "path": str(path)},
                         ensure_ascii=False))
        return 3
    try:
        rows = load_event_table(path)
        universe = None
        if args.calendar:
            cal = json.loads(Path(args.calendar).read_text(encoding="utf-8"))
            days = sorted({str(item) for item in cal})
            span = [str(row.get("signal_date")) for row in rows]
            if span:
                low, high = min(span), max(span)
                universe = [day for day in days if low <= day <= high]
        payload = estimate_scales(
            rows,
            base_genesis_units=args.genesis_units,
            unit_price_cents=args.unit_price_cents,
            portfolio_gross_cap=args.portfolio_cap,
            per_ticker_cap=args.per_ticker_cap,
            min_trigger_strength=args.min_strength,
            session_universe=universe,
        )
    except ValueError as exc:
        print(json.dumps({"ok": False, "code": str(exc)}, ensure_ascii=False))
        return 3
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(render(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
