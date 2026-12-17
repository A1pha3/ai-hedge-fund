#!/usr/bin/env python3
"""封存前的「发散机会」估算器 (R315 C1 / R319 C1) — 这个 trial 有可能产生对比吗。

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
  候选，且**当日最高强度**的那只在该容量下能成手（rank-1，100 股整手 —
  与 r1 实际产出的行形态一致）。
- **容量模型（R319 C1 修正）**：官方 trial CLI (`scripts/v3_trial_session.py`)
  给 `SizingConfig` 传的是**绝对分额常量** `per_ticker=200_000`、
  `portfolio=400_000` cents，与 genesis/NAV 无关。因此默认容量模式为
  `absolute_cents`：`cap = min(portfolio_cap_cents, per_ticker_cap_cents)`，
  可用 `--portfolio-cap-cents/--per-ticker-cap-cents` 显式覆盖（例如与
  `SizingConfig` 同源读取）。
  旧的比例模式保留为显式 `--portfolio-cap/--per-ticker-cap` **政策假设探针**
  (`capacity_mode=policy_assumption`)：`cap = min(portfolio, per_ticker) × NAV`，
  `NAV = genesis_units × unit_price_cents`；它不代表当前生产 trial 路径，输出
  必须标注为探针。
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

    uv run python scripts/trial_adequacy_estimate.py --json
    uv run python scripts/trial_adequacy_estimate.py \
        --portfolio-cap-cents 400000 --per-ticker-cap-cents 200000
    # 默认读取 data/reports/trade_calendar.json 作分母; 强制候选日回退:
    uv run python scripts/trial_adequacy_estimate.py --no-calendar
    # 显式政策假设探针 (旧比例口径, 非生产):
    uv run python scripts/trial_adequacy_estimate.py \
        --genesis-units 10000 --unit-price-cents 1000 \
        --portfolio-cap 0.02 --per-ticker-cap 0.02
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
DEFAULT_CALENDAR = REPO_ROOT / "data" / "reports" / "trade_calendar.json"

LOT_SIZE = 100
#: 官方 trial CLI 的 SizingConfig 绝对值 (同源常量; 测试钉住不漂移)。
DEFAULT_PER_TICKER_CAP_CENTS = 200_000
DEFAULT_PORTFOLIO_CAP_CENTS = 400_000
CAPACITY_MODE_ABSOLUTE = "absolute_cents"
CAPACITY_MODE_POLICY_ASSUMPTION = "policy_assumption"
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


def _capacity_cents(
    *,
    nav_cents: int | None,
    portfolio_cap_cents: int | None,
    per_ticker_cap_cents: int | None,
    portfolio_gross_cap: float | None,
    per_ticker_cap: float | None,
) -> dict[str, Any]:
    """解析容量口径 (绝对分额一等 / 比例模式显式探针)。"""
    ratio_mode = portfolio_gross_cap is not None or per_ticker_cap is not None
    if ratio_mode:
        if portfolio_cap_cents is not None or per_ticker_cap_cents is not None:
            raise ValueError("mixed_capacity_modes")
        if portfolio_gross_cap is None or per_ticker_cap is None:
            raise ValueError("ratio_caps_required_together")
        if nav_cents is None:
            raise ValueError("nav_cents_required_for_ratio_caps")
        if portfolio_gross_cap < 0 or per_ticker_cap < 0:
            raise ValueError("invalid_ratio_cap")
        return {
            "cap_cents": int(min(portfolio_gross_cap, per_ticker_cap) * nav_cents),
            "capacity_mode": CAPACITY_MODE_POLICY_ASSUMPTION,
            "portfolio_cap_cents": None,
            "per_ticker_cap_cents": None,
            "portfolio_gross_cap": float(portfolio_gross_cap),
            "per_ticker_cap": float(per_ticker_cap),
        }
    portfolio = (
        DEFAULT_PORTFOLIO_CAP_CENTS if portfolio_cap_cents is None else portfolio_cap_cents
    )
    ticker = DEFAULT_PER_TICKER_CAP_CENTS if per_ticker_cap_cents is None else per_ticker_cap_cents
    for value in (portfolio, ticker):
        if type(value) is not int or isinstance(value, bool) or value < 0:
            raise ValueError("invalid_cap_cents")
    return {
        "cap_cents": min(portfolio, ticker),
        "capacity_mode": CAPACITY_MODE_ABSOLUTE,
        "portfolio_cap_cents": portfolio,
        "per_ticker_cap_cents": ticker,
        "portfolio_gross_cap": None,
        "per_ticker_cap": None,
    }


def session_opportunities(
    rows: Iterable[Mapping[str, Any]],
    *,
    nav_cents: int | None = None,
    portfolio_cap_cents: int | None = None,
    per_ticker_cap_cents: int | None = None,
    portfolio_gross_cap: float | None = None,
    per_ticker_cap: float | None = None,
    min_trigger_strength: float = MIN_STRENGTH,
    session_universe: Iterable[str] | None = None,
    table_sessions: Iterable[str] | None = None,
) -> dict[str, Any]:
    """逐会话判定「最高强度阻断候选在该容量下能否成手」。

    Returns:
        ``{"sessions": 总覆盖会话数, "opportunity_sessions": [...], "blocked_sessions": n,
        "capacity_mode": ..., "cap_cents": ...}``
    """
    capacity = _capacity_cents(
        nav_cents=nav_cents,
        portfolio_cap_cents=portfolio_cap_cents,
        per_ticker_cap_cents=per_ticker_cap_cents,
        portfolio_gross_cap=portfolio_gross_cap,
        per_ticker_cap=per_ticker_cap,
    )
    cap_cents = capacity["cap_cents"]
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
        **capacity,
        "min_trigger_strength": min_trigger_strength,
    }


def estimate(
    rows: Iterable[Mapping[str, Any]],
    *,
    genesis_units: int,
    unit_price_cents: int,
    portfolio_cap_cents: int | None = None,
    per_ticker_cap_cents: int | None = None,
    portfolio_gross_cap: float | None = None,
    per_ticker_cap: float | None = None,
    windows: tuple[int, ...] = WINDOWS,
    min_trigger_strength: float = MIN_STRENGTH,
    session_universe: Iterable[str] | None = None,
) -> dict[str, Any]:
    """单 genesis 下的估算 (每会话概率 + 各窗口期望次数)。

    默认使用官方 trial 的绝对 cents 容量常量；genesis/unit_price 只影响 NAV 记账
    分母与披露字段，不影响绝对容量模式的可成手判定。
    """
    rows = list(rows)
    nav_cents = int(genesis_units) * int(unit_price_cents)
    base = session_opportunities(
        rows,
        nav_cents=nav_cents,
        portfolio_cap_cents=portfolio_cap_cents,
        per_ticker_cap_cents=per_ticker_cap_cents,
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
        "capacity_mode": base["capacity_mode"],
        "portfolio_cap_cents": base["portfolio_cap_cents"],
        "per_ticker_cap_cents": base["per_ticker_cap_cents"],
        "portfolio_gross_cap": base["portfolio_gross_cap"],
        "per_ticker_cap": base["per_ticker_cap"],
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
    portfolio_cap_cents: int | None = None,
    per_ticker_cap_cents: int | None = None,
    portfolio_gross_cap: float | None = None,
    per_ticker_cap: float | None = None,
    scales: tuple[int, ...] = SCALES,
    windows: tuple[int, ...] = WINDOWS,
    min_trigger_strength: float = MIN_STRENGTH,
    session_universe: Iterable[str] | None = None,
) -> dict[str, Any]:
    rows = list(rows)
    entries = [
        {
            **estimate(
                rows,
                genesis_units=base_genesis_units * scale,
                unit_price_cents=unit_price_cents,
                portfolio_cap_cents=portfolio_cap_cents,
                per_ticker_cap_cents=per_ticker_cap_cents,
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
    return {
        "capacity_mode": entries[0]["capacity_mode"] if entries else None,
        "cap_cents": entries[0]["cap_cents"] if entries else None,
        "scales": entries,
    }


def load_event_table(path: Path) -> list[dict[str, Any]]:
    import pandas as pd

    frame = pd.read_csv(path)
    required = {"signal_date", "ts_code", "signal_close", "trigger_strength", "gate_blocked"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"event_table_columns_missing:{','.join(missing)}")
    return frame.to_dict("records")


def _calendar_token(value: Any) -> str:
    """事件表 signal_date (YYYYMMDD 或 YYYY-MM-DD) → YYYYMMDD 会话 token。"""
    token = str(value or "").strip()
    if len(token) >= 10 and token[4] == "-" and token[7] == "-":
        token = token[:10].replace("-", "")
    return token[:8] if len(token) >= 8 else token


def _load_calendar_days(path: Path) -> list[str]:
    """读取权威交易日历 (YYYYMMDD 字符串列表); 缺失/畸形类型化拒绝。"""
    if not path.is_file():
        raise ValueError("calendar_missing")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("calendar_unreadable") from exc
    if (
        not isinstance(raw, list)
        or not raw
        or not all(isinstance(item, str) and len(item) == 8 and item.isdigit() for item in raw)
    ):
        raise ValueError("calendar_malformed")
    return sorted(set(raw))


def render(payload: dict[str, Any]) -> str:
    lines = ["发散机会估算 (阻断 regime 日 × 该日最高强度候选可成手):"]
    mode = payload.get("capacity_mode")
    if mode == CAPACITY_MODE_POLICY_ASSUMPTION:
        lines.append("容量口径: policy_assumption — 比例帽 × NAV (显式政策假设探针, 非当前官方 trial 生产路径)")
    else:
        lines.append("容量口径: absolute_cents — 官方 trial SizingConfig 绝对分额常量 (与 NAV/genesis 无关)")
    calendar_source = payload.get("calendar_source", "none")
    lines.append(f"分母日历来源: {calendar_source} (argument/default/none)")
    for entry in payload["scales"]:
        opportunities = entry["opportunity_sessions"]
        covered = entry["sessions_covered"]
        cap = entry["cap_cents"] / 100.0
        if entry.get("capacity_mode") == CAPACITY_MODE_POLICY_ASSUMPTION:
            cap_desc = (
                f"比例帽 probe: portfolio={entry.get('portfolio_gross_cap')}, "
                f"per_ticker={entry.get('per_ticker_cap')} → 有效上限 ¥{cap:,.0f}"
            )
        else:
            cap_desc = (
                f"组合帽 ¥{(entry.get('portfolio_cap_cents') or 0) / 100:,.0f} · "
                f"单票帽 ¥{(entry.get('per_ticker_cap_cents') or 0) / 100:,.0f} "
                f"→ 有效上限 ¥{cap:,.0f}"
            )
        lines.append(
            f"  genesis ×{entry['scale']:<2} (NAV ¥{entry['nav_cents'] / 100:,.0f}"
            f" · {cap_desc}):"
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
    parser.add_argument("--portfolio-cap-cents", type=int, default=None,
                        help="绝对组合帽 (cents, 默认 400000, 与官方 trial CLI 同值)")
    parser.add_argument("--per-ticker-cap-cents", type=int, default=None,
                        help="绝对单票帽 (cents, 默认 200000, 与官方 trial CLI 同值)")
    parser.add_argument("--portfolio-cap", type=float, default=None,
                        help="政策假设探针比例帽 (须与 --per-ticker-cap 同用; 非生产口径)")
    parser.add_argument("--per-ticker-cap", type=float, default=None,
                        help="政策假设探针比例帽 (须与 --portfolio-cap 同用; 非生产口径)")
    parser.add_argument("--min-strength", type=float, default=MIN_STRENGTH)
    parser.add_argument("--calendar", default=None,
                        help="交易日历 JSON 路径 (默认自动读取 data/reports/trade_calendar.json)")
    parser.add_argument("--no-calendar", action="store_true",
                        help="强制回退候选日分母 (legacy 披露口径; 与 --calendar 互斥)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    ratio_mode = args.portfolio_cap is not None or args.per_ticker_cap is not None
    cents_mode = args.portfolio_cap_cents is not None or args.per_ticker_cap_cents is not None
    if ratio_mode and cents_mode:
        print(json.dumps({"ok": False, "code": "mixed_capacity_modes"}, ensure_ascii=False))
        return 2
    if ratio_mode and (args.portfolio_cap is None or args.per_ticker_cap is None):
        print(json.dumps({"ok": False, "code": "ratio_caps_required_together"}, ensure_ascii=False))
        return 2
    capacity_kwargs: dict[str, Any] = {}
    if ratio_mode:
        capacity_kwargs = {
            "portfolio_gross_cap": args.portfolio_cap,
            "per_ticker_cap": args.per_ticker_cap,
        }
    else:
        capacity_kwargs = {
            "portfolio_cap_cents": args.portfolio_cap_cents,
            "per_ticker_cap_cents": args.per_ticker_cap_cents,
        }

    if args.no_calendar and args.calendar:
        print(json.dumps({"ok": False, "code": "calendar_options_conflict"}, ensure_ascii=False))
        return 2
    calendar_path: Path | None = None
    calendar_source = "none"
    if args.no_calendar:
        calendar_source = "none"
    elif args.calendar:
        calendar_path = Path(args.calendar)
        calendar_source = "argument"
    elif DEFAULT_CALENDAR.is_file():
        calendar_path = DEFAULT_CALENDAR
        calendar_source = "default"

    path = Path(args.event_table)
    if not path.is_file():
        print(json.dumps({"ok": False, "code": "event_table_missing", "path": str(path)},
                         ensure_ascii=False))
        return 3
    try:
        rows = load_event_table(path)
        universe = None
        if calendar_path is not None:
            days = _load_calendar_days(calendar_path)
            span = [_calendar_token(row.get("signal_date")) for row in rows]
            if span:
                low, high = min(span), max(span)
                universe = [day for day in days if low <= day <= high]
        payload = estimate_scales(
            rows,
            base_genesis_units=args.genesis_units,
            unit_price_cents=args.unit_price_cents,
            min_trigger_strength=args.min_strength,
            session_universe=universe,
            **capacity_kwargs,
        )
        payload["calendar_source"] = calendar_source
        payload["calendar_path"] = str(calendar_path) if calendar_path is not None else None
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
