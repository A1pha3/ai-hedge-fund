"""发散机会估算器契约 (R315 C1/R315 C2/R319 C1) — 合成夹具, 零 court 表依赖 (R10 纪律)。

被验契约 (scripts/trial_adequacy_estimate):
- 发散机会 = 阻断 regime 日 × 该日**最高强度**候选在给定容量下可成手 (rank-1, 100 股);
- 默认容量 = 官方 trial CLI 的绝对 cents 常量 (min(400_000, 200_000) = 200_000),
  不随 genesis/NAV 缩放; 比例模式只能作为显式政策假设探针;
- 价格 ≤0/缺失 → 该候选不计 (不冒充可成交);
- 每会话至多计一次机会; 非阻断日不计;
- 窗口期望 = 每会话概率 × 窗口长度; 0 → structural_degeneracy, 1-4 → weak, ≥5 → contrast_possible。
"""

from __future__ import annotations

import json
import re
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
    # 但 genesis ×10 (帽 ¥20,000) 时可成手 (¥15,000 ≤ ¥20,000) → 比例探针必须递增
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
    assert payload["capacity_mode"] == "policy_assumption"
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


def test_absolute_cents_defaults_do_not_scale_with_genesis() -> None:
    """R319 C1: 官方 trial 容量是绝对分额, genesis 只影响 NAV 分录。"""
    small = est.estimate(
        ROWS,
        genesis_units=10000,
        unit_price_cents=1000,
        windows=(20,),
    )
    large = est.estimate(
        ROWS,
        genesis_units=100000,
        unit_price_cents=1000,
        windows=(20,),
    )
    for payload in (small, large):
        assert payload["capacity_mode"] == "absolute_cents"
        assert payload["cap_cents"] == 200_000
        assert payload["portfolio_cap_cents"] == 400_000
        assert payload["per_ticker_cap_cents"] == 200_000
    assert small["opportunity_sessions"] == large["opportunity_sessions"]
    assert small["opportunities_per_session"] == large["opportunities_per_session"]
    assert small["nav_cents"] != large["nav_cents"]


def test_absolute_cents_override_is_explicit() -> None:
    payload = est.estimate(
        ROWS,
        genesis_units=10000,
        unit_price_cents=1000,
        portfolio_cap_cents=3_000_000,
        per_ticker_cap_cents=1_500_000,
        windows=(20,),
    )
    assert payload["cap_cents"] == 1_500_000
    # ¥150 一手 ¥15,000 = 1,500,000 分 ≤ cap → 09-03 现在可成手
    days = {item.split()[0] for item in payload["sample"]}
    assert "2026-09-03" in days


def test_absolute_scale_sweep_is_invariant() -> None:
    first = est.estimate_scales(
        ROWS,
        base_genesis_units=10000,
        unit_price_cents=1000,
        scales=(1, 2, 5, 10),
        windows=(20,),
    )
    second = est.estimate_scales(
        ROWS,
        base_genesis_units=10000,
        unit_price_cents=1000,
        scales=(1, 2, 5, 10),
        windows=(20,),
    )
    assert first == second
    assert first["capacity_mode"] == "absolute_cents"
    assert first["cap_cents"] == 200_000
    counts = [entry["opportunity_sessions"] for entry in first["scales"]]
    assert counts == [2, 2, 2, 2]  # 容量不变 → 机会数不随 genesis 增
    assert all(entry["cap_cents"] == 200_000 for entry in first["scales"])


def test_ratio_probe_remains_explicit_policy_assumption() -> None:
    payload = est.estimate_scales(
        ROWS,
        base_genesis_units=10000,
        unit_price_cents=1000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        scales=(1, 2, 5, 10),
        windows=(20,),
    )
    assert payload["capacity_mode"] == "policy_assumption"
    counts = [entry["opportunity_sessions"] for entry in payload["scales"]]
    assert counts == sorted(counts)
    assert counts[0] < counts[-1]
    assert all(entry["capacity_mode"] == "policy_assumption" for entry in payload["scales"])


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
        windows=(20,),
    )
    for key in (
        "denominator",
        "candidate_days",
        "min_trigger_strength",
        "capacity_mode",
        "cap_cents",
        "portfolio_cap_cents",
        "per_ticker_cap_cents",
    ):
        assert key in payload


def test_default_cents_match_official_trial_cli() -> None:
    text = (SCRIPTS / "v3_trial_session.py").read_text(encoding="utf-8")
    for field_name, constant in (
        ("per_ticker_gross_cap_cents", est.DEFAULT_PER_TICKER_CAP_CENTS),
        ("portfolio_gross_cap_cents", est.DEFAULT_PORTFOLIO_CAP_CENTS),
    ):
        match = re.search(rf"{field_name}\s*=\s*(\d[\d_]*)", text)
        assert match is not None, f"{field_name} not found in official trial CLI"
        assert int(match.group(1).replace("_", "")) == constant


