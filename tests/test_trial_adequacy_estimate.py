"""发散机会估算器契约 (R315 C1) — 合成夹具, 零 court 表依赖 (R10 纪律)。

被验契约 (scripts/trial_adequacy_estimate):
- 发散机会 = 阻断 regime 日 × 该日**最高强度**候选在给定容量下可成手 (rank-1, 100 股);
- 容量 = min(组合帽, 单票帽) × NAV, NAV = genesis_units × unit_price_cents;
- 价格 ≤0/缺失 → 该候选不计 (不冒充可成交);
- 每会话至多计一次机会; 非阻断日不计;
- 窗口期望 = 每会话概率 × 窗口长度; 0 → structural_degeneracy, 1-4 → weak, ≥5 → contrast_possible。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import trial_adequacy_estimate as est  # noqa: E402


def _row(day: str, ticker: str, price: float, strength: float, *, blocked: bool) -> dict:
    return {
        "signal_date": day,
        "ts_code": ticker,
        "signal_close": price,
        "trigger_strength": strength,
        "gate_blocked": blocked,
    }


ROWS = [
    # 阻断日, 低价高强 → 2% 帽下可成手 (¥2,000 / ¥10 = 200 股)
    _row("2026-09-02", "600000.SH", 10.0, 0.80, blocked=True),
    # 阻断日, 高价 → 2% 帽下不可成手 (¥2,000 / ¥150 = 13 股 < 1 手),
    # 但 genesis ×10 (帽 ¥20,000) 时可成手 (¥15,000 ≤ ¥20,000) → 规模扫描必须递增
    _row("2026-09-03", "600519.SH", 150.0, 0.90, blocked=True),
    # 非阻断日 (不计机会)
    _row("2026-09-04", "000001.SZ", 8.0, 0.70, blocked=False),
    # 阻断日但价格缺失
    {"signal_date": "2026-09-05", "ts_code": "300001.SZ", "signal_close": None,
     "trigger_strength": 0.99, "gate_blocked": True},
    # 阻断日多候选: 应取最高强度那只
    _row("2026-09-08", "600002.SH", 11.0, 0.60, blocked=True),
    _row("2026-09-08", "600003.SH", 12.0, 0.75, blocked=True),
]


def test_capacity_boundary_decides_fillability() -> None:
    payload = est.estimate(
        ROWS,
        genesis_units=10000,
        unit_price_cents=1000,  # NAV ¥100,000 → cap 2% = ¥2,000
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        windows=(20,),
    )
    assert payload["cap_cents"] == 200_000  # 分
    days = {item.split()[0] for item in payload["sample"]}
    assert "2026-09-02" in days  # ¥10 × 200 股 可成手
    assert "2026-09-03" not in days  # ¥150 一手 ¥15,000 > ¥2,000


def test_only_blocked_sessions_count() -> None:
    payload = est.estimate(
        ROWS,
        genesis_units=10000,
        unit_price_cents=1000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        windows=(20,),
    )
    # 有机会的会话: 09-02 (低价可成手) + 09-08 (取最高强度) = 2
    assert payload["blocked_sessions"] == 4  # 09-02/03/05/08
    assert payload["opportunity_sessions"] == 2


def test_rank1_picks_highest_strength() -> None:
    base = est.session_opportunities(
        ROWS, nav_cents=10_000_000, portfolio_gross_cap=0.02, per_ticker_cap=0.02
    )
    tickers = {item["day"]: item["ticker"] for item in base["opportunity_sessions"]}
    assert tickers["2026-09-08"] == "600003.SH"  # 0.75 > 0.60


def test_price_missing_or_nonpositive_is_excluded() -> None:
    rows = [
        {"signal_date": "2026-09-05", "ts_code": "300001.SZ", "signal_close": None,
         "trigger_strength": 0.99, "gate_blocked": True},
        _row("2026-09-06", "300002.SZ", 0.0, 0.99, blocked=True),
        _row("2026-09-07", "300003.SZ", -5.0, 0.99, blocked=True),
    ]
    base = est.session_opportunities(
        rows, nav_cents=10_000_000, portfolio_gross_cap=0.02, per_ticker_cap=0.02
    )
    assert base["opportunity_sessions"] == []


def test_window_extrapolation_and_verdicts() -> None:
    payload = est.estimate(
        ROWS,
        genesis_units=10000,
        unit_price_cents=1000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        windows=(20, 60, 120),
    )
    rate = payload["opportunities_per_session"]
    assert rate == pytest.approx(2 / 5)
    assert payload["expected_by_window"]["60"] == pytest.approx(rate * 60)
    assert est.verdict(0.0) == "structural_degeneracy"
    assert est.verdict(2.0) == "weak"
    assert est.verdict(7.0) == "contrast_possible"


def test_scale_sweep_is_monotone_and_deterministic() -> None:
    first = est.estimate_scales(
        ROWS,
        base_genesis_units=10000,
        unit_price_cents=1000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        scales=(1, 2, 5, 10),
        windows=(20,),
    )
    second = est.estimate_scales(
        ROWS,
        base_genesis_units=10000,
        unit_price_cents=1000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        scales=(1, 2, 5, 10),
        windows=(20,),
    )
    assert first == second
    counts = [entry["opportunity_sessions"] for entry in first["scales"]]
    assert counts == sorted(counts)  # 更大 genesis 不会减少机会
    assert counts[0] < counts[-1]  # 高价那只在更大 genesis 下变得可成手


def test_strength_floor_excludes_weak_candidates() -> None:
    """低于生产准入门的候选永远不会被选中 → 不构成发散机会 (R315 C2)。"""
    rows = [
        _row("2026-09-02", "600000.SH", 10.0, 0.40, blocked=True),  # 弱, 默认被排除
        _row("2026-09-03", "600001.SH", 10.0, 0.60, blocked=True),  # 达标
    ]
    base = est.session_opportunities(
        rows, nav_cents=10_000_000, portfolio_gross_cap=0.02, per_ticker_cap=0.02
    )
    days = [item["day"] for item in base["opportunity_sessions"]]
    assert days == ["2026-09-03"]
    assert base["min_trigger_strength"] == 0.50

    loosened = est.session_opportunities(
        rows,
        nav_cents=10_000_000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        min_trigger_strength=0.0,
    )
    assert [item["day"] for item in loosened["opportunity_sessions"]] == [
        "2026-09-02",
        "2026-09-03",
    ]


def test_denominator_switches_to_trading_sessions() -> None:
    """court 表只含有信号的日 → 给日历时分母改用交易日, 概率被正确压低。"""
    no_calendar = est.session_opportunities(
        ROWS, nav_cents=10_000_000, portfolio_gross_cap=0.02, per_ticker_cap=0.02
    )
    assert no_calendar["denominator"] == "candidate_days"
    assert no_calendar["sessions"] == no_calendar["candidate_days"] == 5

    universe = ["2026-08-31", "2026-09-01", "2026-09-02", "2026-09-03",
                "2026-09-04", "2026-09-05", "2026-09-08", "2026-09-09",
                "2026-09-10", "2026-09-11"]
    with_calendar = est.session_opportunities(
        ROWS,
        nav_cents=10_000_000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        session_universe=universe,
    )
    assert with_calendar["denominator"] == "trading_sessions"
    assert with_calendar["sessions"] == 10
    assert with_calendar["candidate_days"] == 5


def test_disclosure_keys_present_in_estimate() -> None:
    payload = est.estimate(
        ROWS,
        genesis_units=10000,
        unit_price_cents=1000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        windows=(20,),
    )
    for key in ("denominator", "candidate_days", "min_trigger_strength"):
        assert key in payload