def test_render_discloses_capacity_mode() -> None:
    absolute = est.estimate_scales(
        ROWS, base_genesis_units=10000, unit_price_cents=1000, scales=(1,), windows=(20,)
    )
    probe = est.estimate_scales(
        ROWS,
        base_genesis_units=10000,
        unit_price_cents=1000,
        portfolio_gross_cap=0.02,
        per_ticker_cap=0.02,
        scales=(1,),
        windows=(20,),
    )
    assert "absolute_cents" in est.render(absolute)
    assert "policy_assumption" in est.render(probe)


def _write_table(path: Path) -> Path:
    path.write_text(
        "signal_date,ts_code,signal_close,trigger_strength,gate_blocked\n"
        "2026-09-02,600000.SH,10.0,0.80,True\n"
        "2026-09-03,600519.SH,150.0,0.90,True\n"
        "2026-09-08,600003.SH,12.0,0.75,True\n",
        encoding="utf-8",
    )
    return path


def _write_calendar(path: Path) -> Path:
    days = [
        "20260831", "20260901", "20260902", "20260903",
        "20260904", "20260907", "20260908", "20260909",
    ]
    path.write_text(json.dumps(days), encoding="utf-8")
    return path


def test_cli_defaults_to_absolute_cents(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(est, "DEFAULT_CALENDAR", tmp_path / "absent-calendar.json")
    table = _write_table(tmp_path / "event_table.csv")
    assert est.main(["--event-table", str(table), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["capacity_mode"] == "absolute_cents"
    assert payload["scales"][0]["cap_cents"] == 200_000
    assert len({entry["opportunity_sessions"] for entry in payload["scales"]}) == 1
    assert payload["calendar_source"] == "none"
    assert payload["scales"][0]["denominator"] == "candidate_days"


def test_cli_rejects_mixed_capacity_modes(tmp_path, capsys) -> None:
    table = _write_table(tmp_path / "event_table.csv")
    rc = est.main(
        [
            "--event-table", str(table),
            "--portfolio-cap", "0.02",
            "--per-ticker-cap", "0.02",
            "--per-ticker-cap-cents", "200000",
        ]
    )
    assert rc == 2
    assert json.loads(capsys.readouterr().out)["code"] == "mixed_capacity_modes"


def test_cli_auto_uses_default_calendar_for_trading_session_denominator(
    tmp_path, monkeypatch, capsys
) -> None:
    calendar = _write_calendar(tmp_path / "trade_calendar.json")
    monkeypatch.setattr(est, "DEFAULT_CALENDAR", calendar)
    table = _write_table(tmp_path / "event_table.csv")
    assert est.main(["--event-table", str(table), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["calendar_source"] == "default"
    assert payload["calendar_path"] == str(calendar)
    entry = payload["scales"][0]
    assert entry["denominator"] == "trading_sessions"
    # 事件表 signal_date 跨度 09-02..09-08 → 日历内 5 个交易日
    assert entry["sessions_covered"] == 5
    assert entry["candidate_days"] == 3


def test_cli_explicit_calendar_argument_wins(tmp_path, monkeypatch, capsys) -> None:
    default = _write_calendar(tmp_path / "default.json")
    explicit = _write_calendar(tmp_path / "explicit.json")
    monkeypatch.setattr(est, "DEFAULT_CALENDAR", default)
    table = _write_table(tmp_path / "event_table.csv")
    assert est.main(["--event-table", str(table), "--calendar", str(explicit), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["calendar_source"] == "argument"
    assert payload["calendar_path"] == str(explicit)


def test_cli_no_calendar_forces_candidate_day_fallback(tmp_path, monkeypatch, capsys) -> None:
    calendar = _write_calendar(tmp_path / "trade_calendar.json")
    monkeypatch.setattr(est, "DEFAULT_CALENDAR", calendar)
    table = _write_table(tmp_path / "event_table.csv")
    assert est.main(["--event-table", str(table), "--no-calendar", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["calendar_source"] == "none"
    assert payload["calendar_path"] is None
    assert payload["scales"][0]["denominator"] == "candidate_days"


def test_cli_calendar_errors_are_typed(tmp_path, monkeypatch, capsys) -> None:
    table = _write_table(tmp_path / "event_table.csv")
    missing = tmp_path / "missing.json"
    assert est.main(["--event-table", str(table), "--calendar", str(missing)]) == 3
    assert json.loads(capsys.readouterr().out)["code"] == "calendar_missing"

    broken = tmp_path / "broken.json"
    broken.write_text("{not-json", encoding="utf-8")
    assert est.main(["--event-table", str(table), "--calendar", str(broken)]) == 3
    assert json.loads(capsys.readouterr().out)["code"] == "calendar_unreadable"

    malformed = tmp_path / "malformed.json"
    malformed.write_text(json.dumps(["20260902", "bad"]), encoding="utf-8")
    assert est.main(["--event-table", str(table), "--calendar", str(malformed)]) == 3
    assert json.loads(capsys.readouterr().out)["code"] == "calendar_malformed"

    conflict = _write_calendar(tmp_path / "cal.json")
    assert (
        est.main(
            ["--event-table", str(table), "--calendar", str(conflict), "--no-calendar"]
        )
        == 2
    )
    assert json.loads(capsys.readouterr().out)["code"] == "calendar_options_conflict"
    monkeypatch.setattr(est, "DEFAULT_CALENDAR", tmp_path / "absent.json")
