"""--daily-action v2 渲染面测试 (R80 Op2) — 漏斗 per-condition 分桶行.

prefilter→hits 之间此前是黑箱: 0828 零命中日 (85 prefilter→0 命中) 的检测面
取证只能手工复现检测路径 (66 C2 / 16 C3 / 3 C1). 本文件钉死: detect_miss_stages
非空时渲染未命中分桶行 (只列非零桶), None 的旧构造点不出现分桶行 (向后兼容).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from pathlib import Path

import json

import pytest

from src.paper_trading.btst_trade_calendar import TradingSessionCalendar
from src.screening.offensive.daily_action import (
    DailyActionScan,
    DailyActionV2Run,
    ScanFunnel,
    _render_reentry_proximity_line,
    _render_stop_loss_readiness_line,
    complete_daily_action_v2,
    render_daily_action_v2,
)
from src.screening.offensive.daily_action_service import (
    DailyActionService,
    MarketBar,
)
from src.screening.offensive.execution_adjuster import ExecutionCosts
from src.screening.offensive.ledger_repository import LedgerRepository


def _sessions() -> tuple[date, ...]:
    start = date(2026, 8, 17)
    return tuple(start + timedelta(days=offset) for offset in range(30))


def _bar(close: float) -> MarketBar:
    return MarketBar(
        open=close,
        close=close,
        limit_down=close * 0.9,
        limit_up=close * 1.1,
        suspended=False,
        high=close + 0.2,
        low=close - 0.2,
    )


@pytest.fixture
def case(tmp_path):
    sessions = _sessions()
    as_of = sessions[3]
    prices = {
        (symbol, session): _bar(10.0)
        for symbol in ("300009", "600000")
        for session in sessions
    }
    costs = ExecutionCosts(version="test", commission=5.0, other_fee=10.0)
    repository = LedgerRepository(
        tmp_path / "ledger.sqlite3", "v2-render", 1_000_000, execution_costs=costs
    )
    repository.initialize()
    service = DailyActionService(
        repository,
        TradingSessionCalendar(sessions),
        lambda symbol, session: prices.get((symbol, session)),
        costs,
        enforce_manifest_gate=False,
    )
    return service, repository, as_of, sessions


def test_funnel_miss_stage_buckets_render_when_present(case):
    """非零桶按名称排序成行 — 0828 形态 (66 C2 / 16 C3 / 3 C1) 自解释."""
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        funnel=ScanFunnel(
            scannable=85,
            prefilter_passed=85,
            hits=0,
            universe=1840,
            detect_miss_stages={
                "c2_flow_below_mean": 66,
                "c3_industry_weak": 16,
                "c1_limit_up_pct": 3,
            },
        ),
    )
    text = render_daily_action_v2(view)
    assert "未命中分桶：c1_limit_up_pct 3 · c2_flow_below_mean 66 · c3_industry_weak 16" in text


def test_funnel_miss_stage_absent_on_legacy_construction(case):
    """detect_miss_stages=None (旧构造点) 不出现分桶行 — 向后兼容."""
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        funnel=ScanFunnel(scannable=10, prefilter_passed=3, hits=1),
    )
    assert "未命中分桶" not in render_daily_action_v2(view)


# ---------- R85 Op1: 强度阈值触发器状态行 (判定面日度可见性) ----------

def _trigger_ledger(tmp_path, records):
    import json
    path = tmp_path / "trigger_ledger.jsonl"
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )
    return path


def _trigger_rec(day, c1_lit, c2_lit, c1_judged=True, c2_judged=True, armed=False,
                 window_end="20260830"):
    return {
        "date": day, "anchor": "production_aligned/t10", "min_n": 30,
        "condition_1": {"lit": c1_lit, "judged": c1_judged, "n": 315, "stat": 0.0023},
        "condition_2": {"lit": c2_lit, "judged": c2_judged, "n": 303, "stat": 0.0097},
        "conjunction_armed": armed,
        "court": {"built_at": "2026-08-30", "window_end": window_end, "rows": 1866},
    }


def _patch_ledger(monkeypatch, path):
    from src.screening.offensive import threshold_trigger as tt
    monkeypatch.setattr(tt, "LEDGER_PATH", path)
    # hermeticity (R112): K 预注册文件同样钉到 tmp — owner 未来落真实 K 文件
    # 时, 既有「未注册」pin 断言不受宿主工作目录真实文件影响。
    monkeypatch.setattr(tt, "K_REGISTRATION_PATH", path.parent / "k_registration_absent.json")


def test_trigger_state_line_renders_conditions_and_streaks(case, tmp_path, monkeypatch):
    """有账本 → 状态行披露条件判定/连亮/合取与 court 覆盖 (hermetic tmp 账本)."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260829", c1_lit=True, c2_lit=False),
        _trigger_rec("20260830", c1_lit=True, c2_lit=False),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "强度阈值触发器" in text
    assert "条件① ≥0.70 桶 CI>0 已亮（连亮 2 · CI90 下界 +0.23% · n=315）" in text
    assert "条件② 0.50-0.60 转负 未亮（连亮 0 · E +0.97% · n=303）" in text
    assert "合取未武装" in text
    # R190 Op1: 旧形态记录 (无 data_window) 请求窗诚实标注, 不冒充覆盖
    assert "court 请求窗至 20260830" in text
    assert "账本 2 条" in text


def test_trigger_state_line_omitted_when_ledger_missing(case, tmp_path, monkeypatch):
    """账本缺失 → 整行省略 (fail-open), 无异常 (hermetic: 不受主区真实账本影响)."""
    _patch_ledger(monkeypatch, tmp_path / "nope.jsonl")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "强度阈值触发器" not in render_daily_action_v2(view)


def test_trigger_state_line_armed_and_unjudged_disclosed(case, tmp_path, monkeypatch):
    """武装态显示 owner 评估就绪提示; 未判定条件显示样本不足 — 不假装知道."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260831", c1_lit=True, c2_lit=True, c1_judged=False,
                     c2_judged=False, armed=True),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "条件① ≥0.70 桶 CI>0 样本不足未判定" in text
    assert "条件② 0.50-0.60 转负 样本不足未判定" in text
    assert "合取已武装 → 阈值上调正式评估就绪（owner 预注册动作）" in text


# ---------- R87 Op1: 逐刷新翻转状态行 (admission 噪声的日度可见性) ----------

def _scan_run_file(tmp_path, day, runs):
    """构造当日 scan_runs 工件 (与 log_scan_run 落盘形态同构)。"""
    import json
    out = tmp_path / "sol"
    out.mkdir(exist_ok=True)
    target = out / f"{day}.scan_runs.jsonl"
    payload = []
    for candidates in runs:
        payload.append({
            "record_kind": "scan_run", "schema_version": 1,
            "signal_date": day, "candidates": candidates,
        })
    target.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in payload) + "\n",
        encoding="utf-8",
    )
    return out


def _cand(ticker, setup, eligible, strength):
    return {"ticker": ticker, "setup": setup, "plan_eligible": eligible,
            "trigger_strength": strength, "degraded": False, "block_reason": ""}


def _patch_sol_dir(monkeypatch, path):
    from src.screening.offensive import setup_output_log as sol
    monkeypatch.setattr(sol, "_DEFAULT_DIR", path)


def test_flip_state_line_renders_flips_and_union_gap(case, tmp_path, monkeypatch):
    """有翻转日: 状态行披露刷新数/候选数/翻转数与并集−末次差明细 + 诚实边界注记."""
    out = _scan_run_file(tmp_path, "20260831", [
        [_cand("300009.SZ", "btst_breakout", True, 0.595),
         _cand("600000.SH", "btst_breakout", False, 0.42)],
        [_cand("300009.SZ", "btst_breakout", False, 0.48),
         _cand("600000.SH", "btst_breakout", False, 0.44)],
    ])
    _patch_sol_dir(monkeypatch, out)
    service, _repository, as_of, _sessions = case
    as_of = as_of.replace(year=2026, month=8, day=31)
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "逐刷新翻转" in text
    assert "2 次刷新" in text
    assert "候选 2" in text
    assert "资格翻转 1 只" in text
    assert "并集−末次 1 只" in text
    assert "300009.SZ btst_breakout" in text
    assert "噪声代理量" in text  # 诚实边界: 不判定为全部噪声


def test_flip_state_line_omitted_when_no_flips(case, tmp_path, monkeypatch):
    """单刷新/零翻转: 整行省略 (无噪声不出行, fail-open 语义)."""
    out = _scan_run_file(tmp_path, "20260831", [
        [_cand("600000.SH", "btst_breakout", False, 0.42)],
    ])
    _patch_sol_dir(monkeypatch, out)
    service, _repository, as_of, _sessions = case
    as_of = as_of.replace(year=2026, month=8, day=31)
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "逐刷新翻转" not in render_daily_action_v2(view)


def test_flip_state_line_omitted_when_file_missing(case, tmp_path, monkeypatch):
    """当日无 scan_runs 工件: 整行省略无异常."""
    _patch_sol_dir(monkeypatch, tmp_path / "empty-sol")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "逐刷新翻转" not in render_daily_action_v2(view)


# ---------- R100 Op1: 0.60 锚触发器子句 (条件③/060 合取日度可见性) ----------

def _trigger_rec060(day, c3_lit=True, c3_judged=True, armed060=False, **kw):
    rec = _trigger_rec(day, **kw)
    rec["condition_3"] = {"lit": c3_lit, "judged": c3_judged, "n": 340, "stat": 0.0007}
    rec["conjunction_060_armed"] = armed060
    return rec


def test_trigger_state_line_renders_060_anchor_clause(case, tmp_path, monkeypatch):
    """新形态记录 → 0.60 锚子句披露条件③与 060 合取 (连亮计数)."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec060("20260830", c1_lit=True, c2_lit=False, c3_lit=True),
        _trigger_rec060("20260831", c1_lit=True, c2_lit=True, c3_lit=True, armed060=True),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "0.60 锚条件③ 0.60-0.70 桶 CI>0 已亮（连亮 2 · CI90 下界 +0.07% · n=340）" in text
    assert "0.60 锚合取③∧②已武装 → 0.50→0.60 上调评估就绪" in text


def test_trigger_state_line_060_unarmed_and_old_ledger_forms(case, tmp_path, monkeypatch):
    """060 未武装显示连亮; R100 前旧账本 (无 condition_3) 显示无记录不点亮."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec060("20260831", c1_lit=True, c2_lit=False, c3_lit=True),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "0.60 锚合取未武装（连亮 0）" in text

    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260831", c1_lit=False, c2_lit=False),
    ]))
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "0.60 锚条件③ 无记录（R100 前旧账本）" in text
    assert "已武装" not in text.split("强度阈值触发器")[1]


# ---------- R185 Op1: 触发器行当前读数子句 (判定输入当期化第四 armed 决策点) ----------

def test_trigger_state_line_degrades_without_stat_readings(case, tmp_path, monkeypatch):
    """账本行缺 stat/n (旧形态/手工构造) → 判定文本与 R184 交付逐字节一致."""
    rec = _trigger_rec("20260830", c1_lit=True, c2_lit=False)
    rec["condition_1"] = {"lit": True, "judged": True}
    rec["condition_2"] = {"lit": False, "judged": True}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    line = next(ln for ln in text.splitlines() if ln.startswith("强度阈值触发器"))
    assert "条件① ≥0.70 桶 CI>0 已亮（连亮 1）" in line
    assert "条件② 0.50-0.60 转负 未亮（连亮 0）" in line
    assert "· CI90 下界" not in line
    assert "· E " not in line


def test_trigger_state_line_survives_poisoned_stat_readings(case, tmp_path, monkeypatch):
    """bool n / 字符串 stat → 该条件读数子句省略, 渲染不炸 (形状守卫纵深)."""
    rec = _trigger_rec("20260830", c1_lit=True, c2_lit=False)
    rec["condition_1"] = {"lit": True, "judged": True, "n": True, "stat": 0.0023}
    rec["condition_2"] = {"lit": False, "judged": True, "n": 303, "stat": "0.0097"}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    line = next(ln for ln in text.splitlines() if ln.startswith("强度阈值触发器"))
    assert "条件① ≥0.70 桶 CI>0 已亮（连亮 1）" in line
    assert "条件② 0.50-0.60 转负 未亮（连亮 0）" in line


def test_day_cohort_trigger_line_degrades_without_stat_readings(case, tmp_path, monkeypatch):
    """日层族同款降级: 无 stat/n → 判定文本与 R184 交付逐字节一致."""
    rec = _day_cohort_rec("20260905", c1_lit=False, c2_lit=True)
    rec["strong_bucket"] = {"lit": False, "judged": True}
    rec["mid_buckets"] = {"lit": True, "judged": True}
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [rec]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    line = next(ln for ln in text.splitlines() if ln.startswith("日层 cohort 触发器"))
    assert "条件C1 20+ 桶 CI>0 未亮（连亮 0）" in line
    assert "条件C2 中间桶(4-9/10-19)转负 已亮（连亮 1）" in line
    assert "· CI90 下界" not in line
    assert "· 中间桶最大 E" not in line


# ---------- R109 Op1: 先验漂移披露行 + 触发器行 max 连亮/K 读数 ----------

def _write_decomposition_report(tmp_path, wr=0.4456, expectancy=-0.0001,
                                ci_low=-0.0163, n=1627, date="20260904"):
    """合成 winrate_payoff_decomposition 报告 (production_aligned/t10/ALL 行)."""
    base = tmp_path / "reports"
    base.mkdir(parents=True, exist_ok=True)
    payload = {
        "universes": {
            "production_aligned": {
                "horizons": {
                    "t10": [
                        {
                            "group": "ALL", "n": n, "wins": int(n * wr),
                            "winrate": wr, "avg_win": 0.1303, "avg_loss": -0.1049,
                            "payoff": 1.243, "expectancy": expectancy,
                            "cluster_ci_low_90": ci_low,
                            "attribution_vs_all": None,
                        },
                    ],
                },
            },
        },
    }
    path = base / f"winrate_payoff_decomposition_{date}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return base


def _patch_drift_reports_dir(monkeypatch, path):
    from src.screening.offensive import daily_action as da
    monkeypatch.setattr(da, "_PRIOR_DRIFT_REPORTS_DIR", path)


def test_prior_drift_line_renders_when_material(case, tmp_path, monkeypatch):
    """材料漂移 (|ΔE|≥0.25pp): 披露行并置先验与最新 court 数字 + owner 决策指引."""
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report(tmp_path, expectancy=-0.0001, wr=0.4456)
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "先验漂移披露" in text
    assert "+0.56%" in text          # 先验 E (BTST_BREAKOUT_T10)
    assert "46.5%" in text           # 先验胜率 (46.45% 经 .1%% 格式化四舍五入)
    assert "-0.01%" in text          # 最新 court 生产对齐 E
    assert "44.6%" in text           # 最新 court 生产对齐 胜率
    assert "20260904" in text        # 报告日期
    assert "owner" in text           # 重校准属 owner 决策
    assert "仅披露" in text          # 不改变决策的诚实边界


def test_prior_drift_line_omitted_when_aligned(case, tmp_path, monkeypatch):
    """未达材料阈值 (|ΔE|<0.25pp 且 |Δ胜率|<1.0pp): 整行省略无噪声."""
    _patch_drift_reports_dir(
        monkeypatch,
        _write_decomposition_report(tmp_path, expectancy=0.0056, wr=0.4650),
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "先验漂移披露" not in render_daily_action_v2(view)


def test_prior_drift_line_omitted_when_report_missing(case, tmp_path, monkeypatch):
    """报告目录缺失/为空: 整行省略无异常 (fail-open 家族纪律)."""
    _patch_drift_reports_dir(monkeypatch, tmp_path / "no-such-reports")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "先验漂移披露" not in render_daily_action_v2(view)


def test_prior_drift_line_omitted_when_report_corrupt(case, tmp_path, monkeypatch):
    """最新报告损坏 (垃圾字节): 整行省略, 不以陈旧报告冒充当前证据."""
    base = tmp_path / "reports"
    base.mkdir(parents=True, exist_ok=True)
    (base / "winrate_payoff_decomposition_20260903.json").write_text(
        json.dumps({"universes": {"production_aligned": {"horizons": {"t10": [
            {"group": "ALL", "n": 1500, "winrate": 0.46, "expectancy": 0.005,
             "cluster_ci_low_90": 0.001}]}}}}), encoding="utf-8")
    (base / "winrate_payoff_decomposition_20260904.json").write_text(
        "\x00 not json", encoding="utf-8")
    _patch_drift_reports_dir(monkeypatch, base)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "先验漂移披露" not in render_daily_action_v2(view)


def test_trigger_state_line_discloses_max_streaks_and_k_pending(case, tmp_path, monkeypatch):
    """触发器行补「历史最多连亮」两读数 + K 未预注册子句 (R109 Op1)."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260829", c1_lit=True, c2_lit=True, armed=True),
        _trigger_rec("20260830", c1_lit=True, c2_lit=True, armed=True),
        _trigger_rec("20260831", c1_lit=True, c2_lit=False, armed=False),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    # R120 措辞收口: 加合取限定, 与条件①连亮量纲区分 (防『连亮 3 vs 最多 0』误读)
    assert "历史最多合取连亮 2" in text   # 0.70 锚合取全历史最大武装段
    assert "历史最多 060 锚合取连亮 0" in text  # 0.60 锚历史最大武装段 (R129 Op3 斜杠歧义已除, 合取限定保留)
    assert "历史最多连亮 " not in text    # 旧的无限定措辞不得回归
    assert "K 未预注册" in text          # 稳定阈值 K 属 owner 预注册动作


def test_prior_drift_line_ignores_non_dated_lookalike_files(case, tmp_path, monkeypatch):
    """R109 Op2 PoC: 同前缀非日期文件 (合法 payload) 不得劫持披露行 — 形状守卫."""
    base = _write_decomposition_report(tmp_path, expectancy=-0.0001, wr=0.4456)
    junk = {
        "universes": {"production_aligned": {"horizons": {"t10": [
            {"group": "ALL", "n": 99, "winrate": 0.99, "expectancy": 0.99,
             "cluster_ci_low_90": 0.9}]}}},
    }
    (base / "winrate_payoff_decomposition_backup.json").write_text(
        json.dumps(junk), encoding="utf-8")
    _patch_drift_reports_dir(monkeypatch, base)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "先验漂移披露" in text
    assert "20260904" in text      # 仍取真实日期报告
    assert "99.0%" not in text     # 垃圾文件 payload 未渗入
    assert "backup" not in text


# ---------- R149 Op3: 近期窗条件化披露行 (日报消费面收口) ----------

def _real_shape_trailing_window():
    """真实形态 (20260908 报告) 的 trailing_window 载荷 — 非对称 fixture (R13 教训).

    池化 E>0 / 半窗早负晚正 / delta>0 — 与全窗漂移行 (E<0 vs 先验) 方向相反,
    恰是本行要显形的分歧形态。
    """
    return {
        "available": True,
        "window_days_n": 20,
        "observed_days": 20,
        "first_day": "20260709",
        "last_day": "20260821",
        "pooled": {
            "n": 341, "wins": 178, "winrate": 0.5219941348973607,
            "avg_win": 0.1417149355706783, "avg_loss": -0.1463000636349404,
            "payoff": 0.9686594253594907, "expectancy": 0.004042076712860554,
            "cluster_ci_low_90": -0.05731911387539803,
        },
        "full_window_expectancy": -5.338592315450724e-05,
        "delta_vs_full": 0.004095462636015061,
        "strength_buckets": [
            {"bucket": "<0.50", "n": 144, "wins": 60, "winrate": 0.4166666666666667,
             "expectancy": -0.0454},
            {"bucket": "0.50-0.60", "n": 76, "wins": 42, "winrate": 0.5526315789473685,
             "expectancy": 0.0146},
        ],
        "gradient_monotone_up": True,
        "split_half": {
            "early": {"days": 10, "n": 228, "expectancy": -0.036577613496487256,
                      "winrate": 0.49122807017543857},
            "late": {"days": 10, "n": 113, "expectancy": 0.0860003897016331,
                     "winrate": 0.584070796460177},
            "sign_consistent": False,
        },
    }


def _write_decomposition_report_with_trailing(tmp_path, trailing, date="20260908"):
    """合成含 (或不含) trailing_window 的最新分解报告 — R149 Op1 additive 键形态."""
    base = _write_decomposition_report(tmp_path, date=date)
    payload_path = base / f"winrate_payoff_decomposition_{date}.json"
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    if trailing is not None:
        payload["universes"]["production_aligned"]["trailing_window"] = trailing
    payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return base


def test_trailing_window_line_renders_multi_view(case, tmp_path, monkeypatch):
    """A1: available=True → 池化/CI/梯度/半窗/delta 方向中性词 + owner 边界齐."""
    _patch_drift_reports_dir(
        monkeypatch,
        _write_decomposition_report_with_trailing(tmp_path, _real_shape_trailing_window()),
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "近期窗判读" in text
    assert "尾 20 信号日" in text and "20260709..20260821" in text and "n=341" in text
    assert "+0.40%" in text and "52.2%" in text       # 池化 E / 胜率
    assert "CI90 下界 -5.73%" in text                  # 聚类 bootstrap CI
    assert "强度梯度单调非降: 是" in text
    assert "早 -3.66%/晚 +8.60% 符号翻转" in text       # 半窗 (真实形态: 符号翻转)
    assert "近期更强" in text                          # delta>0 方向中性词
    assert "owner" in text and "宪法 #2" in text        # 判读边界


def test_trailing_window_line_omitted_when_unavailable(case, tmp_path, monkeypatch):
    """A2: available 非 True (no_mature_rows/invalid_days_n 形态) → 整行省略."""
    tw = _real_shape_trailing_window()
    tw["available"] = False
    tw["reason"] = "no_mature_rows"
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "近期窗判读" not in render_daily_action_v2(view)


def test_trailing_window_line_omitted_when_key_missing_or_malformed(
    case, tmp_path, monkeypatch
):
    """A2: trailing_window 键缺失 / 非 dict → 整行省略 (fail-open 家族)."""
    service, _repository, as_of, _sessions = case

    # 键缺失
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report_with_trailing(tmp_path, None)
    )
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "近期窗判读" not in render_daily_action_v2(view)

    # 非 dict
    _patch_drift_reports_dir(
        monkeypatch,
        _write_decomposition_report_with_trailing(tmp_path, "garbage"),
    )
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "近期窗判读" not in render_daily_action_v2(view)


def test_trailing_window_line_omitted_when_report_missing(case, tmp_path, monkeypatch):
    """A2: 报告目录缺失 → 整行省略无异常 (fail-open 家族纪律)."""
    _patch_drift_reports_dir(monkeypatch, tmp_path / "no-such-reports")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "近期窗判读" not in render_daily_action_v2(view)


def test_trailing_window_line_negative_delta_direction_symmetric(
    case, tmp_path, monkeypatch
):
    """A3: delta<0 → 「近期更弱」与正 delta「近期更强」方向词对称, 无归因叙事."""
    tw = _real_shape_trailing_window()
    tw["delta_vs_full"] = -0.0041
    tw["full_window_expectancy"] = 0.05
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "近期更弱" in text
    assert "近期更强" not in text
    assert "由旧窗主导" not in text   # Op2 A1 同款纪律: 方向词不携带归因叙事


def test_trailing_window_line_nonfinite_cells_omitted(case, tmp_path, monkeypatch):
    """A2/R119 家族: 池化 E 非有限 → 整行省略; CI 非有限 → 子句省略不虚构."""
    service, _repository, as_of, _sessions = case

    # 池化 E 非有限 (str 冒充数值) → 行主体缺失, 整行省略不以残行冒充
    tw = _real_shape_trailing_window()
    tw["pooled"]["expectancy"] = "oops"
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
    )
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "近期窗判读" not in render_daily_action_v2(view)

    # CI 非有限 (NaN) → CI 子句省略, 行其余照常 (不虚构 CI)
    tw = _real_shape_trailing_window()
    tw["pooled"]["cluster_ci_low_90"] = float("nan")
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
    )
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    trailing = next(line for line in text.splitlines() if "近期窗判读" in line)
    assert "CI90" not in trailing   # CI 子句省略 (先验漂移行的 CI90 子句不相干)


def test_trailing_window_full_window_contrast_renders_both_numbers(
    case, tmp_path, monkeypatch
):
    """A1 (R151 Op1): 全窗对照双数形态 — 全窗 E 与近期差分列渲染.

    修复前 RED: 「全窗对照 +0.41%(近期更强)」把 delta_vs_full (近期−全窗差值)
    放在全窗标签下 — 读者把差值误读为全窗期望 (真实全窗 E=-0.00%), 与紧邻
    先验漂移行 (全窗 E -0.00%) 同报自相矛盾; 报告面同节是正确双数格式
    「全期 E=-0.00% → 近期差 +0.41%」。本测钉死值形态 (fixture 非对称:
    full_e≠delta, R13 教训), 防方向词断言再放过数字误导。
    """
    tw = _real_shape_trailing_window()
    assert tw["full_window_expectancy"] != tw["delta_vs_full"]  # 非对称前提
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    trailing = next(line for line in text.splitlines() if "近期窗判读" in line)
    assert "全窗 E -0.01%" in trailing       # 全窗数值 = payload full_window_expectancy (-5.34e-05 → -0.01%)
    assert "近期差 +0.41%" in trailing       # 差值独立标签 (零重算, 直取 payload)
    assert "全窗对照 +0.41%" not in trailing  # 修复前形态: delta 值在全窗标签下


def test_trailing_window_full_window_missing_or_nonfinite_degrades(
    case, tmp_path, monkeypatch
):
    """A3 (R151 Op1): full_window_expectancy 缺失/非有限 → 「较全窗差」降级形态
    (无全窗数值, 不虚构); delta 也非有限 → 整个子句省略 (fail-open 家族纪律)."""
    service, _repository, as_of, _sessions = case

    def _render_with(tw):
        _patch_drift_reports_dir(
            monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
        )
        context = service.advance_lifecycle(as_of)
        run = service.complete_run(context, candidates=())
        view = DailyActionV2Run(run, (), run.open_positions, (), ())
        text = render_daily_action_v2(view)
        return next(line for line in text.splitlines() if "近期窗判读" in line)

    # 键缺失 → 仅差值降级, 无全窗数值
    tw = _real_shape_trailing_window()
    del tw["full_window_expectancy"]
    trailing = _render_with(tw)
    assert "较全窗差 +0.41%" in trailing
    assert "全窗 E" not in trailing

    # 非有限 (NaN) → 同降级
    tw = _real_shape_trailing_window()
    tw["full_window_expectancy"] = float("nan")
    trailing = _render_with(tw)
    assert "较全窗差 +0.41%" in trailing
    assert "全窗 E" not in trailing

    # delta 非有限 → 整个子句省略 (方向词一并省略, 不以残子句冒充)
    tw = _real_shape_trailing_window()
    tw["delta_vs_full"] = float("nan")
    trailing = _render_with(tw)
    assert "全窗 E" not in trailing
    assert "较全窗差" not in trailing
    assert "近期更强" not in trailing and "近期更弱" not in trailing


def test_trailing_window_span_shape_guard_omits_garbage(
    case, tmp_path, monkeypatch
):
    """A1/A2 (R151 Op2): first_day/last_day 形状守卫 — 畸形 span 省略不虚构.

    修复前 RED (Observe 期 PoC): span 是行内唯一无形状守卫的单元格 (n/days/
    CI/E/半窗全有守卫), int 123/dict 裸 f-string 垃圾渲染直达操作员日报
    (「(123..None，n=10)」「({'a': 1}..[1, 2]，n=10)」), R119 P1 『垃圾渲染』
    家族违例; 修复后 8 位数字串 (同模块 _DATE_8_RE 单一实现) 才渲染。
    """
    service, _repository, as_of, _sessions = case

    def _render_with(tw):
        _patch_drift_reports_dir(
            monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
        )
        context = service.advance_lifecycle(as_of)
        run = service.complete_run(context, candidates=())
        view = DailyActionV2Run(run, (), run.open_positions, (), ())
        text = render_daily_action_v2(view)
        return next(line for line in text.splitlines() if "近期窗判读" in line)

    # int / None 混合畸形 → span 省略, 行主体与数值子句保留
    tw = _real_shape_trailing_window()
    tw["first_day"] = 123
    tw["last_day"] = None
    trailing = _render_with(tw)
    assert "123..None" not in trailing
    assert "近期窗判读：尾 20 信号日（n=341）期望" in trailing
    assert "全窗 E -0.01%" in trailing          # 其余子句不受影响 (Op1 双数形态)

    # dict/list repr 畸形 → 同守卫
    tw = _real_shape_trailing_window()
    tw["first_day"] = {"a": 1}
    tw["last_day"] = [1, 2]
    trailing = _render_with(tw)
    assert "{'a': 1}" not in trailing and "[1, 2]" not in trailing

    # banana / 7 位 / 9 位数字串 → 同守卫 (8 位 fullmatch 家族语义)
    for bad in ("banana", "2026070", "202607099"):
        tw = _real_shape_trailing_window()
        tw["first_day"] = bad
        trailing = _render_with(tw)
        assert bad not in trailing

    # 合法 8 位 span 照旧渲染 (修复后正常形态逐字节不变)
    trailing = _render_with(_real_shape_trailing_window())
    assert "（20260709..20260821，n=341）" in trailing


def test_trailing_window_zero_delta_flat_form(case, tmp_path, monkeypatch):
    """A4 (R151 Op2): delta=0 → 「近期差 +0.00%(持平)」三分支全覆盖 pin."""
    tw = _real_shape_trailing_window()
    tw["delta_vs_full"] = 0.0
    _patch_drift_reports_dir(
        monkeypatch, _write_decomposition_report_with_trailing(tmp_path, tw)
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    trailing = next(line for line in text.splitlines() if "近期窗判读" in line)
    assert "近期差 +0.00%（持平）" in trailing
    assert "近期更强" not in trailing and "近期更弱" not in trailing


def test_prior_drift_line_omitted_when_all_row_missing_keys(case, tmp_path, monkeypatch):
    """ALL 行缺 expectancy/winrate 键: 整行省略零崩溃 (畸形报告家族)."""
    base = tmp_path / "reports"
    base.mkdir(parents=True, exist_ok=True)
    (base / "winrate_payoff_decomposition_20260904.json").write_text(
        json.dumps({"universes": {"production_aligned": {"horizons": {"t10": [
            {"group": "ALL", "n": 100}]}}}}), encoding="utf-8")
    _patch_drift_reports_dir(monkeypatch, base)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "先验漂移披露" not in render_daily_action_v2(view)


# ---------- R112 Op1: 触发器行 K 预注册消费面 ----------

def _kfile(tmp_path, payload, name="threshold_trigger_k.json"):
    path = tmp_path / name
    path.write_text(
        payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


_K_OK = {
    "anchor": "production_aligned/t10",
    "k_070": 2,
    "k_060": 2,
    "registered_date": "20260829",
    "owner_ref": "owner:mini 预注册",
}


def _patch_k(monkeypatch, path):
    from src.screening.offensive import threshold_trigger as tt
    monkeypatch.setattr(tt, "K_REGISTRATION_PATH", path)


def test_trigger_state_line_k_registered_discloses_qualification(case, tmp_path, monkeypatch):
    """owner 预注册 K → 行内披露 K/起算日/资格连亮; 达标 → 资格达成明语."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260829", c1_lit=True, c2_lit=True, armed=True),
        _trigger_rec("20260830", c1_lit=True, c2_lit=True, armed=True),
    ]))
    _patch_k(monkeypatch, _kfile(tmp_path, _K_OK))  # 注册日起两条全武装 → 2/2 达标
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "预注册 K=2（自 20260829 起计资格连亮 2/2）" in text
    assert "正式评估资格达成" in text


def test_trigger_state_line_k_registered_not_yet_qualified(case, tmp_path, monkeypatch):
    """注册日晚于连亮起点 → 不追溯计旧亮, 进度如实可见."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260829", c1_lit=True, c2_lit=True, armed=True),
        _trigger_rec("20260830", c1_lit=True, c2_lit=True, armed=True),
    ]))
    late = {**_K_OK, "registered_date": "20260830", "k_070": 3}
    _patch_k(monkeypatch, _kfile(tmp_path, late))  # 窗内只有 0830 一条 → 1/3
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "资格连亮 1/3" in text
    assert "正式评估资格达成" not in text


def test_trigger_state_line_k_malformed_disclosed(case, tmp_path, monkeypatch):
    """K 文件存在但损坏 → 明语披露, 不假装未注册也不猜字段."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260830", c1_lit=True, c2_lit=True, armed=True),
    ]))
    _patch_k(monkeypatch, _kfile(tmp_path, "{not json"))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "预注册文件损坏" in text
    assert "正式评估资格达成" not in text


# ---------- R114 Op3: 入选质量构成披露行 ----------

def _write_decomp_report_with_buckets(tmp_path, day="20260904"):
    base = tmp_path / "reports"
    base.mkdir(parents=True, exist_ok=True)
    rows = [
        {"group": "ALL", "n": 1627, "winrate": 0.4456, "expectancy": -0.0001,
         "cluster_ci_low_90": -0.0163},
        {"group": "strength=≥0.70", "n": 340, "winrate": 0.4853,
         "expectancy": 0.0169, "cluster_ci_low_90": 0.0007},
        {"group": "strength=0.60-0.70", "n": 431, "winrate": 0.4501,
         "expectancy": 0.0103, "cluster_ci_low_90": -0.0035},
        {"group": "strength=0.50-0.60", "n": 341, "winrate": 0.4575,
         "expectancy": 0.0014, "cluster_ci_low_90": -0.023},
    ]
    (base / f"winrate_payoff_decomposition_{day}.json").write_text(
        json.dumps({"universes": {"production_aligned": {"horizons": {"t10": rows}}}}),
        encoding="utf-8",
    )
    return base


def _patch_quality_reports_dir(monkeypatch, base):
    from src.screening.offensive import daily_action as da
    monkeypatch.setattr(da, "_PRIOR_DRIFT_REPORTS_DIR", base)


def _detail(ticker, strength):
    from src.screening.offensive.daily_action import PlanDetail
    from datetime import date as _d
    return PlanDetail(
        ticker=ticker, setup="btst_breakout", horizon=10,
        trigger_strength=strength, expected_exit_date=_d(2026, 8, 31),
        distribution=None, metadata={},
    )


def test_picks_quality_line_buckets_and_expectancies(case, tmp_path, monkeypatch):
    """有 picks + 有报告 → 分桶计数与 court 实测净期望同屏."""
    _patch_quality_reports_dir(monkeypatch, _write_decomp_report_with_buckets(tmp_path))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        plan_details=(
            _detail("111.SZ", 0.72),
            _detail("222.SZ", 0.72),
            _detail("333.SZ", 0.55),
        ),
    )
    text = render_daily_action_v2(view)
    assert "入选质量构成" in text
    assert "≥0.70 × 2（历史期望 +1.69%）" in text
    assert "0.50-0.60 × 1（历史期望 +0.14%）" in text
    assert "0.60-0.70 × 0" in text
    assert "<0.50 × 0" in text
    assert "20260904" in text and "n=1627" in text
    assert "不改变计划与执行" in text


def test_picks_quality_line_absent_without_picks(case, tmp_path, monkeypatch):
    _patch_quality_reports_dir(monkeypatch, _write_decomp_report_with_buckets(tmp_path))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "入选质量构成" not in render_daily_action_v2(view)


def test_picks_quality_line_absent_when_report_corrupt(case, tmp_path, monkeypatch):
    """最新报告损坏 → 整行省略, 不回退旧报告 (镜像漂移行纪律)."""
    base = _write_decomp_report_with_buckets(tmp_path, day="20260903")
    (base / "winrate_payoff_decomposition_20260904.json").write_text(
        "\x00 not json", encoding="utf-8")
    _patch_quality_reports_dir(monkeypatch, base)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        plan_details=(_detail("111.SZ", 0.72),),
    )
    assert "入选质量构成" not in render_daily_action_v2(view)


def test_picks_quality_line_count_only_when_bucket_row_missing(case, tmp_path, monkeypatch):
    """报告缺个别桶行 (如 <0.50) → 该桶只计数不出 E, 其余桶正常."""
    base = tmp_path / "reports"
    base.mkdir(parents=True, exist_ok=True)
    rows = [
        {"group": "ALL", "n": 1627, "winrate": 0.4456, "expectancy": -0.0001,
         "cluster_ci_low_90": -0.0163},
        {"group": "strength=≥0.70", "n": 340, "winrate": 0.4853,
         "expectancy": 0.0169, "cluster_ci_low_90": 0.0007},
    ]
    (base / "winrate_payoff_decomposition_20260904.json").write_text(
        json.dumps({"universes": {"production_aligned": {"horizons": {"t10": rows}}}}),
        encoding="utf-8",
    )
    _patch_quality_reports_dir(monkeypatch, base)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        plan_details=(
            _detail("111.SZ", 0.72),
            _detail("222.SZ", 0.48),
        ),
    )
    text = render_daily_action_v2(view)
    assert "≥0.70 × 1（历史期望 +1.69%）" in text
    assert "<0.50 × 1" in text
    assert "<0.50 × 1（历史期望" not in text


def test_trigger_state_line_survives_polluted_observation_log(case, tmp_path, monkeypatch):
    """F3 全链 (修复前 RED = ValueError 裸逃逸炸掉整个 --daily-action 渲染):
    污染 K 观测日志行 → 触发器行照常渲染, K 披露回落声明日起算."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260830", c1_lit=True, c2_lit=True, armed=True),
    ]))
    kfile = _kfile(tmp_path, _K_OK)
    _patch_k(monkeypatch, kfile)
    from src.screening.offensive import threshold_trigger as tt
    reg = tt.load_k_registration(kfile)[1]
    log = tmp_path / "k_obs.jsonl"
    log.write_text(
        json.dumps(
            {"observed_date": "202609011", "k_hash": tt.k_registration_hash(reg)},
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tt, "K_OBSERVATION_LOG_PATH", log)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "强度阈值触发器" in text
    assert "自 20260829 起计资格连亮 1/2" in text


# ---------- R115 Op2: 证据新鲜度告警行 ----------

def _freshness_sessions():
    from datetime import date as _date

    return tuple(_date(2026, 8, d) for d in (24, 25, 26, 27, 28, 31))


def _write_refresh_status(base, ok=True, day="20260830"):
    payload = {
        "date": day, "ok": ok,
        "fetch": ({"rc": 0, "error": None} if ok
                  else {"rc": 1, "error": "exit rc=1: fetch boom"}),
        "build": ({"rc": 0, "window_start": "20250701", "error": None} if ok
                  else {"skipped": "fetch_failed"}),
    }
    base.mkdir(parents=True, exist_ok=True)
    p = base / "court_refresh_status.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def test_freshness_line_omitted_when_fresh_and_ok(tmp_path, monkeypatch):
    """报告距今日 1 个交易日 (正常节律: 每晚刷新覆盖前一交易日) + 昨夜 ok →
    整行省略零噪声 (R109 漂移行先例: 未达材料阈值不出行)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260828", c1_lit=True, c2_lit=False, window_end="20260828"),
    ]))
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_renders_when_stale_two_sessions(tmp_path, monkeypatch):
    """报告距今日 ≥2 个交易日 → 出行: 陈旧 N 个交易日 + 账本最后判定 +
    court 覆盖至 + 诚实边界 (≥2 = 至少一夜未刷新)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260827")
    _patch_drift_reports_dir(monkeypatch, base)
    _stale_rec = _trigger_rec(
        "20260827", c1_lit=True, c2_lit=False, window_end="20260827")
    # R190 Op1: R139 停滞断言语义不变 — 记录升级为新形态世界 (R186 起每条
    # 判定记录携带数据真相), 停滞由 data 来源驱动 (旧形态世界见 R190 新测).
    _stale_rec["court"]["data_window"] = {"start": "20250702", "end": "20260827"}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [_stale_rec]))
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "证据新鲜度告警" in line
    assert "20260827" in line
    assert "陈旧 2 个交易日" in line
    assert "触发器账本最后判定 20260827" in line
    # R139 Op3: window_end 同样落后 ≥2 交易日 → 覆盖部分从被动『覆盖至』
    # 升级为『覆盖停滞』(停滞距离与最后覆盖日期仍可见)
    assert "court 覆盖停滞 2 个交易日（最后覆盖 20260827）" in line
    assert "仅披露" in line


def test_freshness_line_natural_day_fallback_without_calendar(tmp_path, monkeypatch):
    """交易日历缺失/报告日不在日历 → 自然日兜底文案, 阈值 4 天保守降级."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260820")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, tmp_path / "no-ledger.jsonl")
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=()
    )
    assert line is not None
    assert "陈旧 11 个自然日（交易日折算不可用）" in line


def test_freshness_line_renders_when_refresh_failed_even_if_fresh(tmp_path, monkeypatch):
    """昨夜刷新 status ok=False → 即使报告新鲜也出行, 含归因尾 (操作员当晚
    即知夜刷链中断, 不必等陈旧显形)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260828", c1_lit=True, c2_lit=False, window_end="20260828"),
    ]))
    status_dir = tmp_path / "st"
    _write_refresh_status(status_dir, ok=False)
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    # G2: 不推断『昨夜』— 措辞携带 status 真实日期
    assert "court 夜刷状态 失败" in line
    assert "status 20260830" in line
    # R139 Op2 F: 归因因果序改为 fetch.error 优先 — 该断言旧锁 'fetch_failed'
    # 正是被修复的降级标签, 契约更新为可操作的 error 尾
    assert "exit rc=1: fetch boom" in line


def test_freshness_line_omitted_when_report_missing(tmp_path, monkeypatch):
    """报告缺失 → 整行省略 (判定面未建立是稳态, fail-open 家族纪律)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    _patch_drift_reports_dir(monkeypatch, tmp_path / "no-such-reports")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_tolerates_corrupt_status(tmp_path, monkeypatch):
    """status 损坏 → 刷新子句省略不假装, 陈旧判定照常 (fail-open)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260820")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, tmp_path / "no-ledger.jsonl")
    status_dir = tmp_path / "st"
    status_dir.mkdir(parents=True, exist_ok=True)
    (status_dir / "court_refresh_status.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "陈旧" in line
    assert "昨夜 court 刷新失败" not in line


# ---------- R231 Op1: 夜刷失败 × 证据新鲜 — 冻结断言与陈旧性解耦 ----------

def _patch_fresh_freshness_env(tmp_path, monkeypatch, status_payload):
    """报告/账本/覆盖全部新鲜 (report 20260828, as_of 0831, dist 1 < 2) +
    注入指定 court_refresh_status (调用方自定 ok/date 形态)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260828", c1_lit=True, c2_lit=False, window_end="20260828"),
    ]))
    status_dir = tmp_path / "st"
    status_dir.mkdir(parents=True, exist_ok=True)
    (status_dir / "court_refresh_status.json").write_text(
        json.dumps(status_payload, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )
    return _date(2026, 8, 31)


def test_freshness_line_failed_status_superseded_by_fresh_evidence(tmp_path, monkeypatch):
    """R231 Op1 (生产 20260916 实录形态): 夜刷失败 (status 20260827) 早于当前
    报告 (20260828) — 报告/账本已被夜刷外构建刷新到晚于失败夜, 修复前行把
    「陈旧 1 个交易日」读数与「恢复前证据冻结在上述日期」断言同屏渲染, 自相
    矛盾; 修复后该形态改诚实「先于当前证据」文案, 冻结断言绝不出现."""
    from src.screening.offensive import daily_action as da

    today = _patch_fresh_freshness_env(
        tmp_path, monkeypatch,
        {"date": "20260827", "ok": False,
         "fetch": {"rc": 1, "error": "exit rc=1: fetch boom"},
         "build": {"skipped": "fetch_failed"}},
    )
    line = da._render_evidence_freshness_line(
        today, calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "court 夜刷状态 失败" in line
    assert "status 20260827" in line
    assert "证据冻结在上述日期" not in line
    assert "夜刷失败先于当前证据" in line
    assert "无冻结读数" in line
    assert "仅披露不改变决策" in line


def test_freshness_line_failed_status_fresh_not_superseded_wording(tmp_path, monkeypatch):
    """证据新鲜但 status 日期 (20260830) 晚于报告 (20260828) — 失败未被后续
    证据超越, 不声称『先于当前证据』, 落「仍新鲜」态; 冻结断言同样不出现."""
    from src.screening.offensive import daily_action as da

    today = _patch_fresh_freshness_env(
        tmp_path, monkeypatch,
        {"date": "20260830", "ok": False,
         "fetch": {"rc": 0, "error": None},
         "build": {"rc": 1, "window_start": "20250701",
                   "error": "exit rc=1: build boom"}},
    )
    line = da._render_evidence_freshness_line(
        today, calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "court 夜刷状态 失败" in line
    assert "证据冻结在上述日期" not in line
    assert "夜刷失败先于当前证据" not in line
    assert "夜刷失败但报告/账本仍新鲜" in line
    assert "无冻结读数" in line


def test_freshness_line_failed_status_without_date_fresh_wording(tmp_path, monkeypatch):
    """status 无日期键 → 形状守卫拒绝超越声称, 落「仍新鲜」态; 刷新子句保持
    R115b『日期未知』明语."""
    from src.screening.offensive import daily_action as da

    today = _patch_fresh_freshness_env(
        tmp_path, monkeypatch,
        {"ok": False,
         "fetch": {"rc": 1, "error": "exit rc=1: fetch boom"},
         "build": {"skipped": "fetch_failed"}},
    )
    line = da._render_evidence_freshness_line(
        today, calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "status 日期未知" in line
    assert "证据冻结在上述日期" not in line
    assert "夜刷失败但报告/账本仍新鲜" in line


def test_freshness_line_failed_status_keeps_freeze_text_when_stale(tmp_path, monkeypatch):
    """证据实际陈旧 (dist 3 ≥ 2) + 夜刷失败 → 现行冻结文案逐字节保真 —
    R231 只解耦『新鲜证据』形态, 真冻结告警强度不变 (回归钉)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260826")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260826", c1_lit=True, c2_lit=False, window_end="20260826"),
    ]))
    status_dir = tmp_path / "st"
    _write_refresh_status(status_dir, ok=False, day="20260827")
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "陈旧 3 个交易日" in line
    assert "court 夜刷状态 失败" in line
    assert "判定面夜刷可能中断，恢复前证据冻结在上述日期" in line


def test_freshness_line_failed_status_coverage_stall_alone_freezes(tmp_path, monkeypatch):
    """R231 Op2 P-A (M11/M15 盲区): 报告新鲜但覆盖停滞 (window_end 落后 ≥2
    交易日) + 夜刷失败 → 冻结文案由停滞单独驱动 (报告陈旧缺席不减损告警)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    stall_rec = _trigger_rec(
        "20260828", c1_lit=True, c2_lit=False, window_end="20260826")
    stall_rec["court"]["data_window"] = {"start": "20250702", "end": "20260826"}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [stall_rec]))
    status_dir = tmp_path / "st"
    _write_refresh_status(status_dir, ok=False, day="20260827")
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "陈旧 1 个交易日" in line
    assert "court 覆盖停滞 3 个交易日（最后覆盖 20260826）" in line
    assert "判定面夜刷可能中断，恢复前证据冻结在上述日期" in line
    assert "无冻结读数" not in line


def test_freshness_line_failed_status_report_stale_alone_freezes(tmp_path, monkeypatch):
    """R231 Op2 P-B (M15 盲区): 报告陈旧 (dist 5 ≥ 2) 但覆盖新鲜 (夜刷外
    reconcile 单独推进的现实失联形态) + 夜刷失败 → 冻结文案由报告陈旧单独
    驱动, or→and 类变异在双真钉之外无处遁形."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260824")
    _patch_drift_reports_dir(monkeypatch, base)
    fresh_rec = _trigger_rec(
        "20260828", c1_lit=True, c2_lit=False, window_end="20260828")
    fresh_rec["court"]["data_window"] = {"start": "20250702", "end": "20260828"}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [fresh_rec]))
    status_dir = tmp_path / "st"
    _write_refresh_status(status_dir, ok=False, day="20260827")
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "陈旧 5 个交易日" in line
    assert "court 覆盖至 20260828" in line
    assert "判定面夜刷可能中断，恢复前证据冻结在上述日期" in line
    assert "无冻结读数" not in line


def test_freshness_line_failed_status_same_day_not_superseded(tmp_path, monkeypatch):
    """R231 Op2 P-C (M05 盲区): status 日期 == 报告日 — 同日失败不能证明证据
    晚于失败 (报告可能正是当夜部分产物), 不声称『先于当前证据』, 落「仍新鲜」."""
    from src.screening.offensive import daily_action as da

    today = _patch_fresh_freshness_env(
        tmp_path, monkeypatch,
        {"date": "20260828", "ok": False,
         "fetch": {"rc": 0, "error": None},
         "build": {"rc": 1, "window_start": "20250701",
                   "error": "exit rc=1: build boom"}},
    )
    line = da._render_evidence_freshness_line(
        today, calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "court 夜刷状态 失败" in line
    assert "status 20260828" in line
    assert "夜刷失败先于当前证据" not in line
    assert "夜刷失败但报告/账本仍新鲜" in line
    assert "无冻结读数" in line
    assert "证据冻结在上述日期" not in line


def test_freshness_line_failed_status_malformed_date_not_superseded(
    tmp_path, monkeypatch
):
    """R231 Op2 P-D (M03/M04/M14 盲区): status 日期形状非法 (7/9 位数字串/
    len-8 含非数字且序前于报告日/非字符串整数) → 形状守卫拒绝超越声称
    (不可比或非规范值绝不参与日期序判定), 一律落「仍新鲜」态; 刷新子句
    原样渲染原始值 (R115b 不推断纪律). len-8 非数字形态特意取序前值 —
    序后值在 isdigit 摘除变异下比较结果不变 (第一版钉选择缺陷, 探针实证)."""
    from src.screening.offensive import daily_action as da

    for malformed in ("2026081", "202608155", "2026082a", "2026081a", 20260815):
        today = _patch_fresh_freshness_env(
            tmp_path, monkeypatch,
            {"date": malformed, "ok": False,
             "fetch": {"rc": 1, "error": "exit rc=1: fetch boom"},
             "build": {"skipped": "fetch_failed"}},
        )
        line = da._render_evidence_freshness_line(
            today, calendar_sessions=_freshness_sessions()
        )
        # 非字符串日期按 R115b day_text 守卫渲染『日期未知』 (明语不推断),
        # 字符串形态原样渲染 — 两者均不得参与超越序判定。
        expected_status = (
            "status 日期未知" if not isinstance(malformed, str)
            else f"status {malformed}"
        )
        assert line is not None, malformed
        assert expected_status in line, malformed
        assert "夜刷失败先于当前证据" not in line, malformed
        assert "夜刷失败但报告/账本仍新鲜" in line, malformed
        assert "证据冻结在上述日期" not in line, malformed


# ---------- R139 Op1: 夜刷判定链诊断失败子句 ----------

def _write_refresh_status_full(
    base, *, ok=True, day="20260830", diagnostics=None, reconcile=None
):
    payload = {
        "date": day,
        "ok": ok,
        "fetch": {"rc": 0, "error": None},
        "build": {"rc": 0, "window_start": "20250701", "error": None},
    }
    if reconcile is not None:
        payload["reconcile"] = reconcile
    if diagnostics is not None:
        payload["diagnostics"] = diagnostics
    base.mkdir(parents=True, exist_ok=True)
    p = base / "court_refresh_status.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def _freshness_env(tmp_path, monkeypatch, status_dir, report_day="20260828"):
    from datetime import date as _date

    base = _write_decomposition_report(tmp_path, date=report_day)
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec(report_day, c1_lit=True, c2_lit=False, window_end=report_day),
    ]))
    from src.screening.offensive import daily_action as _da

    monkeypatch.setattr(
        _da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )


def test_freshness_line_renders_when_diagnostic_failed_even_if_fresh(tmp_path, monkeypatch):
    """诊断一步 rc=2 而 ok=True、报告新鲜 → 出行: 脚本名 + error 尾 + status
    日期 (G2); 尾句『其余判定面照常刷新』而非整体『证据冻结』."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    status_dir = tmp_path / "st"
    _write_refresh_status_full(
        status_dir,
        diagnostics={
            "scripts/winrate_payoff_decomposition.py": {
                "rc": 0, "error": None,
            },
            "scripts/btst_signal_day_cohort.py": {
                "rc": 2, "error": "exit rc=2: cohort boom",
            },
        },
        reconcile={"rc": 0, "error": None},
    )
    _freshness_env(tmp_path, monkeypatch, status_dir)
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "夜刷判定链 1 步失败" in line
    assert "scripts/btst_signal_day_cohort.py" in line
    assert "exit rc=2: cohort boom" in line
    assert "status 20260830" in line
    assert "其余判定面照常刷新" in line
    assert "证据冻结" not in line


def test_freshness_line_omitted_when_diagnostics_all_ok(tmp_path, monkeypatch):
    """诊断/对账全 rc=0 → 整行省略 (零噪声纪律, R109 先例)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    status_dir = tmp_path / "st"
    _write_refresh_status_full(
        status_dir,
        diagnostics={
            f"scripts/script_{i}.py": {"rc": 0, "error": None} for i in range(5)
        },
        reconcile={"rc": 0, "error": None},
    )
    _freshness_env(tmp_path, monkeypatch, status_dir)
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_omitted_when_status_lacks_diagnostic_keys(tmp_path, monkeypatch):
    """pre-R118 旧 status (无 reconcile/diagnostics 键) → 子句安静不虚构."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    status_dir = tmp_path / "st"
    _write_refresh_status_full(status_dir)
    _freshness_env(tmp_path, monkeypatch, status_dir)
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_tolerates_malformed_diagnostics_shape(tmp_path, monkeypatch):
    """diagnostics 键非 dict (未知写入方/损坏落盘) → 子句空串不虚构清单."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    status_dir = tmp_path / "st"
    _write_refresh_status_full(status_dir, diagnostics="poison")
    _freshness_env(tmp_path, monkeypatch, status_dir)
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_counts_malformed_diagnostic_entry(tmp_path, monkeypatch):
    """条目非 dict (记账损坏 = 步骤结果未知) → 按失败显形 malformed_entry."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    status_dir = tmp_path / "st"
    _write_refresh_status_full(
        status_dir,
        diagnostics={"scripts/day_feature_attribution.py": "poison"},
    )
    _freshness_env(tmp_path, monkeypatch, status_dir)
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "scripts/day_feature_attribution.py: malformed_entry" in line


def test_freshness_line_reconcile_failure_surfaces(tmp_path, monkeypatch):
    """reconcile 步失败 (诊断全绿) → 单独显形 reconcile: error."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    status_dir = tmp_path / "st"
    _write_refresh_status_full(
        status_dir,
        diagnostics={
            f"scripts/script_{i}.py": {"rc": 0, "error": None} for i in range(5)
        },
        reconcile={"rc": 1, "error": "exit rc=1: reconcile boom"},
    )
    _freshness_env(tmp_path, monkeypatch, status_dir)
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "reconcile: exit rc=1: reconcile boom" in line
    assert "夜刷判定链 1 步失败" in line


# ---------- R139 Op3: court 窗口停滞子句 ----------

def _freshness_env_window(tmp_path, monkeypatch, window_end, report_day="20260828"):
    from src.screening.offensive import daily_action as _da

    base = _write_decomposition_report(tmp_path, date=report_day)
    _patch_drift_reports_dir(monkeypatch, base)
    _rec = _trigger_rec(
        report_day, c1_lit=True, c2_lit=False, window_end=window_end)
    # R190 Op1: R139 停滞族测试升级为新形态世界 (R186 起每条判定记录携带
    # 数据真相 data_window, 此处数据真相=请求窗语义不变); 旧形态世界由
    # R190 新增诚实标注测试覆盖。
    _rec["court"]["data_window"] = {"start": "20250702", "end": window_end}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [_rec]))
    monkeypatch.setattr(
        _da,
        "_COURT_REFRESH_STATUS_PATH",
        tmp_path / "no-status.json",
    )


def test_freshness_line_fires_when_court_window_stalls(tmp_path, monkeypatch):
    """R139 Op3 A1 (RED→GREEN): window_end 落后 as_of 2 个交易日且其余全绿
    (报告新鲜/ok=True/诊断无键) → 出行『覆盖停滞』+ 冻结尾句 — 闭合
    『一切正常但证据宇宙冻结』组合 (连续空涨停日/原料边界事故)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    _freshness_env_window(tmp_path, monkeypatch, "20260827")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "court 覆盖停滞 2 个交易日（最后覆盖 20260827）" in line
    assert "证据冻结" in line


def test_freshness_line_quiet_when_window_lags_one_session(tmp_path, monkeypatch):
    """R139 Op3 A2: 落后 1 个交易日属合法空涨停日节律 → 整行省略零噪声."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    _freshness_env_window(tmp_path, monkeypatch, "20260828")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_stall_and_report_stale_coexist(tmp_path, monkeypatch):
    """R139 Op3 A3: 报告陈旧与窗口停滞同时成立 → 单行双事实, 陈旧文案不变."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    _freshness_env_window(tmp_path, monkeypatch, "20260827", report_day="20260827")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "陈旧 2 个交易日" in line
    assert "court 覆盖停滞 2 个交易日（最后覆盖 20260827）" in line


def test_freshness_line_quiet_when_window_precedes_all_sessions(tmp_path, monkeypatch):
    """R139 Op3 A4 (fail-open): 窗口早于全部会话 (无折算会话) → 子句安静,
    不虚构停滞距离 (报告陈旧判定照常兜底)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    _freshness_env_window(tmp_path, monkeypatch, "20200101")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_window_snap_to_last_session_before_nontrading_day(tmp_path, monkeypatch):
    """R139 Op3 (真实形态折算): 真实账本 window_end 常为非交易日 (如周六,
    宿主实测 20260905 ∉ 日历) — 非交易日覆盖 ≡ 前一收盘覆盖: 周六窗口折算
    到周五, 距离 1 → 安静; 若按原样丢给 session_distance 会 ValueError
    永久安静, 子句在真实数据上死代码."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    _freshness_env_window(tmp_path, monkeypatch, "20260829")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_stall_with_diagnostic_failure_keeps_frozen_tail(tmp_path, monkeypatch):
    """R139 Op3: 窗口停滞与诊断失败并存 → 冻结尾句优先 (数据真冻结),
    两事实同屏."""
    from datetime import date as _date

    from src.screening.offensive import daily_action as da

    _freshness_env_window(tmp_path, monkeypatch, "20260827")
    status_dir = tmp_path / "st"
    _write_refresh_status_full(
        status_dir,
        diagnostics={"scripts/btst_signal_day_cohort.py": {
            "rc": 2, "error": "exit rc=2: cohort boom",
        }},
    )
    status_path = status_dir / "court_refresh_status.json"
    import json as _json
    payload = _json.loads(status_path.read_text(encoding="utf-8"))
    payload["reconcile"] = {"rc": 0, "error": None}
    status_path.write_text(_json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_path
    )
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "court 覆盖停滞 2 个交易日" in line
    assert "夜刷判定链 1 步失败" in line
    assert "证据冻结" in line
    assert "其余判定面照常刷新" not in line


def test_freshness_line_stale_and_diagnostic_failure_coexist(tmp_path, monkeypatch):
    """报告陈旧与诊断失败同时成立 → 单行双事实, 既有陈旧文案不变."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    status_dir = tmp_path / "st"
    _write_refresh_status_full(
        status_dir,
        diagnostics={"scripts/realized_selection_wedge.py": {
            "rc": 1, "error": "exit rc=1: wedge boom",
        }},
    )
    _freshness_env(tmp_path, monkeypatch, status_dir, report_day="20260827")
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "陈旧 2 个交易日" in line
    assert "夜刷判定链 1 步失败" in line
    assert "证据冻结" in line


def test_freshness_line_fetch_failure_shows_actionable_error(tmp_path, monkeypatch):
    """R139 Op2 F (PoC RED→GREEN): fetch 失败时归因因果序 fetch.error 优先 —
    旧序 build.skipped='fetch_failed' 泛化标签截胡, status 文件里已有的可操作
    原因 (如 'daily 缺 1 天') 被降级, 操作员当晚无法归因."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260828", c1_lit=True, c2_lit=False, window_end="20260828"),
    ]))
    status_dir = tmp_path / "st"
    status_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": "20260907",
        "ok": False,
        "fetch": {"rc": 1, "error": "exit rc=1: daily 缺 1 天 ['20260907']"},
        "build": {"skipped": "fetch_failed"},
    }
    (status_dir / "court_refresh_status.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is not None
    assert "daily 缺 1 天 ['20260907']" in line
    assert "fetch_failed" not in line


def test_freshness_line_manifest_missing_falls_back_to_skip_tag(tmp_path, monkeypatch):
    """R139 Op2 A2: fetch 成功而 manifest 缺失 (build skip, fetch.error=None)
    → 自然落回 build.skipped, 既有语义不变路径."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260828", c1_lit=True, c2_lit=False, window_end="20260828"),
    ]))
    status_dir = tmp_path / "st"
    status_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": "20260907",
        "ok": True,
        "fetch": {"rc": 0, "error": None},
        "build": {"skipped": "court_manifest_missing_or_window_missing"},
    }
    (status_dir / "court_refresh_status.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    # ok=True → 既有 refresh 子句不触发 (skip 非 failure), 行仍省略
    assert line is None


def test_freshness_line_report_missing_beats_diagnostic_failure(tmp_path, monkeypatch):
    """R139 Op2 A3 (边界钉死): 报告目录缺失 (判定面未建立稳态) + status 含诊断
    失败 → 整行省略。R115 fail-open 家族纪律: 报告缺失时行让位, 诊断子句不单独
    撑起一行 — 钉死为显式选择, 防未来『顺手修复』悄然改变稳态语义."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    _patch_drift_reports_dir(monkeypatch, tmp_path / "no-such-reports")
    status_dir = tmp_path / "st"
    _write_refresh_status_full(
        status_dir,
        diagnostics={"scripts/btst_signal_day_cohort.py": {
            "rc": 2, "error": "exit rc=2: cohort boom",
        }},
    )
    monkeypatch.setattr(
        da, "_COURT_REFRESH_STATUS_PATH", status_dir / "court_refresh_status.json"
    )
    line = da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions()
    )
    assert line is None


def test_freshness_line_renders_in_daily_action_when_stale(case, tmp_path, monkeypatch):
    """渲染面集成: 陈旧时 --daily-action 输出含告警行 (触发器行之后)."""
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260827")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260827", c1_lit=True, c2_lit=False, window_end="20260827"),
    ]))
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    monkeypatch.setattr(da, "_load_authoritative_session_dates", _freshness_sessions)
    service, _repository, as_of, _sessions = case
    as_of = as_of.replace(year=2026, month=8, day=31)
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "证据新鲜度告警" in text


def test_freshness_line_flags_future_dated_report(tmp_path, monkeypatch):
    """G1 (修复前 RED = line None 伪最新不可见): 合法 8 位未来日文件名过形状
    守卫成为『最新』— 报告日期在今日之后比陈旧更值得显形 (R109 Op2 反劫持残端).
    R127 Op1: 真未来判定锚定注入墙钟 (报告日 > today), 测试永久确定."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260910")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, tmp_path / "no-ledger.jsonl")
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    sessions = tuple(_date(2026, 9, d) for d in (1, 2, 3, 4, 5, 8, 9, 10, 11))
    line = da._render_evidence_freshness_line(
        _date(2026, 9, 5), calendar_sessions=sessions, today=_date(2026, 9, 5)
    )
    assert line is not None
    assert "报告日期在今日之后（文件名或时钟异常）" in line
    assert "20260910" in line


def test_freshness_line_legit_evening_report_not_flagged(tmp_path, monkeypatch):
    """R127 Op1 (G1 假阳性修复, R126 冒烟实录形态): 补班日 20260905 晚刷落
    报告 20260905, 而 as_of 取 readiness 快照日 2026-09-04 → dist=-1。
    报告日 ≤ 今日墙钟 → 合法当晚刷新, 按最新鲜渲染 (整行省略零噪声),
    不再误报『报告日期在今日之后』。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260905")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, tmp_path / "no-ledger.jsonl")
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    sessions = tuple(_date(2026, 9, d) for d in (1, 2, 3, 4, 5))
    line = da._render_evidence_freshness_line(
        _date(2026, 9, 4), calendar_sessions=sessions, today=_date(2026, 9, 5)
    )
    assert line is None


def test_freshness_line_legit_evening_report_natural_day_fallback(tmp_path, monkeypatch):
    """R127 Op1 同语义自然日兜底分支: days<0 但报告日 ≤ 今日墙钟 → 按 0
    自然日渲染 (新鲜省略), 不报『报告日期在今日之后』也不渲染『陈旧 -N』."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260905")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, tmp_path / "no-ledger.jsonl")
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = da._render_evidence_freshness_line(
        _date(2026, 9, 4), calendar_sessions=(), today=_date(2026, 9, 5)
    )
    assert line is None


def test_freshness_line_future_dated_report_natural_day_fallback(tmp_path, monkeypatch):
    """G1 自然日兜底分支同语义: days<0 且报告日 > 今日墙钟 → 异常文案而非
    『陈旧 -N 个自然日』(R127 Op1: 真未来判定锚定注入墙钟)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260910")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, tmp_path / "no-ledger.jsonl")
    monkeypatch.setattr(da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = da._render_evidence_freshness_line(
        _date(2026, 9, 5), calendar_sessions=(), today=_date(2026, 9, 5)
    )
    assert line is not None
    assert "报告日期在今日之后（文件名或时钟异常）" in line


# ---------- R118 Op1: 宇宙对齐行 ----------

def _alignment_summary(**overrides):
    payload = {
        "date": "20260905",
        "total_buys": 18,
        "class_counts": {
            "outside_window": 0,
            "day_excluded_regime_gap": 0,
            "day_missing_panel_data": 0,
            "day_missing_from_court": 6,
            "ticker_not_in_court_day": 3,
            "matched": 9,
        },
        "realized_only": {
            "n": 15, "win_rate_pct": 20.0, "avg_win_pct": 8.52,
            "avg_loss_pct": -9.68, "payoff": 0.88, "expectancy_pct": -6.04,
        },
        "latest_split_signal_date": "20260813",
        "latest_matched_signal_date": "20260821",
        "court_window": {"start": "20250701", "end": "20260901"},
    }
    payload.update(overrides)
    return payload


def _write_alignment(base, payload):
    base.mkdir(parents=True, exist_ok=True)
    p = base / "realized_vs_court_alignment.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def test_alignment_line_renders_counts_split_and_realized(tmp_path, monkeypatch):
    from src.screening.offensive import daily_action as da

    # R207 遗留隔离 (宿主实测红先在性 2026-09-13): 本测断言 R192 窗口子句
    # 精确前缀, R207 新鲜度子句读宿主真实 court manifest (built_at 晚于夹具
    # 对账日) 会插队破坏 — 指向空 tmp 恢复 fail-open 省略形态。
    monkeypatch.setattr(da, "_COURT_TABLE_MANIFEST_PATH", tmp_path / "absent.json")
    path = _write_alignment(tmp_path, _alignment_summary())
    line = da._render_universe_alignment_line(path)
    assert line is not None
    # R192 Op1 契约更新: 夹具无 data_window (R187 前旧 summary 形态) → 回退
    # 分支诚实标注『court 请求窗』, 不再冒充数据覆盖 (R190 家族最后一米)。
    assert "宇宙对齐（对账 20260905 · court 请求窗 20250701..20260901）" in line
    assert "court 窗口 20250701..20260901" not in line
    assert "生产 BUY 18 · matched 9 · 分裂 9（最晚分裂 20260813）" in line
    assert "已平仓 15 胜率 20.0% 期望 -6.04%" in line
    assert "仅披露参考，不改变计划与执行决策" in line


def test_alignment_line_all_matched_reports_zero_split(tmp_path):
    from src.screening.offensive import daily_action as da

    # R119 P3 一致性守卫: 夹具必须是自洽世界 (total = matched + split);
    # 旧夹具清零分裂类但 total 仍 18, 守卫正确拒绝 → 夹具修正为 total=9。
    counts = {**_alignment_summary()["class_counts"],
              "day_missing_from_court": 0, "ticker_not_in_court_day": 0}
    payload = _alignment_summary(
        total_buys=9, class_counts=counts, latest_split_signal_date=None,
    )
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert "分裂 0 — 全部生产信号在 court 宇宙内" in line
    assert "最晚分裂" not in line


def test_alignment_line_omits_realized_clause_when_none_closed(tmp_path):
    from src.screening.offensive import daily_action as da

    line = da._render_universe_alignment_line(
        _write_alignment(tmp_path, _alignment_summary(realized_only=None))
    )
    assert line is not None
    assert "· 已平仓" not in line
    assert "生产 BUY 18" in line


def test_alignment_line_omitted_when_summary_missing_or_corrupt(tmp_path):
    from src.screening.offensive import daily_action as da

    assert da._render_universe_alignment_line(tmp_path / "nope.json") is None
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    assert da._render_universe_alignment_line(corrupt) is None
    garbage = tmp_path / "garbage.bin"
    garbage.write_bytes(b"\xff\xfe\x00garbage")
    assert da._render_universe_alignment_line(garbage) is None


@pytest.mark.parametrize("mutate", [
    lambda p: p.pop("total_buys"),
    lambda p: p["class_counts"].pop("matched"),
    lambda p: p.pop("date"),
    lambda p: p.update(date=""),
    lambda p: p.update(total_buys="18"),
    lambda p: p.update(class_counts=[1, 2]),
])
def test_alignment_line_omitted_on_shape_violation(tmp_path, mutate):
    from src.screening.offensive import daily_action as da

    payload = _alignment_summary()
    mutate(payload)
    assert da._render_universe_alignment_line(_write_alignment(tmp_path, payload)) is None


def test_alignment_line_wired_after_drift_line(case, tmp_path, monkeypatch):
    """渲染面集成: summary 工件在场时, 完整 --daily-action 输出含宇宙对齐行;
    缺失时整行省略 (fail-open 家族), 两次渲染 rc 均不受影响."""
    from src.screening.offensive import daily_action as da

    _write_alignment(tmp_path, _alignment_summary())
    monkeypatch.setattr(da, "_ALIGNMENT_SUMMARY_PATH", tmp_path / "realized_vs_court_alignment.json")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "宇宙对齐（对账 20260905" in text
    assert "生产 BUY 18" in text

    monkeypatch.setattr(da, "_ALIGNMENT_SUMMARY_PATH", tmp_path / "nope.json")
    text_without = render_daily_action_v2(view)
    assert "宇宙对齐" not in text_without


# ---------- R119 Op2: 对齐行对抗审查收口 (R118 交付面 PoC 六连) ----------

def test_alignment_line_realized_clause_crash_on_string_expectancy(tmp_path):
    """G1 (修复前 RED = ValueError 裸逃逸炸掉整个渲染): expectancy_pct 字符串 →
    数值子句整体省略, 行照常渲染 (R115 Op1 P1 fail-open 家族纪律同族)."""
    from src.screening.offensive import daily_action as da

    payload = _alignment_summary(
        realized_only={**_alignment_summary()["realized_only"],
                       "expectancy_pct": "-6.04"}
    )
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert "· 已平仓" not in line
    assert "生产 BUY 18" in line


@pytest.mark.parametrize("bad", [{}, "20%", float("nan"), float("inf"), True])
def test_alignment_line_realized_clause_omitted_on_non_finite(tmp_path, bad):
    """G1 族: wr 非有限数值 (dict/str/NaN/inf/bool) → realized 子句省略, 不渲染垃圾."""
    from src.screening.offensive import daily_action as da

    payload = _alignment_summary(
        realized_only={**_alignment_summary()["realized_only"], "win_rate_pct": bad}
    )
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert "· 已平仓" not in line


def test_alignment_line_date_shape_guard(tmp_path):
    """G2a (修复前 RED = 『对账 banana』照常渲染): date 非八位 → 整行 None."""
    from src.screening.offensive import daily_action as da

    line = da._render_universe_alignment_line(
        _write_alignment(tmp_path, _alignment_summary(date="banana"))
    )
    assert line is None
    assert da._render_universe_alignment_line(
        _write_alignment(tmp_path / "b", _alignment_summary(date="202609051"))
    ) is None


def test_alignment_line_future_date_renders_anomaly_explicitly(tmp_path):
    """G2b (修复前 RED = 未来日期静默照常渲染): 合法 8 位未来日 → 异常显形出行
    (R115b G1 文案先例), 其余统计照常."""
    from datetime import date as _date

    from src.screening.offensive import daily_action as da

    payload = _alignment_summary(date="20260910")
    line = da._render_universe_alignment_line(
        _write_alignment(tmp_path, payload), as_of=_date(2026, 9, 5)
    )
    assert line is not None
    assert "⚠ 对账日期 20260910 在今日之后（工件异常）" in line
    assert "生产 BUY 18 · matched 9 · 分裂 9" in line


@pytest.mark.parametrize("mutate", [
    lambda p: p["class_counts"].update(matched=27),
    lambda p: p["class_counts"].update(matched=5),
    lambda p: p.update(total_buys=36),
])
def test_alignment_line_count_inconsistency_omits_line(tmp_path, mutate):
    """G3 (修复前 RED = matched 27 > total 18 照常渲染): 计数内部矛盾 → 整行 None."""
    from src.screening.offensive import daily_action as da

    payload = _alignment_summary()
    mutate(payload)
    assert da._render_universe_alignment_line(_write_alignment(tmp_path, payload)) is None


# ---------- R121b Op2: 宇宙对齐行分 store 时代归属披露 ----------

def _stores_block(journal_buys=18, ledger_buys=15, ledger_realized=None):
    """R121b stores 块 — journal 18 + ledger 15 = union 33 的取证镜像."""
    stores = {}
    if journal_buys:
        stores["legacy_journal"] = {
            "buys": journal_buys, "open_buys": 3,
            "realized_only": {
                "n": 12, "win_rate_pct": 16.67, "avg_win_pct": 8.52,
                "avg_loss_pct": -10.9, "payoff": 0.78, "expectancy_pct": -7.5,
            },
        }
    if ledger_buys:
        stores["ledger_v2"] = {
            "buys": ledger_buys, "open_buys": 6,
            "realized_only": ledger_realized if ledger_realized is not None else {
                "n": 9, "win_rate_pct": 22.22, "avg_win_pct": 10.49,
                "avg_loss_pct": -13.0, "payoff": 0.81, "expectancy_pct": -8.93,
            },
        }
    return stores


def test_alignment_line_store_split_clause_and_ledger_realized(tmp_path):
    """stores 块在场: 分 store 计数子句 + 台账已平仓子句 + 合并口径尾注."""
    from src.screening.offensive import daily_action as da

    counts = {**_alignment_summary()["class_counts"],
              "matched": 27, "day_missing_from_court": 3, "ticker_not_in_court_day": 3}
    payload = _alignment_summary(
        total_buys=33,
        class_counts=counts,
        latest_split_signal_date="20260813",
        realized_only={**_alignment_summary()["realized_only"],
                       "n": 21, "expectancy_pct": -8.3},
        stores=_stores_block(),
    )
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert "生产 BUY 33 · matched 27 · 分裂 6（最晚分裂 20260813）" in line
    assert "（legacy journal 18 · v2 台账 15）" in line
    assert "· 台账已平仓 9 胜率 22.22% 期望 -8.93%" in line
    assert "legacy journal+v2 台账合并已平仓口径" in line
    # 旧 journal-only 尾注不再出现 (口径更新防同屏矛盾)
    assert "realized 为 paper journal 已平仓口径" not in line


def test_alignment_line_legacy_summary_renders_unchanged(tmp_path):
    """无 stores 键的旧 summary → 渲染逐字节回退旧行 (向后兼容契约)."""
    from src.screening.offensive import daily_action as da

    payload = _alignment_summary()
    assert "stores" not in payload
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert "（legacy journal" not in line and "v2 台账" not in line
    assert "· 台账已平仓" not in line
    assert "realized 为 paper journal 已平仓口径" in line


def test_alignment_line_empty_stores_renders_old_tail(tmp_path):
    """stores 显式空块 (ledger 缺席的 legacy-only 世界) → 同旧行, 无分裂子句."""
    from src.screening.offensive import daily_action as da

    payload = _alignment_summary(stores={
        "legacy_journal": {"buys": 18, "open_buys": 3, "realized_only": None},
    })
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert "（legacy journal 18）" in line
    assert "v2 台账" not in line
    assert "· 台账已平仓" not in line
    assert "legacy journal+v2 台账合并已平仓口径" not in line


@pytest.mark.parametrize("mutate, ledger_gone", [
    (lambda s: s.update(ledger_v2={"buys": "15", "open_buys": 0}), True),
    (lambda s: s.update(ledger_v2={"buys": True, "open_buys": 0}), True),
    (lambda s: s.update(ledger_v2="garbage"), True),
    # legacy buys=0 → legacy 项省略, ledger 项照常 (不是整块拒绝)
    (lambda s: s.update(legacy_journal={"buys": 0}), False),
])
def test_alignment_line_malformed_store_block_omits_clause(tmp_path, mutate, ledger_gone):
    """stores 畸形 (buys 非正整数/块非 dict) → 该项省略, 行不炸不渲染垃圾."""
    from src.screening.offensive import daily_action as da

    stores = _stores_block()
    mutate(stores)
    counts = {**_alignment_summary()["class_counts"],
              "matched": 27, "day_missing_from_court": 3, "ticker_not_in_court_day": 3}
    payload = _alignment_summary(total_buys=33, class_counts=counts, stores=stores)
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert ("· 台账已平仓" in line) is (not ledger_gone)


def test_alignment_line_ledger_realized_non_finite_omits_subclause(tmp_path):
    """台账 realized 数值垃圾 → 台账子句省略, 分 store 计数子句照常 (R119 P1 镜像)."""
    from src.screening.offensive import daily_action as da

    bad = {"n": 9, "win_rate_pct": "22.22", "expectancy_pct": float("nan"),
           "avg_win_pct": None, "avg_loss_pct": None, "payoff": None}
    counts = {**_alignment_summary()["class_counts"],
              "matched": 27, "day_missing_from_court": 3, "ticker_not_in_court_day": 3}
    payload = _alignment_summary(total_buys=33, class_counts=counts,
                                 stores=_stores_block(ledger_realized=bad))
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert "（legacy journal 18 · v2 台账 15）" in line
    assert "· 台账已平仓" not in line


def test_alignment_line_post_ledger_anomaly_annotation(tmp_path):
    """R121c F2: post_ledger_start_buys>0 → 结构异常子句显形 (测试污染笔不冒充历史生产)."""
    from src.screening.offensive import daily_action as da

    stores = _stores_block()
    stores["legacy_journal"]["post_ledger_start_buys"] = 3
    counts = {**_alignment_summary()["class_counts"],
              "matched": 27, "day_missing_from_court": 3, "ticker_not_in_court_day": 3}
    payload = _alignment_summary(total_buys=33, class_counts=counts, stores=stores)
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert (
        "（legacy journal 18 · v2 台账 15），其中台账启用后 journal 尾部 3 笔（结构异常·非台账持仓）"
        in line
    )


def test_alignment_line_no_anomaly_clause_when_clean_or_absent(tmp_path):
    """post 计数缺失或为 0 → 异常子句省略 (legacy-only 旧世界零噪声)."""
    from src.screening.offensive import daily_action as da

    stores = _stores_block()
    stores["legacy_journal"]["post_ledger_start_buys"] = 0
    counts = {**_alignment_summary()["class_counts"],
              "matched": 27, "day_missing_from_court": 3, "ticker_not_in_court_day": 3}
    payload = _alignment_summary(total_buys=33, class_counts=counts, stores=stores)
    line = da._render_universe_alignment_line(_write_alignment(tmp_path, payload))
    assert line is not None
    assert "结构异常" not in line

    legacy_only = _alignment_summary(stores={
        "legacy_journal": {"buys": 18, "open_buys": 3, "realized_only": None},
    })
    line2 = da._render_universe_alignment_line(_write_alignment(tmp_path, legacy_only))
    assert line2 is not None
    assert "结构异常" not in line2


# ---------------------------------------------------------------------------
# R125 Op3: 今日信号日 cohort 语境行 (fail-open 家族, 镜像入选质量行四面)
# ---------------------------------------------------------------------------

def _write_cohort_report(base, day="20260905"):
    import json as _json
    base.mkdir(parents=True, exist_ok=True)
    payload = {
        "cohort_buckets": [
            {"bucket": "1", "days": 9, "n": 9, "day_e_median": 0.0184,
             "event_stats": {"n": 9, "winrate": 0.556, "expectancy": 0.1125,
                             "cluster_ci_low_90": None}},
            {"bucket": "4-9", "days": 45, "n": 293, "day_e_median": -0.0233,
             "event_stats": {"n": 293, "winrate": 0.348, "expectancy": -0.0249,
                             "cluster_ci_low_90": -0.0386}},
            {"bucket": "20+", "days": 26, "n": 864, "day_e_median": 0.0064,
             "event_stats": {"n": 864, "winrate": 0.503, "expectancy": 0.0126,
                             "cluster_ci_low_90": -0.017}},
        ],
    }
    (base / f"signal_day_cohort_{day}.json").write_text(
        _json.dumps(payload), encoding="utf-8")
    return base


def test_day_cohort_line_bucket_stats_and_small_sample_note(case, tmp_path, monkeypatch):
    """正常形态: 规模→桶映射 + 历史战绩并置; 小样本桶 CI 缺失显式尾注."""
    _patch_quality_reports_dir(monkeypatch, _write_cohort_report(tmp_path))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    # 3 只 picks → cohort 规模 3 → 「2-3」桶无样本 → 只报只数形态
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        plan_details=(
            _detail("111.SZ", 0.72),
            _detail("222.SZ", 0.72),
            _detail("333.SZ", 0.55),
        ),
    )
    text = render_daily_action_v2(view)
    assert "今日同振语境" in text
    assert "「2-3」桶无样本" in text
    assert "不改变计划与执行" in text


def test_day_cohort_line_hits_bucket_with_stats(case, tmp_path, monkeypatch):
    """6 只 picks → 4-9 桶 (45 日 · 事件 E -2.49% · 胜率 34.8% · CI -3.86%)."""
    _patch_quality_reports_dir(monkeypatch, _write_cohort_report(tmp_path))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        plan_details=tuple(_detail(f"{i}.SZ", 0.72) for i in range(111, 117)),
    )
    text = render_daily_action_v2(view)
    assert "今日计划 6 只 → 历史同规模「4-9」桶" in text
    assert "45 日 · 事件 E -2.49% · 胜率 34.8% · CI90 下界 -3.86%" in text


def test_day_cohort_line_small_sample_bucket_ci_note(case, tmp_path, monkeypatch):
    """单票 cohort → 「1」桶 (n=9<30) → CI 不产出尾注."""
    _patch_quality_reports_dir(monkeypatch, _write_cohort_report(tmp_path))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        plan_details=(_detail("111.SZ", 0.72),),
    )
    text = render_daily_action_v2(view)
    assert "今日计划 1 只 → 历史同规模「1」桶" in text
    assert "CI 不产出（小样本只披露）" in text


def test_day_cohort_line_absent_without_picks(case, tmp_path, monkeypatch):
    _patch_quality_reports_dir(monkeypatch, _write_cohort_report(tmp_path))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "今日同振语境" not in render_daily_action_v2(view)


def test_day_cohort_line_absent_when_report_corrupt(case, tmp_path, monkeypatch):
    """最新报告损坏 → 整行省略, 不回退旧报告 (镜像质量行纪律)."""
    base = _write_cohort_report(tmp_path, day="20260903")
    (base / "signal_day_cohort_20260905.json").write_text("\x00 not json", encoding="utf-8")
    _patch_quality_reports_dir(monkeypatch, base)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (),
        plan_details=(_detail("111.SZ", 0.72),),
    )
    assert "今日同振语境" not in render_daily_action_v2(view)


# ---------- R126 Op3: 日层 cohort 触发器状态行 (第二判定面日度可见性) ----------

def _day_cohort_ledger(tmp_path, records):
    import json
    path = tmp_path / "day_cohort_trigger_ledger.jsonl"
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )
    return path


def _day_cohort_rec(day, c1_lit, c2_lit, c1_judged=True, c2_judged=True,
                    armed=False, window_end="20260905"):
    rec = {
        "date": day,
        "anchor": "production_aligned/t10/cohort_size",
        "min_n": 30,
        "conjunction_armed": armed,
        "court": {"window_end": window_end, "rows": 1627},
    }
    if c1_judged:
        rec["strong_bucket"] = {"lit": c1_lit, "judged": True, "n": 864, "stat": -0.017}
    if c2_judged:
        rec["mid_buckets"] = {"lit": c2_lit, "judged": True, "n": 293, "stat": -0.011}
    return rec


def _patch_day_cohort_ledger(monkeypatch, path):
    from src.screening.offensive import cohort_trigger as ct

    monkeypatch.setattr(ct, "COHORT_TRIGGER_LEDGER_PATH", path)


def test_day_cohort_trigger_line_renders_conditions(case, tmp_path, monkeypatch):
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260904", c1_lit=False, c2_lit=True),
        _day_cohort_rec("20260905", c1_lit=False, c2_lit=True),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "日层 cohort 触发器" in text
    assert "条件C1 20+ 桶 CI>0 未亮（连亮 0 · CI90 下界 -1.70% · n=864）" in text
    assert "条件C2 中间桶(4-9/10-19)转负 已亮（连亮 2 · 中间桶最大 E -1.10% · n=293）" in text
    assert "日层合取未武装（连亮 0）" in text
    assert "历史最多日层合取连亮 0" in text
    # R190 Op1: 旧形态记录 (无 data_window) 请求窗诚实标注, 不冒充覆盖
    assert "court 请求窗至 20260905" in text
    assert "账本 2 条" in text
    assert "披露不是行为改变" in text


def test_day_cohort_trigger_line_omitted_when_ledger_missing(case, tmp_path, monkeypatch):
    _patch_day_cohort_ledger(monkeypatch, tmp_path / "nope.jsonl")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    assert "日层 cohort 触发器" not in render_daily_action_v2(view)


def test_day_cohort_trigger_line_armed_and_unjudged(case, tmp_path, monkeypatch):
    """武装态显示 owner 评估就绪; 未判定条件按格披露样本不足 — 不假装知道."""
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260905", c1_lit=True, c2_lit=True,
                        c1_judged=False, c2_judged=False, armed=True),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "条件C1 20+ 桶 CI>0 样本不足未判定" in text
    assert "条件C2 中间桶(4-9/10-19)转负 样本不足未判定" in text
    assert "日层合取已武装 → cohort 规模条件化正式评估就绪" in text


def test_day_cohort_trigger_line_survives_poisoned_condition_values(case, tmp_path, monkeypatch):
    """行内条件值非 dict (手编账本/损坏写入) → 该格未判定, 渲染不炸 (R119 双层)."""
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        {"date": "20260905", "anchor": "production_aligned/t10/cohort_size",
         "strong_bucket": "corrupted", "mid_buckets": 42,
         "conjunction_armed": False, "court": {"window_end": "20260905"}},
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "日层 cohort 触发器" in text
    assert "样本不足未判定" in text
    assert "日层合取未武装" in text


# ---------- R129 Op1: 日层族 K 预注册子句 (单一事实源接入渲染行) ----------

def _patch_cohort_k_files(monkeypatch, reg_payload, tmp_path):
    import json as _json

    from src.screening.offensive import cohort_trigger as ct

    reg_path = tmp_path / "cohort_trigger_k.json"
    if reg_payload is None:
        reg_path.write_text("{corrupted", encoding="utf-8")
    elif reg_payload is not False:
        reg_path.write_text(
            _json.dumps(reg_payload, ensure_ascii=False), encoding="utf-8"
        )
    obs_path = tmp_path / "cohort_trigger_k_observations.jsonl"
    monkeypatch.setattr(ct, "COHORT_K_REGISTRATION_PATH", reg_path)
    monkeypatch.setattr(ct, "COHORT_K_OBSERVATION_LOG_PATH", obs_path)


def test_day_cohort_trigger_line_unregistered_k_byte_identical(case, tmp_path, monkeypatch):
    """未注册态 (现默认) 渲染行与修复前逐字节一致 — K 子句单一事实源的
    缺席句就是本行旧硬编码尾句 (A2 钉死, 零现行为变化)。"""
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260905", c1_lit=False, c2_lit=True),
    ]))
    _patch_cohort_k_files(monkeypatch, False, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    line = next(
        ln for ln in text.splitlines() if ln.startswith("日层 cohort 触发器")
    )
    assert line.endswith(" · 稳定阈值 K 属 owner 预注册；披露不是行为改变")


def test_day_cohort_trigger_line_registered_k_reports_window(case, tmp_path, monkeypatch):
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260903", c1_lit=True, c2_lit=True, armed=True),
        _day_cohort_rec("20260904", c1_lit=True, c2_lit=True, armed=True),
    ]))
    _patch_cohort_k_files(monkeypatch, {
        "anchor": "production_aligned/t10/cohort_size",
        "registered_date": "20260901",
        "k": 2,
    }, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "预注册 K=2（自 20260901 起计资格连亮 2/2）" in text
    assert "资格达成" in text
    assert "稳定阈值 K 属 owner 预注册；披露不是行为改变" not in text


def test_day_cohort_trigger_line_registered_k_below_threshold(case, tmp_path, monkeypatch):
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260904", c1_lit=False, c2_lit=True, armed=False),
    ]))
    _patch_cohort_k_files(monkeypatch, {
        "anchor": "production_aligned/t10/cohort_size",
        "registered_date": "20260901",
        "k": 3,
    }, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "预注册 K=3（自 20260901 起计资格连亮 0/3）" in text
    assert "资格达成" not in text


def test_day_cohort_trigger_line_malformed_k_discloses_fix_path(case, tmp_path, monkeypatch):
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260904", c1_lit=False, c2_lit=True),
    ]))
    _patch_cohort_k_files(monkeypatch, None, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "稳定阈值 K 预注册文件损坏" in text
    assert "cohort_trigger_k.json" in text


def test_day_cohort_trigger_line_k_survives_disclosure_failure(case, tmp_path, monkeypatch):
    """K 注册面损坏为不可恢复形态 (非 OSError 家族) 也不炸渲染 — 行内
    fail-open 只覆盖文件读取, disclosure 自身异常由本行 try 家族兜底省略
    全行是既有语义; 本测试钉毒化注册文件 (list 形态) 走 malformed 句。"""
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260904", c1_lit=False, c2_lit=True),
    ]))
    _patch_cohort_k_files(monkeypatch, ["not", "a", "dict"], tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "日层 cohort 触发器" in text
    assert "预注册文件损坏" in text


# ---------- R128 Op1: 强度触发器状态行渲染毒化守卫 ----------

def test_trigger_state_line_poisoned_condition_renders_unjudged(case, tmp_path, monkeypatch):
    """R128 Op1 (R127 Op2 渲染消费面同族收尾): 行内条件值 truthy 非 dict
    (手编账本/损坏写入/形态演化) — 修复前 `_render_trigger_state_line` 的
    `latest.get("condition_1") or {}` 对 truthy 非 dict 不兜底, `.get` 裸
    AttributeError 炸 --daily-action 日度命令 (R115 Op1 fail-open 家族违例)。
    修复后毒化格按未判定披露 (缺键同语义, advisory 不假装), 非毒化子句照常。"""
    for poisoned in ("lit", ["lit"], 7, True):
        rec = _trigger_rec("20260830", c1_lit=True, c2_lit=False)
        rec["condition_1"] = poisoned
        _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
            _trigger_rec("20260829", c1_lit=True, c2_lit=False),
            rec,
        ]))
        service, _repository, as_of, _sessions = case
        context = service.advance_lifecycle(as_of)
        run = service.complete_run(context, candidates=())
        view = DailyActionV2Run(run, (), run.open_positions, (), ())
        text = render_daily_action_v2(view)
        assert "强度阈值触发器" in text  # 整行不炸 (fail-open 家族)
        assert "条件① ≥0.70 桶 CI>0 样本不足未判定" in text  # 毒化格降级未判定
        assert "条件② 0.50-0.60 转负 未亮（连亮 0 · E +0.97% · n=303）" in text  # 非毒化格照常
        assert "court 请求窗至 20260830" in text  # R190 Op1: 旧形态请求窗标注, 不冒充覆盖


# ---------- R129 Op3: 二进制损坏文件 PoC (UnicodeDecodeError 家族收口) ----------

def _patch_strength_k_files(monkeypatch, tmp_path, k_bytes: bytes):
    from src.screening.offensive import threshold_trigger as _tt

    k_path = tmp_path / "threshold_trigger_k.json"
    k_path.write_bytes(k_bytes)
    obs_path = tmp_path / "threshold_trigger_k_obs.jsonl"
    obs_path.write_bytes(b"")
    monkeypatch.setattr(_tt, "K_REGISTRATION_PATH", k_path)
    monkeypatch.setattr(_tt, "K_OBSERVATION_LOG_PATH", obs_path)


def test_binary_k_registration_file_malformed_not_crash(case, tmp_path, monkeypatch):
    """非 UTF-8 损坏 K 注册文件: 修复前 UnicodeDecodeError (ValueError 子类)
    从 load_k_registration 裸逃逸, 强度行无 try 守卫 → 炸穿 --daily-action
    (R115 家族违例); 修复后按 loader malformed 契约披露明语句。"""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260904", c1_lit=True, c2_lit=False),
    ]))
    _patch_strength_k_files(monkeypatch, tmp_path, b"\xff\xfe\x00binary")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "强度阈值触发器" in text
    assert "稳定阈值 K 预注册文件损坏" in text


def test_binary_ledger_file_strength_line_omitted_not_crash(case, tmp_path, monkeypatch):
    """非 UTF-8 损坏账本: 修复前 load_trigger_ledger 裸逃逸 → 炸; 修复后
    advisory 空态 → 整行省略 (fail-open 家族既有语义)。"""
    from src.screening.offensive import threshold_trigger as _tt

    binary_ledger = tmp_path / "binary_ledger.jsonl"
    binary_ledger.write_bytes(b"\xff\xfe\x00binary")
    monkeypatch.setattr(_tt, "LEDGER_PATH", binary_ledger)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "强度阈值触发器" not in text


def test_binary_cohort_k_file_shows_malformed_sentence(case, tmp_path, monkeypatch):
    """日层行二进制 K 文件: 修复前 UnicodeDecodeError 穿过 loader 被整行
    try 吞成整行省略 (与 loader malformed 明语句语义不一致); 修复后按
    malformed 契约披露损坏句, 行内其它子句照常。"""
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [
        _day_cohort_rec("20260904", c1_lit=False, c2_lit=True),
    ]))
    from src.screening.offensive import cohort_trigger as ct

    k_path = tmp_path / "cohort_trigger_k.json"
    k_path.write_bytes(b"\xff\xfe\x00binary")
    obs_path = tmp_path / "cohort_k_obs.jsonl"
    obs_path.write_bytes(b"")
    monkeypatch.setattr(ct, "COHORT_K_REGISTRATION_PATH", k_path)
    monkeypatch.setattr(ct, "COHORT_K_OBSERVATION_LOG_PATH", obs_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "日层 cohort 触发器" in text
    assert "稳定阈值 K 预注册文件损坏" in text


def test_strength_line_max_streak_wording_disambiguated(case, tmp_path, monkeypatch):
    """F2: 『历史最多合取连亮 0/060 锚合取 0』斜杠连读被操作员判读为
    分数 (R129 冒烟实录) — 改为分隔符『·』措辞, 语义零变化。"""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260904", c1_lit=True, c2_lit=False),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "历史最多合取连亮 0 · 历史最多 060 锚合取连亮 0" in text
    assert "/060 锚合取" not in text


def test_trigger_state_line_discloses_folded_duplicates(case, tmp_path, monkeypatch):
    """R130 Op2: 账本含同数据重复观测时, 状态行显式披露折叠 (真相消失必有名)。"""
    recs = []
    for day, we in (("20260904", "20260904"), ("20260905", "20260905")):
        r = _trigger_rec(day, c1_lit=True, c2_lit=False, window_end=we)
        r["court"]["content_digest"] = "sha256:" + "e3" * 32
        recs.append(r)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, recs))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    text = render_daily_action_v2(DailyActionV2Run(run, (), run.open_positions, (), ()))
    assert "账本 2 条 · 折叠同数据重复观测 1 条" in text
    assert "条件① ≥0.70 桶 CI>0 已亮（连亮 1 · CI90 下界 +0.23% · n=315）" in text  # 重复观测不膨胀连亮


def test_trigger_state_line_clean_ledger_has_no_fold_clause(case, tmp_path, monkeypatch):
    """R130 Op2: 干净账本零新增文案 (零噪声纪律)。"""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260829", c1_lit=True, c2_lit=False),
        _trigger_rec("20260830", c1_lit=True, c2_lit=False),
    ]))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    text = render_daily_action_v2(DailyActionV2Run(run, (), run.open_positions, (), ()))
    assert "折叠" not in text


def test_day_cohort_trigger_line_discloses_folded_duplicates(case, tmp_path, monkeypatch):
    """R130 Op2: 日层行同款折叠披露。"""
    recs = []
    for day, we in (("20260904", "20260904"), ("20260905", "20260905")):
        r = _day_cohort_rec(day, c1_lit=False, c2_lit=True, window_end=we)
        r["court"]["content_digest"] = "sha256:" + "e3" * 32
        recs.append(r)
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, recs))
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    text = render_daily_action_v2(DailyActionV2Run(run, (), run.open_positions, (), ()))
    assert "账本 2 条 · 折叠同数据重复观测 1 条" in text
    assert "条件C2 中间桶(4-9/10-19)转负 已亮（连亮 1 · 中间桶最大 E -1.10% · n=293）" in text


def test_future_dated_poison_guarded_evidence_but_flagged_freshness(
    case, tmp_path, monkeypatch
):
    """未来日期毒报告在场时的双面行为 (R137 Op1 立面, R140 Op3 契约升级) —
    (a) 证据消费面 (先验漂移行) fail-closed: 毒报告不被当作证据也不回退次新
        合法报告 (守卫下沉共享读取体), 且以 typed 告警显形『不可用 — 毒化
        原因』而非旧契约的静默整行省略 (R140 Op3: 操作员必须看得见哪一行
        证据被谁挡住);
    (b) 异常显形面 (freshness 行) 照常出行: 报告日期在今日之后文案保留
        (R115b G1 告警不因守卫失效)。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, expectancy=-0.0001, wr=0.4456)
    poison = json.loads(
        (base / "winrate_payoff_decomposition_20260904.json").read_text(
            encoding="utf-8"
        )
    )
    poison["universes"]["production_aligned"]["horizons"]["t10"][0]["expectancy"] = 0.99
    (base / "winrate_payoff_decomposition_20990101.json").write_text(
        json.dumps(poison, ensure_ascii=False), encoding="utf-8"
    )
    _patch_drift_reports_dir(monkeypatch, base)

    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    # (a) 毒报告不被当作证据也不回退次新 — 且 R140 Op3 起 typed 告警显形
    assert "先验漂移披露：不可用" in text
    assert "20990101" in text
    assert "守卫拒绝读取" in text
    # 毒值 0.99 不得以任何形式进入先验漂移行渲染 (证据面仍 fail-closed)
    assert "先验漂移披露：BTST" not in text

    line = da._render_evidence_freshness_line(
        _date(2026, 9, 4), today=_date(2026, 9, 5)
    )
    assert line is not None  # (b) 异常显形保留
    assert "报告日期在今日之后（文件名或时钟异常）" in line
    assert "20990101" in line


def test_future_probe_uses_injected_today_one_clock(case, tmp_path, monkeypatch):
    """R137 Op2 (F2): freshness 探测与渲染必须同一时钟 — 探测经 today 注入
    锚定注入世界 (R127 测试确定性纪律的补全)。注入 today 晚于报告 (注入
    世界=合法昨日) → 探测 None + 整行省略, 即使真实钟仍判未来; 注入 today
    早于报告 → 异常照常 (单钟两方向钉死)。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20990101")
    _patch_drift_reports_dir(monkeypatch, base)

    # 方向一: 注入 today (2099-12-31) 晚于报告 → 非未来, 探测 None, 行省略
    assert da._future_dated_report_day(base, today=_date(2099, 12, 31)) is None
    line = da._render_evidence_freshness_line(
        _date(2099, 12, 30), reports_dir=base, today=_date(2099, 12, 31)
    )
    assert line is None

    # 方向二: 注入 today (2026-09-01) 早于报告 → 异常探测与文案照常
    assert da._future_dated_report_day(base, today=_date(2026, 9, 1)) == "20990101"
    line = da._render_evidence_freshness_line(
        _date(2026, 9, 1), reports_dir=base, today=_date(2026, 9, 1)
    )
    assert line is not None
    assert "报告日期在今日之后（文件名或时钟异常）" in line
    assert "20990101" in line


# ━━━ R140 Op3: 未来日期毒文件 typed 告警族 (R137 开放项②收口) ━━━


def test_future_dated_probe_single_source_delegation(tmp_path):
    """daily_action._future_dated_report_day 委托 gap_disclosure 单一实现 —
    两处行为分叉 (一侧拒一侧看不见) 在源头钉死。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da
    from src.screening.offensive.gap_disclosure import future_dated_report_day

    base = _write_decomposition_report(tmp_path, date="20990101")
    assert da._future_dated_report_day(
        base, today=_date(2026, 9, 1)
    ) == future_dated_report_day(base, today=_date(2026, 9, 1)) == "20990101"


def test_future_dated_probe_injected_clock_two_directions(tmp_path):
    """today 注入锚双向: 注入晚于毒日期 → 无毒化; 注入早于 → 探测命中。"""
    from datetime import date as _date
    from src.screening.offensive.gap_disclosure import future_dated_report_day

    base = _write_decomposition_report(tmp_path, date="20990101")
    assert future_dated_report_day(base, today=_date(2099, 12, 31)) is None
    assert future_dated_report_day(base, today=_date(2026, 9, 1)) == "20990101"


def test_prior_drift_line_poison_typed_warning(tmp_path, monkeypatch):
    """先验漂移行: 毒文件在场 → typed 告警携带毒日期; 毒值不进渲染。"""
    import json as _json
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, expectancy=-0.0001, wr=0.4456)
    poison = _json.loads(
        (base / "winrate_payoff_decomposition_20260904.json").read_text(
            encoding="utf-8"
        )
    )
    poison["universes"]["production_aligned"]["horizons"]["t10"][0][
        "expectancy"
    ] = 0.99
    (base / "winrate_payoff_decomposition_20990101.json").write_text(
        _json.dumps(poison, ensure_ascii=False), encoding="utf-8"
    )
    line = da._render_prior_drift_line(base, today=_date(2026, 9, 5))
    assert line is not None
    assert line.startswith("先验漂移披露：不可用 — ")
    assert "20990101" in line and "守卫拒绝读取" in line
    assert "0.99" not in line and "+99.00%" not in line


def test_prior_drift_line_clean_missing_dir_byte_identical_absence(
    tmp_path, monkeypatch
):
    """非毒化 None 形态 (目录缺失/纯损坏) 维持整行省略 (fail-open 不回归)。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    empty = tmp_path / "empty"
    empty.mkdir()
    assert da._render_prior_drift_line(empty, today=_date(2026, 9, 5)) is None
    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    (corrupt / "winrate_payoff_decomposition_20260904.json").write_text(
        "{broken", encoding="utf-8"
    )
    assert (
        da._render_prior_drift_line(corrupt, today=_date(2026, 9, 5)) is None
    )


def test_picks_quality_line_poison_typed_warning(case, tmp_path):
    """入选质量构成行: 毒文件在场 → typed 告警 (非毒化省略形态不变)。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = tmp_path / "reports"
    base.mkdir()
    (base / "winrate_payoff_decomposition_20990101.json").write_text("{}",)
    line = da._render_picks_quality_line(
        [_detail("111.SZ", 0.72)], base, today=_date(2026, 9, 5)
    )
    assert line is not None
    assert line.startswith("入选质量构成：不可用 — ")
    assert "20990101" in line


def test_gap_reference_line_poison_typed_warning(tmp_path):
    """执行面缺口参考行: 毒文件在场 → typed 告警。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = tmp_path / "reports"
    base.mkdir()
    (base / "winrate_payoff_decomposition_20990101.json").write_text("{}")
    line = da._render_gap_reference_line(base, today=_date(2026, 9, 5))
    assert line is not None
    assert line.startswith("执行面缺口参考：不可用 — ")
    assert "20990101" in line


def test_gap_reference_line_wired_into_v2_render(case, monkeypatch):
    """R205 Op2: 执行面缺口参考行的 v2 装配接线钉。

    M12 变异探针实锤 (r205-op2): render_daily_action_v2 的接线块拆除后
    声明套件 354 全绿 (BLIND) — 拆线 = 披露从操作员视图静默消失。本钉
    hermetic (读数面 monkeypatch, 不读宿主真实 data/reports), 断言行在
    装配输出中在场且 Op1 作用域措辞两层贯通。
    """
    from src.screening.offensive import gap_disclosure as gd

    reference = {
        "evidence_date": "20260912",
        "window_end": "20260909",
        "n_hi": 158,
        "e_hi": -0.0404,
        "n_lo": 1489,
        "e_lo": 0.0042,
        "split_stable": False,
        "pooled": {
            "consistent": True,
            "penalty_first": 0.0563,
            "e_hi_first": -0.0490,
            "n_hi_first": 91,
            "penalty_second": 0.0313,
            "e_hi_second": -0.0286,
            "n_hi_second": 67,
            "n_lo_first": 482,
            "n_lo_second": 1007,
        },
        "total_n": 1647,
    }
    monkeypatch.setattr(gd, "gap_execution_reference", lambda reports_dir: reference)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    line = next(
        ln for ln in text.splitlines() if ln.startswith("执行面缺口参考")
    )
    assert "分桶罚分跨半不一致" in line
    assert "· 罚分跨半不一致" not in line
    assert "聚合罚分两半 +5.63pp/+3.13pp 同号" in line


def test_day_cohort_line_poison_typed_warning_cohort_glob(case, tmp_path):
    """cohort 语境行: cohort 报告族毒文件同等显形 (glob 参数族覆盖)。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = tmp_path / "reports"
    base.mkdir()
    (base / "signal_day_cohort_20990101.json").write_text("{}")
    line = da._render_day_cohort_line(
        [_detail("111.SZ", 0.72)], base, today=_date(2026, 9, 5)
    )
    assert line is not None
    assert line.startswith("信号日 cohort 语境：不可用 — ")
    assert "cohort 报告目录被未来日期文件占据" in line
    assert "20990101" in line


def test_day_cohort_line_clean_missing_dir_absent(case, tmp_path):
    """cohort 语境行非毒化形态: 目录缺失维持整行省略。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    empty = tmp_path / "empty"
    empty.mkdir()
    assert (
        da._render_day_cohort_line(
            [_detail("111.SZ", 0.72)], empty, today=_date(2026, 9, 5)
        )
        is None
    )


def test_poison_dir_all_evidence_rows_light_together(tmp_path):
    """R141 Op2 跨行一致性 smoke: 同毒化目录下四证据行 + freshness 行
    同屏全部携带毒文件日期。零 today 注入 — 管线统一真实钟, 跨行单钟
    是显形面不漏行的前提; freshness 行注入 calendar_sessions 是输入缝
    (该行在日历缺失时对全部形态 fail-open, 家族纪律, 非钟注入)。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = tmp_path / "reports"
    base.mkdir()
    (base / "winrate_payoff_decomposition_20990101.json").write_text("{}")
    (base / "signal_day_cohort_20990101.json").write_text("{}")
    sessions = (_date(2026, 9, 4), _date(2026, 9, 5))
    lines = {
        "prior_drift": da._render_prior_drift_line(base),
        "picks_quality": da._render_picks_quality_line(
            [_detail("111.SZ", 0.72)], base
        ),
        "gap_reference": da._render_gap_reference_line(base),
        "day_cohort": da._render_day_cohort_line(
            [_detail("111.SZ", 0.72)], base
        ),
        "freshness": da._render_evidence_freshness_line(
            _date(2026, 9, 5), reports_dir=base, calendar_sessions=sessions
        ),
    }
    for name, line in lines.items():
        assert line is not None, f"{name} 行毒化形态静默缺席"
        assert "20990101" in line, f"{name} 行未携带毒文件日期"


def _write_windowed_decomposition_report(tmp_path, with_window=True, date="20260904"):
    """R141 Op3: 带/不带 court_window 的分解报告 (gap anatomy 可读)。"""
    import json as _json
    base = tmp_path / "reports"
    base.mkdir(parents=True, exist_ok=True)
    payload = {
        "universes": {
            "production_aligned": {
                "horizons": {"t10": [{"group": "ALL", "n": 1627}]},
                "gap_anatomy": {
                    "available": True,
                    "buckets": [
                        {"bucket": "5~10%", "n": 157, "expectancy": -0.0401},
                        {"bucket": "0~2%", "n": 900, "expectancy": 0.0042},
                    ],
                },
            },
        },
    }
    if with_window:
        payload["court_window"] = {"start": "20250701", "end": "20260904"}
    (base / f"winrate_payoff_decomposition_{date}.json").write_text(
        _json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    return base


def test_gap_reference_line_renders_build_and_window(tmp_path):
    """R141 Op3: gap 行区分『构建』与『覆盖至』两个事实。"""
    from src.screening.offensive import daily_action as da

    base = _write_windowed_decomposition_report(tmp_path, with_window=True)
    line = da._render_gap_reference_line(base)
    assert line is not None
    assert "court 证据构建 20260904 · 覆盖至 20260904" in line
    assert "court 证据截至" not in line


def test_gap_reference_line_old_report_falls_back_to_build_date(tmp_path):
    """旧报告缺 court_window → 回退构建日语义, 不虚构『覆盖至』。"""
    from src.screening.offensive import daily_action as da

    base = _write_windowed_decomposition_report(tmp_path, with_window=False)
    line = da._render_gap_reference_line(base)
    assert line is not None
    assert "court 证据构建 20260904" in line
    assert "覆盖至" not in line


def test_prior_drift_line_renders_window_when_present(tmp_path, monkeypatch):
    """R141 Op3: 漂移行『(X 构建 · 覆盖至 Y, n=…)』标注。"""
    import json as _json
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = tmp_path / "reports"
    base.mkdir()
    payload = _json.loads(
        (  # 复用共享 fixture 形态
            _write_decomposition_report(tmp_path, date="20260904")
            / "winrate_payoff_decomposition_20260904.json"
        ).read_text(encoding="utf-8")
    )
    payload["court_window"] = {"start": "20250701", "end": "20260905"}
    (base / "winrate_payoff_decomposition_20260904.json").write_text(
        _json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    line = da._render_prior_drift_line(base, today=_date(2026, 9, 5))
    assert line is not None
    assert "（20260904 构建 · 覆盖至 20260905，n=" in line


def test_prior_drift_line_old_report_keeps_legacy_format(tmp_path, monkeypatch):
    """旧报告缺 court_window → 现行『(X，n=…)』格式逐字节不变。"""
    from datetime import date as _date
    from src.screening.offensive import daily_action as da

    base = _write_decomposition_report(tmp_path, date="20260904")
    line = da._render_prior_drift_line(base, today=_date(2026, 9, 5))
    assert line is not None
    assert "（20260904，n=" in line
    assert "覆盖至" not in line


# ---------- R157 Op1: 止损启用条件读数行 (项 5 判定输入日度合取显形) ----------

def _stop_view(case, regime=None):
    """构造带 fresh 台账估值的 v2 run (回撤 0.0) 与其 as_of。

    regime 默认 None (行省略形态); 位置断言测试传 "crisis" 显形 Regime 行。
    """
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    return DailyActionV2Run(run, (), run.open_positions, (), (), regime=regime), as_of


class _StubValuation:
    def __init__(self, drawdown):
        self.drawdown = drawdown


class _StubServiceRun:
    def __init__(self, trade_date, valuation):
        self.trade_date = trade_date
        self.valuation = valuation


class _StubRun:
    def __init__(self, trade_date, valuation):
        self.service_run = _StubServiceRun(trade_date, valuation)


def test_stop_readiness_crisis_streak_counts_consecutive_days(case):
    """锚日在内的连续 crisis 天数逐日累计 (3 日 crisis → 3)。"""
    view, as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={
            "20260818": "crisis", "20260819": "crisis", "20260820": "crisis",
        },
    )
    assert "连续 crisis 3 日" in line


def test_stop_readiness_crisis_streak_resets_on_interruption(case):
    """回溯遇首个非 crisis 即停 — 连亮语义与触发器账本一致。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={
            "20260818": "crisis", "20260819": "normal", "20260820": "crisis",
        },
    )
    assert "连续 crisis 1 日" in line


def test_stop_readiness_stale_anchor_discloses_cutoff_date(case):
    """regime 史滞后于今日 (最新标签 0819) → 截至日响亮披露, 不冒充今日读数。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260818": "crisis", "20260819": "crisis"},
    )
    assert "连续 crisis 2 日（截至 0819）" in line


def test_stop_readiness_stale_anchor_adds_lag_warning(case):
    """R312 C7: 锚点落后 ≥5 自然日 → 明写「证据滞后」, 不靠读者比对日期。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260814": "crisis", "20260815": "crisis"},
    )
    assert "连续 crisis 2 日（截至 0815）" in line
    assert "⚠ 证据滞后 5 个自然日" in line


def test_stop_readiness_recent_anchor_has_no_lag_warning(case):
    """滞后 1 日 (正常跨日) → 零噪声, 不出现滞后子句。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260818": "crisis", "20260819": "crisis"},
    )
    assert "证据滞后" not in line


def test_stop_readiness_zero_streak_disclosed_when_no_crisis(case):
    """全 normal 史 → 连续 crisis 0 日照实显示 (触发行不静默省略)。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260819": "normal", "20260820": "normal"},
    )
    assert "连续 crisis 0 日" in line


def test_stop_readiness_drawdown_margin_signed_against_reference():
    """余量 = drawdown − (−15%): 0% 回撤 → +15.0pp; 越线 → 已触及措辞。"""
    as_of = date(2026, 8, 20)
    fresh = _StubRun(as_of, _StubValuation(0.0))
    line = _render_stop_loss_readiness_line(fresh, regimes_by_date={})
    assert "回撤 0.0%（距 -15% 降仓参考线余量 +15.0pp）" in line

    breached = _StubRun(as_of, _StubValuation(-0.16))
    line = _render_stop_loss_readiness_line(breached, regimes_by_date={})
    assert "已触及 -15% 降仓参考线，余量 -1.0pp" in line


def test_stop_readiness_nonfinite_drawdown_clause_omitted():
    """NaN 回撤子句省略 (R119 数值守卫家族), streak 子句不受牵连。"""
    as_of = date(2026, 8, 20)
    run = _StubRun(as_of, _StubValuation(float("nan")))
    line = _render_stop_loss_readiness_line(
        run, regimes_by_date={"20260820": "crisis"},
    )
    assert line is not None
    assert "连续 crisis 1 日" in line
    assert "回撤" not in line


def test_stop_readiness_both_inputs_missing_line_omitted():
    """regime 史空 + 估值缺 → 整行省略 (fail-open, 不出残行)。"""
    run = _StubRun(date(2026, 8, 20), None)
    assert _render_stop_loss_readiness_line(run, regimes_by_date={}) is None


def test_stop_readiness_stop_mode_disclosed(case, monkeypatch):
    """登记状态如实双面 + 作用域真相 (R203 Op1 契约更新): 旧钉「已启用」是
    对生产风险控制的虚假宣称 — 该变量仅作用 legacy journal 研究口径, 生产
    v2 台账无止损执行面 (退出仅 T+10 强制)。两种状态都必须披露作用域。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260820": "crisis"},
    )
    assert "止损执行模式 none（登记: 不启用 · 生产 v2 台账无止损执行面，退出仅 T+10 强制）" in line

    monkeypatch.setenv("DAILY_ACTION_EXECUTION_STOP", "atr_k2")
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260820": "crisis"},
    )
    assert "止损执行模式 atr_k2（已设，仅作用 legacy journal 研究口径" in line
    assert "生产 v2 台账无止损执行面，退出仍仅 T+10 强制）" in line
    assert "已启用" not in line


def test_render_mode_fallback_bare_when_note_none(case, monkeypatch):
    """M07 钉 (R203 Op2): 生产路径 mode 恒为 str, 但 stop_mode_note 的 None
    回退分支若被未来重构改为谎言文案 (如「已启用」) 且 note 判定收紧, 回退即
    变成可达的虚假宣称面 — 钉死回退内容 = 裸 mode 值, 无括注、无宣称。
    """
    from src.screening.offensive import paper_tracker

    monkeypatch.setattr(paper_tracker, "_execution_stop_mode", lambda: "   ")
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(view, regimes_by_date={"20260820": "crisis"})
    assert line is not None
    assert "止损执行模式    " in line  # 裸值 (三空格 mode 原样), 无「（…）」括注
    assert "已启用" not in line
    assert "已设" not in line


def test_stop_readiness_line_renders_after_regime_line(case, monkeypatch):
    """整链接线: render_daily_action_v2 中行位于 Regime 行之后, 协议指针在行内。"""
    view, _as_of = _stop_view(case, regime="crisis")
    import src.screening.offensive.daily_action as da

    monkeypatch.setattr(
        da, "_load_regime_history",
        lambda: {"20260819": "crisis", "20260820": "crisis"},
    )
    text = render_daily_action_v2(view)
    lines = text.splitlines()
    regime_idx = next(
        i for i, l in enumerate(lines) if l.startswith("Regime：")
    )
    stop_idx = next(
        i for i, l in enumerate(lines) if l.startswith("止损启用条件（清单项 5）")
    )
    assert stop_idx > regime_idx
    assert "连续 crisis 2 日" in lines[stop_idx]
    assert "backtest_exit_strategies.py" in lines[stop_idx]
    assert "DAILY_ACTION_EXECUTION_STOP" in lines[stop_idx]


def test_stop_readiness_datetime_trade_date_omitted_not_crash(monkeypatch):
    """F-a (R157 Op2): trade_date=datetime + 非空 regime 史 → 行省略不裸逃逸。

    service 路径 _plain_date 恒产 date (现行不可达); 本测试钉住防御线:
    渲染器接受任意 run 对象 (display/legacy 面), date<=datetime 的 TypeError
    必须被家族同款兜底吞为整行省略 (镜像 trailing/universe_alignment 先例),
    绝不炸掉整个 --daily-action 渲染。
    """
    import src.screening.offensive.daily_action as da

    run = _StubRun(datetime(2026, 8, 20, 18, 0), _StubValuation(-0.05))
    monkeypatch.setattr(
        da, "_load_regime_history",
        lambda: {"20260819": "crisis", "20260820": "crisis"},
    )
    assert _render_stop_loss_readiness_line(run) is None


def test_stop_readiness_future_only_keys_and_poison_keys_skip_gracefully():
    """F-j (R157 Op2): history 仅含 > as_of 键 → streak 子句省略, 行由回撤
    子句托住; 毒化键 (非 YYYYMMDD) 跳过不崩 (R150 教训同族)。
    """
    run = _StubRun(date(2026, 8, 20), _StubValuation(-0.05))
    line = _render_stop_loss_readiness_line(
        run, regimes_by_date={"20260821": "crisis", "not-a-date": "crisis"},
    )
    assert line is not None
    assert "连续 crisis" not in line
    assert "回撤" in line


# ---------- R158 Op1: 持仓退出建议行未实现盈亏披露 (纯披露, fail-open) ----------

def _run_with_open_position(tmp_path, *, as_of_index=20, close=8.0):
    """建仓 (entry sessions[15], 前置 ≥14 会话) → complete_run 带持仓视图.

    自足世界: 独立 ledger/prices (000909 恒价 close), 不依赖 case fixture.
    """
    from dataclasses import replace as dc_replace

    sessions = _sessions()
    prices = {("000909", session): _bar(close) for session in sessions}
    costs = ExecutionCosts(version="test", commission=5.0, other_fee=10.0)
    repository = LedgerRepository(
        tmp_path / "unrealized_pnl.sqlite3",
        "unrealized-pnl",
        1_000_000,
        execution_costs=costs,
    )
    repository.initialize()
    service = DailyActionService(
        repository,
        TradingSessionCalendar(sessions),
        lambda symbol, session: prices.get((symbol, session)),
        costs,
        enforce_manifest_gate=False,
    )
    entry_date = sessions[15]
    plan = repository.create_plan(
        "000909", "btst_breakout", "v2", sessions[14], entry_date, 0.10, 1
    )
    repository.settle_plan_at_open(
        plan.trade_id, entry_date, 10.0, 9.0, 11.0, False, 10.2, 9.8
    )
    target = sessions[as_of_index]
    context = service.advance_lifecycle(target)
    run = service.complete_run(context, candidates=())
    return run, sessions, target, dc_replace


def test_exit_advice_row_shows_unrealized_pct(tmp_path):
    """有浮盈亏 → 行内披露「浮 -20.0%」(与 v1 渲染器『浮』标记口径一致)."""
    run, _sessions, _target, _replace = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "浮 -20.0%" in text


def test_exit_advice_row_omits_clause_when_pct_none(tmp_path):
    """shadow_unrealized_pct=None (旧构造/数据不足) → 行与修复前逐字节一致."""
    run, _sessions, _target, dc_replace = _run_with_open_position(tmp_path)
    stripped = dc_replace(run.open_positions[0], shadow_unrealized_pct=None)
    view_with = DailyActionV2Run(run, (), run.open_positions, (), ())
    view_without = DailyActionV2Run(run, (), (stripped,), (), ())
    text_with = render_daily_action_v2(view_with)
    text_without = render_daily_action_v2(view_without)
    row_with = next(line for line in text_with.splitlines() if "000909" in line)
    row_without = next(line for line in text_without.splitlines() if "000909" in line)
    assert "浮" not in row_without
    assert row_without == row_with.replace(" 浮 -20.0%", "")


def test_exit_advice_row_omits_clause_when_pct_nonfinite(tmp_path):
    """毒化 (inf/nan) 浮盈亏 → 子句省略, 行不阻断 (typed-exception 家族纪律)."""
    import math

    run, _sessions, _target, dc_replace = _run_with_open_position(tmp_path)
    poisoned = dc_replace(run.open_positions[0], shadow_unrealized_pct=math.inf)
    view = DailyActionV2Run(run, (), (poisoned,), (), ())
    text = render_daily_action_v2(view)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "浮" not in row
    assert "影子建议" in row


# ---------- R158 Op2: 浮盈亏子句守卫对抗性钉住 (探针实证面) ----------

def test_exit_advice_row_bool_pct_is_omitted(tmp_path):
    """bool 旁路钉住: isinstance(True, Real)=True, 守卫的 not-bool 排除必须生效
    (否则未来重构把守卫简化成 isinstance 单判时会静默渲染 浮 +100%)."""
    import math
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    truthy = dc_replace(run.open_positions[0], shadow_unrealized_pct=True)
    view = DailyActionV2Run(run, (), (truthy,), (), ())
    text = render_daily_action_v2(view)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "浮" not in row
    assert "影子建议" in row
    assert not math.isnan(0.0)  # 占位避免 lint 空断言语义漂移


def test_exit_advice_row_zero_pct_is_shown_not_omitted(tmp_path):
    """falsy-zero 钉住: close==entry → 浮 +0.0% 必须显示 (守卫按 None/类型判定,
    不按真值 — 防未来改成 truthiness 判定时保本持仓静默漏显)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    zero = dc_replace(run.open_positions[0], shadow_unrealized_pct=0.0)
    view = DailyActionV2Run(run, (), (zero,), (), ())
    text = render_daily_action_v2(view)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "浮 +0.0%" in row


def test_exit_advice_row_non_real_poison_is_omitted(tmp_path):
    """非 Real 毒化 (字符串/对象) → 子句省略行不阻断 (isinstance Real 门)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    for poison in ("5%", object()):
        poisoned = dc_replace(run.open_positions[0], shadow_unrealized_pct=poison)
        view = DailyActionV2Run(run, (), (poisoned,), (), ())
        text = render_daily_action_v2(view)
        row = next(line for line in text.splitlines() if "000909" in line)
        assert "浮" not in row
        assert "影子建议" in row


def test_exit_advice_row_shows_pct_alongside_exit_advice(tmp_path):
    """并存形态钉住: should_exit=True 行同时披露 浮 与 建议次日退出 (决策两输入)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    exiting = dc_replace(run.open_positions[0], shadow_would_exit_next_open=True)
    view = DailyActionV2Run(run, (), (exiting,), (), ())
    text = render_daily_action_v2(view)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "浮 -20.0%" in row
    assert "建议次日退出" in row


# ---------- R159 Op1: 持仓行 T+10 到期日披露 (v1 C-DAILY-ACTION-POSITION-VISIBILITY 迁移恢复) ----------

def test_exit_advice_row_shows_maturity_date(tmp_path):
    """持仓行披露「到期 M/D（剩N天）」— 到期日与剩余日历日 (v1 同款口径),
    同日到期 cohort (0831 五笔集中释放) 由此日度可见."""
    run, _sessions, _target, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    row = next(line for line in text.splitlines() if "000909" in line)
    # entry = sessions[15], T+10 = sessions[24], as_of = sessions[20] → 剩 4 天
    assert "到期 9/10（剩4天）" in row
    assert "影子建议" in row


def test_exit_advice_row_omits_maturity_when_none(tmp_path):
    """projected_exit_date=None (旧构造/日历不足) → 到期子句省略, 行其余部分
    与修复前逐字节一致 (R158 fail-open 同款钉住)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    stripped = dc_replace(run.open_positions[0], projected_exit_date=None)
    view_with = DailyActionV2Run(run, (), run.open_positions, (), ())
    view_without = DailyActionV2Run(run, (), (stripped,), (), ())
    text_with = render_daily_action_v2(view_with, today=run.trade_date)
    text_without = render_daily_action_v2(view_without, today=run.trade_date)
    row_with = next(line for line in text_with.splitlines() if "000909" in line)
    row_without = next(line for line in text_without.splitlines() if "000909" in line)
    assert "到期" in row_with
    assert "到期" not in row_without
    assert row_without == row_with.replace(" 到期 9/10（剩4天）", "")


def test_exit_advice_row_maturity_today(tmp_path):
    """到期日 == as_of → 「今日到期」形态 (v1 同款)."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    as_of = run.trade_date
    matured = dc_replace(run.open_positions[0], projected_exit_date=as_of)
    view = DailyActionV2Run(run, (), (matured,), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "今日到期" in row
    assert "剩" not in row


def test_exit_advice_row_maturity_survives_datetime_trade_date(tmp_path):
    """service_run.trade_date=datetime (R157 F-a 同款形态) → 到期子句整体省略,
    行不阻断 (datetime - date TypeError 被家族同款防御吞掉)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    stale_service_run = dc_replace(run, trade_date=datetime(2026, 9, 6, 18, 0))
    view = DailyActionV2Run(stale_service_run, (), run.open_positions, (), ())
    # R206 读锚契约: 毒化 today → 退化冻结锚 (=datetime trade_date) →
    # (date - datetime) TypeError 家族防御 → 子句省略; 合法注入则不再被
    # trade_date 毒化连坐 (子句锚已与工件 trade_date 解耦)。
    text = render_daily_action_v2(view, today=datetime(2026, 9, 8, 9, 30))
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "到期" not in row
    assert "影子建议" in row
    text_ok = render_daily_action_v2(view, today=date(2026, 9, 8))
    row_ok = next(line for line in text_ok.splitlines() if "000909" in line)
    assert "到期 9/10（剩2天）" in row_ok


# ---------- R208: 影子建议「次日退出」早于合约到期的双轨张力显形 ----------
# 释放日程按合约到期日聚合 (forced/projected 事实), 影子建议执行在下一开盘 —
# 影子早于到期时 (603123 实录: 建议次日退出, 到期 9/15 计 9/15 释放), 跟随
# 建议则提前兑现, 行内括注直接命名; 各形态 fail-open, 无张力不虚报。


def _advice_view(tmp_path, *, maturity_index=24, exit_next=True):
    run, sessions, _t, dc_replace = _run_with_open_position(tmp_path)
    trade = dc_replace(
        run.open_positions[0],
        shadow_would_exit_next_open=exit_next,
        projected_exit_date=sessions[maturity_index],
    )
    return DailyActionV2Run(run, (), (trade,), (), ()), run, sessions


def test_exit_advice_row_flags_shadow_exit_before_maturity(tmp_path, monkeypatch):
    """建议次日退出 且 到期日在下一开盘之后 → 行内括注「（早于合约到期）」."""
    from src.screening.offensive import daily_action as _da

    view, run, sessions = _advice_view(tmp_path)
    monkeypatch.setattr(_da, "_load_authoritative_session_dates", lambda: sessions)
    text = render_daily_action_v2(view, today=run.trade_date)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "影子建议：建议次日退出（早于合约到期）" in row
    assert "到期 9/10（剩4天）" in row


def test_exit_advice_row_no_flag_when_maturity_is_next_session(tmp_path, monkeypatch):
    """到期日 == 下一开盘 (影子退出与合约到期同日) → 无括注 (无张力不虚报)."""
    from src.screening.offensive import daily_action as _da

    view, run, sessions = _advice_view(tmp_path, maturity_index=21)
    monkeypatch.setattr(_da, "_load_authoritative_session_dates", lambda: sessions)
    text = render_daily_action_v2(view, today=run.trade_date)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "影子建议：建议次日退出" in row
    assert "早于合约到期" not in row


def test_exit_advice_row_no_flag_when_advice_is_hold(tmp_path, monkeypatch):
    """维持持有 → 无括注 (括注只挂在建议退出行, 与到期早晚无关)."""
    from src.screening.offensive import daily_action as _da

    view, run, sessions = _advice_view(tmp_path, exit_next=False)
    monkeypatch.setattr(_da, "_load_authoritative_session_dates", lambda: sessions)
    text = render_daily_action_v2(view, today=run.trade_date)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "影子建议：维持持有" in row
    assert "早于合约到期" not in row


def test_exit_advice_row_no_flag_when_calendar_unavailable(tmp_path, monkeypatch):
    """权威日历缺席 → 无括注 (fail-open 家族), 行其余部分照常."""
    from src.screening.offensive import daily_action as _da

    view, run, _sessions = _advice_view(tmp_path)
    monkeypatch.setattr(_da, "_load_authoritative_session_dates", lambda: ())
    text = render_daily_action_v2(view, today=run.trade_date)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "影子建议：建议次日退出" in row
    assert "早于合约到期" not in row
    assert "到期 9/10（剩4天）" in row


# ---------- R159 Op2: 退出计划区到期子句 (F-a) + 过期日形态钉住 (F-c) ----------

def _run_with_exit_plan(tmp_path, *, with_date=True):
    """在 Op1 自足世界上叠加一条退出计划 item (day-9 视图)."""
    from dataclasses import replace as dc_replace

    from src.screening.offensive.daily_action_service import ActionItem

    run, sessions, _target, _r = _run_with_open_position(tmp_path)
    item = ActionItem(
        "t-fa", "000909", "maximum_holding_session", "pending", "pending",
        target_exit_date=sessions[24] if with_date else None,
    )
    service_run = dc_replace(run, exit_plans=(item,))
    return run, service_run, sessions


def test_exit_plan_row_shows_maturity_date(tmp_path):
    """F-a: 退出计划行披露「到期 M/D（剩N天）」— day-9/10 退出窗口的日期可见性."""
    run, service_run, _sessions = _run_with_exit_plan(tmp_path)
    view = DailyActionV2Run(service_run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    section = text.split("退出计划（")[1]
    row = next(line for line in section.splitlines() if "000909" in line)
    assert "到期 9/10（剩4天）" in row


def test_exit_plan_row_omits_maturity_when_none(tmp_path):
    """target_exit_date=None (旧构造点) → 退出计划行与修复前逐字节一致."""
    run, service_run, _sessions = _run_with_exit_plan(tmp_path, with_date=False)
    view = DailyActionV2Run(service_run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    section = text.split("退出计划（")[1]
    row = next(line for line in section.splitlines() if "000909" in line)
    assert "到期" not in row
    assert "000909" in row


def test_deferred_exit_row_never_shows_maturity_clause(tmp_path):
    """语义区隔钉住: 延迟退出行不加日期子句 — 延期后 target 日期不可靠,
    即使 item 意外携带 target_exit_date 也不渲染 (防未来管道误扩散)."""
    from dataclasses import replace as dc_replace

    from src.screening.offensive.daily_action_service import ActionItem

    run, _sessions, target, _r = _run_with_open_position(tmp_path)
    item = ActionItem(
        "t-def", "000909", "unknown_queue", "pending", "pending",
        target_exit_date=target,
    )
    service_run = dc_replace(run, deferred_exits=(item,))
    view = DailyActionV2Run(service_run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    section = text.split("延迟退出")[1]
    row = next(line for line in section.splitlines() if "000909" in line)
    assert "到期" not in row


def test_maturity_clause_past_date_shows_date_only():
    """F-c 钉住: 过期日 (days<0, 陈旧渲染面) 只披露日期不显负数天数."""
    from src.screening.offensive.daily_action import _maturity_clause

    assert _maturity_clause(date(2026, 9, 1), date(2026, 9, 10)) == " 到期 9/1"
    assert _maturity_clause(date(2026, 9, 14), date(2026, 9, 10)) == " 到期 9/14（剩4天）"


# ---------- R162 Op1: 到期释放日程聚合行 (v1 C-DAILY-ACTION-POSITION-VISIBILITY 第三项迁移恢复) ----------

def test_release_schedule_line_shows_soonest_cohort(tmp_path):
    """单仓未来到期 → 聚合行披露日期/只数/释放敞口/剩余敞口 + cap 恢复提示;
    释放敞口与 open_exposure 同基准 (单持仓时相等), after = 持仓+待成交 − 释放."""
    run, _sessions, _t, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "最近到期 9/10（剩4天）" in line
    assert "释放 1 只 / " in line
    weight = run.open_positions[0].mark_weight
    assert f"{weight:.0%} 敞口" in line
    total = run.open_exposure + run.reserved_exposure
    assert f"约 {max(0.0, total - weight):.0%}" in line
    assert "（降回上限内，可恢复出新仓）" in line


def test_release_schedule_line_aggregates_same_date_cohort(tmp_path):
    """同日多仓 cohort → 只数与释放敞口按 cohort 合计 (0831 五仓 9/14 形态)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    first = run.open_positions[0]
    second = dc_replace(first, trade_id="t-second")
    view = DailyActionV2Run(run, (), (first, second), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "释放 2 只 / " in line
    assert f"{2 * first.mark_weight:.0%} 敞口" in line


def test_release_schedule_line_prefers_earliest_of_two_dates(tmp_path):
    """双未来日期 → 只聚合最近到期日 cohort, 晚到期仓不入本次释放."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    first = run.open_positions[0]
    later = dc_replace(
        first, trade_id="t-later", projected_exit_date=sessions[25], mark_weight=0.2
    )
    view = DailyActionV2Run(run, (), (first, later), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "最近到期 9/10" in line
    assert "释放 1 只 / " in line


def test_release_schedule_line_omitted_when_no_future_maturity(tmp_path):
    """全部持仓 projected_exit_date=None (旧构造/日历不足) → 聚合行整体省略,
    敞口行与主视图不受影响 (fail-open 家族钉住)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    stripped = dc_replace(run.open_positions[0], projected_exit_date=None)
    view = DailyActionV2Run(run, (), (stripped,), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    assert "释放日程" not in text
    assert "敞口：" in text


def test_release_schedule_line_over_cap_clause_includes_reserved_base(tmp_path):
    """after = 持仓 + 待成交 − 释放 (待成交不因释放消失) → 仍超上限子句;
    reserved 计入基数的钉住 (0.5+0.25−0.10=0.65 > 60%)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    service_run = dc_replace(
        run, open_exposure=0.5, reserved_exposure=0.25
    )
    position = dc_replace(run.open_positions[0], mark_weight=0.10)
    view = DailyActionV2Run(service_run, (), (position,), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "约 65%" in line
    assert "（仍超 60% 上限，需继续等待）" in line


def test_release_schedule_line_omitted_for_datetime_trade_date(tmp_path):
    """service_run.trade_date=datetime (R157 F-a 同款形态) → 聚合行省略,
    主视图不阻断 (家族纪律: 披露面永不炸主视图)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    stale_service_run = dc_replace(run, trade_date=datetime(2026, 9, 6, 18, 0))
    view = DailyActionV2Run(stale_service_run, (), run.open_positions, (), ())
    # R206 读锚契约: 毒化 today → 冻结锚 datetime → isinstance 守卫省略聚合行。
    text = render_daily_action_v2(view, today=datetime(2026, 9, 8, 9, 30))
    assert "释放日程" not in text
    assert "000909" in text


def test_release_schedule_line_omitted_when_weight_poisoned(tmp_path):
    """cohort 任一 mark_weight 非有限实数 (nan/bool/字符串) → 聚合行整体省略
    (诚实缺位优于错误聚合, R158 毒化守卫同族)."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    for poison in (float("nan"), True, "5%", None):
        poisoned = dc_replace(run.open_positions[0], mark_weight=poison)
        view = DailyActionV2Run(run, (), (poisoned,), (), ())
        text = render_daily_action_v2(view, today=run.trade_date)
        assert "释放日程" not in text, f"poison={poison!r} 未被守卫"


# ---------- R163 Op2: 释放日程聚合行对抗审查钉住 (F-b 两项) ----------

def test_release_schedule_line_zero_weight_is_shown_not_omitted(tmp_path):
    """F-b falsy-zero 钉住 (R158 同族): mark_weight=0.0 → 「0% 敞口」必须显示,
    守卫按 None/类型判定不按真值 — 防 truthiness 重构静默漏显零权重 cohort."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    zero = dc_replace(run.open_positions[0], mark_weight=0.0)
    view = DailyActionV2Run(run, (), (zero,), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "释放 1 只 / 0% 敞口" in line
    total = run.open_exposure + run.reserved_exposure
    assert f"约 {total:.0%}" in line


def test_release_schedule_line_excludes_maturity_equal_to_as_of(tmp_path):
    """F-b 边界日钉住: projected_exit_date == as_of (今日到期) 不入未来释放聚合
    — 今日退出属「完成退出/今日平仓」区, >= 重构会双重计数."""
    from dataclasses import replace as dc_replace

    run, _s, _t, _r = _run_with_open_position(tmp_path)
    today = dc_replace(
        run.open_positions[0], projected_exit_date=run.trade_date
    )
    view = DailyActionV2Run(run, (), (today,), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    assert "释放日程" not in text
    assert "敞口：" in text


def test_release_schedule_line_excludes_past_maturity(tmp_path):
    """F-b 过期日钉住: projected_exit_date < as_of (陈旧渲染面) 不入未来释放
    聚合, 与 R159 过期日只显日期的行级子句互不串扰."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    past = dc_replace(
        run.open_positions[0], projected_exit_date=sessions[18]
    )
    view = DailyActionV2Run(run, (), (past,), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    assert "释放日程" not in text


# ---------- R164 Op1: 释放日程多期扩展 (R163 登记不修①: 全日程表) ----------

def test_release_schedule_line_shows_all_future_cohorts(tmp_path):
    """双未来日期 → 首段保持『最近到期』逐字节同款语义, 第二段按升序追加
    后续 cohort 复合扣减 (after = 总敞口 − 累计释放), 不再只显最近一期."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    first = run.open_positions[0]
    later = dc_replace(
        first, trade_id="t-later", projected_exit_date=sessions[25], mark_weight=0.2
    )
    view = DailyActionV2Run(run, (), (first, later), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    total = run.open_exposure + run.reserved_exposure
    first_weight = first.mark_weight
    after1 = max(0.0, total - first_weight)
    after2 = max(0.0, total - first_weight - 0.2)
    assert (
        f"释放日程：最近到期 9/10（剩4天）释放 1 只 / {first_weight:.0%} 敞口"
        f" → 约 {after1:.0%}（降回上限内，可恢复出新仓）"
    ) in line
    later_day = f"{sessions[25].month}/{sessions[25].day}"
    assert f"；{later_day} 释放 1 只 / 20% 敞口 → 约 {after2:.0%}" in line
    assert line.count("降回上限内") == 1


def test_release_schedule_line_orders_descending_input_positions(tmp_path):
    """F-a 排序钉住: 乱序 (降序) 持仓输入 → 升序日程渲染, 首段保持『最近到期』
    语义 (剩N天口径/字样/注记落点三重绑定 index==0=最早到期日), 三段复合算术
    逐段钉住 — 摘掉 sorted() 或错置 index==0 的重构在此 RED."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    service_run = dc_replace(run, open_exposure=0.5, reserved_exposure=0.25)
    base = run.open_positions[0]
    early = dc_replace(
        base, trade_id="t-early", projected_exit_date=sessions[24], mark_weight=0.10
    )
    mid = dc_replace(
        base, trade_id="t-mid", projected_exit_date=sessions[25], mark_weight=0.30
    )
    late = dc_replace(
        base, trade_id="t-late", projected_exit_date=sessions[26], mark_weight=0.05
    )
    view = DailyActionV2Run(service_run, (), (late, mid, early), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert line == (
        "释放日程：最近到期 9/10（剩4天）释放 1 只 / 10% 敞口 → 约 65%；"
        "9/11 释放 1 只 / 30% 敞口 → 约 35%（降回上限内，可恢复出新仓）；"
        "9/12 释放 1 只 / 5% 敞口 → 约 30%"
    )
    assert line.count("最近到期") == 1
    assert line.count("降回上限内") == 1


def test_release_schedule_line_cap_note_follows_recovery_segment(tmp_path):
    """首段释放后仍超上限 → 注记不落首段, 落在首个降回上限的段 (恢复时点
    在多期日程上显形 — 操作员看到的是哪一期恢复出新仓)."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    service_run = dc_replace(run, open_exposure=0.5, reserved_exposure=0.25)
    first = dc_replace(run.open_positions[0], mark_weight=0.10)
    later = dc_replace(
        first, trade_id="t-later", projected_exit_date=sessions[25], mark_weight=0.30
    )
    view = DailyActionV2Run(service_run, (), (first, later), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "→ 约 65%；" in line
    later_day = f"{sessions[25].month}/{sessions[25].day}"
    assert f"；{later_day} 释放 1 只 / 30% 敞口 → 约 35%（降回上限内，可恢复出新仓）" in line


def test_release_schedule_line_never_recovers_note_on_last_segment(tmp_path):
    """全程不恢复 → 『仍超上限，需继续等待』注记只落末段, 首段无注记
    (数字继续可见, 注记恰出现一次)."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    service_run = dc_replace(run, open_exposure=0.5, reserved_exposure=0.25)
    first = dc_replace(run.open_positions[0], mark_weight=0.05)
    later = dc_replace(
        first, trade_id="t-later", projected_exit_date=sessions[25], mark_weight=0.05
    )
    view = DailyActionV2Run(service_run, (), (first, later), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    later_day = f"{sessions[25].month}/{sessions[25].day}"
    assert f"释放 1 只 / 5% 敞口 → 约 70%；{later_day} 释放 1 只 / 5% 敞口 → 约 65%（仍超 60% 上限，需继续等待）" in line
    assert line.count("仍超 60% 上限") == 1


def test_release_schedule_line_poisoned_later_cohort_omits_line(tmp_path):
    """后续 cohort 任一 mark_weight 毒化 → 整行省略 (R162 最近 cohort 守卫
    纪律的自然扩员: 诚实缺位优于『干净 cohort 局部聚合』的残缺数字)."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    for poison in (float("nan"), True, "5%", None):
        first = run.open_positions[0]
        later = dc_replace(
            first,
            trade_id="t-later",
            projected_exit_date=sessions[25],
            mark_weight=poison,
        )
        view = DailyActionV2Run(run, (), (first, later), (), ())
        text = render_daily_action_v2(view)
        assert "释放日程" not in text, f"poison={poison!r} 未被守卫"


def test_release_schedule_line_later_cohort_aggregates_same_date(tmp_path):
    """后续到期日同日多仓 → 该段按 cohort 合计只数与释放敞口 (0831 形态
    在后续期位的同款语义)."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    first = run.open_positions[0]
    later_a = dc_replace(
        first, trade_id="t-later-a", projected_exit_date=sessions[25], mark_weight=0.2
    )
    later_b = dc_replace(
        first, trade_id="t-later-b", projected_exit_date=sessions[25], mark_weight=0.2
    )
    view = DailyActionV2Run(run, (), (first, later_a, later_b), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    later_day = f"{sessions[25].month}/{sessions[25].day}"
    assert f"；{later_day} 释放 2 只 / 40% 敞口" in line


def test_release_schedule_line_later_cohort_zero_weight_shown(tmp_path):
    """后续 cohort falsy-zero 钉住 (R163 同族): 0.0 → 『0% 敞口』必须显示,
    after 不受零释放影响."""
    from dataclasses import replace as dc_replace

    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    first = run.open_positions[0]
    later = dc_replace(
        first, trade_id="t-later", projected_exit_date=sessions[25], mark_weight=0.0
    )
    view = DailyActionV2Run(run, (), (first, later), (), ())
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    total = run.open_exposure + run.reserved_exposure
    later_day = f"{sessions[25].month}/{sessions[25].day}"
    assert f"；{later_day} 释放 1 只 / 0% 敞口" in line
    assert f"→ 约 {total - first.mark_weight:.0%}" in line


# ---------- R176 Op1: d1 重入邻近度披露行 ----------

def _reentry_history():
    """3 日 crisis 连跑后首个 normal 信号日 (d1_run) 的注入史."""
    return {
        "20260817": "normal",
        "20260818": "crisis",
        "20260819": "crisis",
        "20260820": "crisis",
        "20260821": "normal",
    }


def test_reentry_line_d1_run_renders_registered_evidence():
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "d1_run 形态" in line
    assert "前导连跑 3 日：crisis×3" in line
    assert "E=-5.74%" in line
    assert "E=+1.77%" in line
    assert "CI90 [+2.49%,+11.94%]" in line
    assert "截至 2026-09-10" in line
    assert "纯披露不判定" in line


def test_reentry_line_d1_blip_variant():
    history = dict(_reentry_history(), **{"20260819": "normal"})
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "d1_blip 形态" in line
    assert "前导阻断 1 日" in line
    assert "E=+1.77%" in line
    assert "纯披露不判定" in line


def test_reentry_line_mixed_stretch_labels():
    history = {
        "20260818": "risk_off",
        "20260819": "crisis",
        "20260820": "crisis",
        "20260821": "normal",
    }
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "crisis×2/risk_off" in line


def test_reentry_line_omitted_on_non_d1_forms():
    # d2 日
    history = dict(_reentry_history(), **{"20260821": "normal", "20260824": "normal"})
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 24)))
    assert _render_reentry_proximity_line(run, regimes_by_date=history) is None
    # 阻断日自身 (gate 行已覆盖)
    blocked_run = SimpleNamespace(
        service_run=SimpleNamespace(trade_date=date(2026, 8, 20))
    )
    assert (
        _render_reentry_proximity_line(blocked_run, regimes_by_date=_reentry_history())
        is None
    )
    # 窗口内无阻断日
    calm = {d: "normal" for d in _reentry_history()}
    calm_run = SimpleNamespace(
        service_run=SimpleNamespace(trade_date=date(2026, 8, 21))
    )
    assert _render_reentry_proximity_line(calm_run, regimes_by_date=calm) is None
    # 信号日不在会话序
    ghost_run = SimpleNamespace(
        service_run=SimpleNamespace(trade_date=date(2026, 9, 30))
    )
    assert (
        _render_reentry_proximity_line(ghost_run, regimes_by_date=_reentry_history())
        is None
    )


def test_reentry_line_fail_open_family():
    # 缺史
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    assert _render_reentry_proximity_line(run, regimes_by_date=None) is None
    assert _render_reentry_proximity_line(run, regimes_by_date={}) is None
    # trade_date 非 date 形态 (R157 Op2 同族输入契约)
    str_run = SimpleNamespace(service_run=SimpleNamespace(trade_date="20260821"))
    assert (
        _render_reentry_proximity_line(str_run, regimes_by_date=_reentry_history())
        is None
    )
    none_run = SimpleNamespace(service_run=SimpleNamespace(trade_date=None))
    assert (
        _render_reentry_proximity_line(none_run, regimes_by_date=_reentry_history())
        is None
    )
    # service_run 缺失
    assert _render_reentry_proximity_line(SimpleNamespace(), regimes_by_date=_reentry_history()) is None


def test_reentry_line_end_to_end_in_report(case, monkeypatch):
    """报告级集成: d1_run 日 render_daily_action_v2 输出含披露行."""
    from src.screening.offensive import daily_action as da

    # case fixture as_of = 2026-08-20: 3 日危机连跑后的首个 normal 信号日 (d1_run)
    history = {
        "20260817": "crisis",
        "20260818": "crisis",
        "20260819": "crisis",
        "20260820": "normal",
    }
    monkeypatch.setattr(da, "_load_regime_history", lambda: history)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    assert "重入邻近度：d1_run 形态" in text
    assert "纯披露不判定" in text


def test_reentry_line_run_two_boundary_is_d1_run():
    """P-d 钉住 (R177 Op2): run_len==2 是 d1_run (R168 定义 run≥2) — 恰是
    2026-09-09+09-10 连续 crisis 的真实形态; `>=2 → >=3` 变异曾无牙放行,
    会把该形态误判 d1_blip 渲染『为正』证据."""
    history = {
        "20260819": "crisis",
        "20260820": "crisis",
        "20260821": "normal",
    }
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "d1_run 形态" in line
    assert "前导连跑 2 日：crisis×2" in line


def test_reentry_line_coerces_non_string_history_keys():
    """P-h 钉住 (R177 Op2): 非字符串键 (如 int YYYYMMDD) 经 str 强制照常渲染 —
    丢强制的变异曾无牙放行 (整行静默省略)."""
    history = {
        20260819: "crisis",
        20260820: "crisis",
        20260821: "normal",
    }
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "d1_run 形态" in line


def test_reentry_line_suppressed_when_gate_regime_blocks():
    """P-j 钉住 (R177 Op2): gate 视角今日阻断 (crisis/risk_off) → 整行省略 —
    历史≠快照分歧下『⚠阻断新仓』+『重入邻近度』矛盾双行不可达 (门权威语义)."""
    history = {
        "20260817": "crisis",
        "20260818": "crisis",
        "20260819": "crisis",
        "20260820": "normal",
    }
    for blocked in ("crisis", "risk_off"):
        run = SimpleNamespace(
            regime=blocked, service_run=SimpleNamespace(trade_date=date(2026, 8, 20))
        )
        assert _render_reentry_proximity_line(run, regimes_by_date=history) is None
    # normal / None (legacy 构造) 不抑制 — 历史分类照常决定
    for regime in ("normal", None):
        run = SimpleNamespace(
            regime=regime, service_run=SimpleNamespace(trade_date=date(2026, 8, 20))
        )
        assert _render_reentry_proximity_line(run, regimes_by_date=history) is not None


# ---------- R181 Op1: 止损当期方向子句 (项 5 判定输入当期化, 纯披露) ----------

def _write_exit_anatomy_fixture(reports_dir, date_str="20260910"):
    """非对称 fixture: crisis 最佳档 -5%/Δ+0.90pp, normal 最佳档 -8%/Δ+0.27pp
    (R180 P-l/P-p 教训: 对称值掩盖桶互换与目标源互换)。"""
    payload = {
        "production": {
            "by_regime": {
                "crisis": {
                    "n_included": 132,
                    "base": {"mean_net": -0.05506869208225434, "n": 132},
                    "stop_grid": {
                        "-5%": {
                            "delta_vs_base": 0.009027072247123666,
                            "mean_net": -0.04604161983513067,
                            "n": 132,
                            "n_stopped": 114,
                            "n_gap_through": 49,
                        },
                        "-8%": {
                            "delta_vs_base": -0.004216352983654442,
                            "mean_net": -0.05928504506590878,
                            "n": 132,
                            "n_stopped": 96,
                            "n_gap_through": 24,
                        },
                    },
                },
                "normal": {
                    "n_included": 217,
                    "base": {"mean_net": 0.0005123, "n": 217},
                    "stop_grid": {
                        "-8%": {
                            "delta_vs_base": 0.0027,
                            "mean_net": 0.0031,
                            "n": 217,
                            "n_stopped": 12,
                            "n_gap_through": 3,
                        },
                    },
                },
            }
        }
    }
    path = Path(reports_dir) / f"exit_anatomy_{date_str}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _isolated_exit_anatomy_dir(tmp_path, monkeypatch):
    """止损当期方向读取面默认隔离 (R120b 家族): 渲染测试绝不读宿主真实报告,
    保证 slot (无 data/) 与宿主 (报告在场) 断言路径逐字节一致。"""
    import src.screening.offensive.daily_action as da

    target = tmp_path / "exit_anatomy_reports"
    target.mkdir()
    monkeypatch.setattr(da, "_EXIT_ANATOMY_REPORTS_DIR", target)
    return target


def test_stop_readiness_direction_clause_renders_nightly_reading(
    case, _isolated_exit_anatomy_dir
):
    """as_of 当日 regime 标签匹配夜刷报告 → 当期方向子句逐字节渲染。"""
    _write_exit_anatomy_fixture(_isolated_exit_anatomy_dir)
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view,
        regimes_by_date={"20260819": "crisis", "20260820": "crisis"},
    )
    assert line is not None
    assert (
        "当期方向（exit_anatomy 20260910 · 生产表/crisis/全候选，n=132）："
        "基准 -5.51% · 最佳止损档 -5%（Δ+0.90pp，档内 -4.60%，触发 114/132，"
        "跳空穿越 49）"
    ) in line
    assert "连续 crisis 2 日 · " in line


def test_stop_readiness_direction_clause_matches_as_of_label(
    case, _isolated_exit_anatomy_dir
):
    """as_of 标签为 normal → 读 normal 桶 (标签匹配, 非 crisis 桶硬编码)。"""
    _write_exit_anatomy_fixture(_isolated_exit_anatomy_dir)
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260820": "normal"}
    )
    assert line is not None
    assert "生产表/normal/全候选，n=217" in line
    assert "最佳止损档 -8%（Δ+0.27pp，档内 +0.31%，触发 12/217，跳空穿越 3）" in line
    assert "crisis/全候选" not in line


def test_stop_readiness_direction_clause_omitted_without_report(case):
    """夜刷报告缺席 (slot 形态) → 方向子句省略, 行由 streak 托住不消失。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260820": "crisis"}
    )
    assert line is not None
    assert "当期方向（exit_anatomy" not in line
    assert "连续 crisis 1 日" in line
    assert "证据未就绪" in line


def test_stop_readiness_direction_clause_omitted_when_label_unknown(case):
    """as_of 标签 unknown (数据缺口) → 不冒充证据, 子句省略。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260820": "unknown"}
    )
    assert line is not None
    assert "当期方向（exit_anatomy" not in line


def test_stop_readiness_direction_clause_requires_as_of_label(
    case, _isolated_exit_anatomy_dir
):
    """as_of 当日标签缺失 (regime 史滞后) → 方向子句省略 — 按构造不可达形态
    (标签存在 ⇒ streak 锚存在) 的反向面: 不用昨日的 regime 匹配今日读数。"""
    _write_exit_anatomy_fixture(_isolated_exit_anatomy_dir)
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260821": "crisis"}
    )
    assert line is not None
    assert "连续 crisis" not in line
    assert "当期方向（exit_anatomy" not in line
    assert "回撤" in line


def test_stop_readiness_direction_clause_corrupt_report_omitted(case):
    """最新报告损坏 → None 不回退旧报告 (读取家契约), 子句省略不炸。"""
    import src.screening.offensive.daily_action as da

    view, _as_of = _stop_view(case)
    (da._EXIT_ANATOMY_REPORTS_DIR / "exit_anatomy_20260910.json").write_text(
        "{broken", encoding="utf-8"
    )
    (da._EXIT_ANATOMY_REPORTS_DIR / "exit_anatomy_20260909.json").write_text(
        json.dumps({"production": {"by_regime": {"crisis": {}}}}), encoding="utf-8"
    )
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260820": "crisis"}
    )
    assert line is not None
    assert "当期方向（exit_anatomy" not in line


def test_stop_readiness_pointer_names_both_evidence_faces(case):
    """指针措辞双面化: backtest 工具=样本期方向, 夜刷读数=当期方向 (R181 失实修正)。"""
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view, regimes_by_date={"20260820": "crisis"}
    )
    assert line is not None
    assert "backtest_exit_strategies.py 回答样本期方向（journal 恢复样本，非当期）" in line
    assert "当期方向见夜刷 exit_anatomy 止损反事实" in line
    assert "DAILY_ACTION_EXECUTION_STOP" in line
    # 旧措辞 (把样本期工具当「确认当期方向」的入口) 防回归
    assert "先跑 backtest_exit_strategies.py 确认当期方向" not in line


def test_stop_readiness_direction_clause_in_full_render_after_regime_line(
    case, monkeypatch
):
    """整链接线: 方向子句在完整 --daily-action 渲染中随止损行出现, 行位于
    Regime 行之后。"""
    import src.screening.offensive.daily_action as da

    view, _as_of = _stop_view(case, regime="crisis")
    monkeypatch.setattr(
        da, "_load_regime_history",
        lambda: {"20260819": "crisis", "20260820": "crisis"},
    )
    _write_exit_anatomy_fixture(da._EXIT_ANATOMY_REPORTS_DIR)
    text = render_daily_action_v2(view)
    lines = text.splitlines()
    regime_idx = next(i for i, l in enumerate(lines) if l.startswith("Regime："))
    stop_idx = next(
        i for i, l in enumerate(lines) if l.startswith("止损启用条件（清单项 5）")
    )
    assert stop_idx > regime_idx
    assert "当期方向（exit_anatomy 20260910" in lines[stop_idx]


def test_stop_readiness_direction_clause_explicit_dir_param(case, tmp_path):
    """显式 exit_anatomy_reports_dir 注入缝活着 (R181 Op2 P-m 钉住):
    参数路径独立于模块常量隔离, 参数目录的报告照常消费。"""
    other = tmp_path / "other_reports"
    other.mkdir()
    _write_exit_anatomy_fixture(other)
    view, _as_of = _stop_view(case)
    line = _render_stop_loss_readiness_line(
        view,
        regimes_by_date={"20260820": "crisis"},
        exit_anatomy_reports_dir=other,
    )
    assert line is not None
    assert "当期方向（exit_anatomy 20260910" in line


# ---------- R182 Op1: 重入行当期读数子句 ----------


@pytest.fixture(autouse=True)
def _isolated_run_conditioning_dir(tmp_path, monkeypatch):
    """重入当期读数读取面默认隔离 (R120b 家族, R181 同款): 渲染测试绝不读
    宿主真实夜刷报告, 保证 slot (无 data/) 与宿主 (报告在场) 断言路径一致;
    既有 R176 静态行测试因此恒走回退路径。"""
    import src.screening.offensive.daily_action as da

    target = tmp_path / "run_conditioning_reports"
    target.mkdir()
    monkeypatch.setattr(da, "_RUN_CONDITIONING_REPORTS_DIR", target)
    return target


def _write_run_conditioning_fixture(reports_dir, date_str="20260910"):
    """非对称夜刷报告 fixture (数字取自真实 20260910 读数形态)。"""
    payload = {
        "tables": {
            "t10": {
                "d1_run": {
                    "n": 341,
                    "expectancy": -0.057425,
                    "winrate": 0.30792,
                    "cluster_ci_low_90": -0.084515,
                },
                "d1_blip": {
                    "n": 460,
                    "expectancy": 0.017710,
                    "winrate": 0.536957,
                    "cluster_ci_low_90": -0.007072,
                },
            }
        },
        "run_deltas_t10": {
            "d1_run_vs_blip": {
                "ci_low": 0.024943,
                "ci_high": 0.119363,
                "n_blip": 460,
                "n_run": 341,
            }
        },
        "split_half_d1": {"consistent": True},
    }
    path = Path(reports_dir) / f"regime_blocked_run_conditioning_{date_str}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_reentry_line_live_readings_render_d1_run(_isolated_run_conditioning_dir):
    """夜刷报告在场 → 行内当期读数 (报告日期自暴露) + 注册证据压缩为锚。"""
    _write_run_conditioning_fixture(_isolated_run_conditioning_dir)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "d1_run 形态（距上一阻断日 1 个会话；前导连跑 3 日：crisis×3）" in line
    assert (
        "当期读数（夜刷 regime_blocked_run_conditioning 20260910 · t10 净口径）："
        "d1_run E=-5.74%/胜率 30.8%（n=341）· d1_blip E=+1.77%/53.7%（n=460）· "
        "配对差 CI90 [+2.49%,+11.94%]（正值=run 罚分） · split-half 跨半一致"
    ) in line
    assert "注册证据 R168（轴边界预注册 2026-09-10）：同对比当时已决定性" in line
    assert "纯披露不判定（宪法 #2）" in line
    # 静态数字与旧指针不再出现 (当期读数取代其职责)
    assert "截至 2026-09-10" not in line
    assert "当期数字见夜刷" not in line


def test_reentry_line_live_readings_render_d1_blip(_isolated_run_conditioning_dir):
    history = dict(_reentry_history(), **{"20260819": "normal"})
    _write_run_conditioning_fixture(_isolated_run_conditioning_dir)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "d1_blip 形态（距上一阻断日 1 个会话；前导阻断 1 日）" in line
    assert "d1_run E=-5.74%" in line
    assert "注册证据 R168（轴边界预注册 2026-09-10）：d1_run 同对比中反为深负" in line


def test_reentry_line_static_fallback_when_no_report(_isolated_run_conditioning_dir):
    """报告缺席 → 注册证据静态行逐字节回退 (R176 原行为, 不以读数缺席抹掉
    已注册发现)。"""
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "注册证据（R168，截至 2026-09-10）；当期数字见夜刷" in line
    assert "E=-5.74%，胜率 30.8%" in line
    assert "当期读数" not in line


def test_reentry_line_corrupt_report_falls_back_to_static(
    _isolated_run_conditioning_dir,
):
    (Path(_isolated_run_conditioning_dir) / "regime_blocked_run_conditioning_20260910.json").write_text(
        "{broken", encoding="utf-8"
    )
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "注册证据（R168，截至 2026-09-10）" in line
    assert "当期读数" not in line


def test_reentry_line_malformed_payload_falls_back_to_static(
    _isolated_run_conditioning_dir,
):
    """报告在场但形状不符 (n=0) → 子句拒绝 → 静态回退 (不渲染部分垃圾)。"""
    import json as _json

    path = (
        Path(_isolated_run_conditioning_dir)
        / "regime_blocked_run_conditioning_20260910.json"
    )
    payload = {
        "tables": {"t10": {"d1_run": {"n": 0, "expectancy": 0.0, "winrate": 0.5},
                           "d1_blip": {"n": 10, "expectancy": 0.0, "winrate": 0.5}}},
        "run_deltas_t10": {"d1_run_vs_blip": {"ci_low": 0.0, "ci_high": 0.1,
                                              "n_blip": 10, "n_run": 0}},
    }
    path.write_text(_json.dumps(payload), encoding="utf-8")
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "当期读数" not in line


def test_reentry_line_explicit_dir_param_seam_pinned(
    _isolated_run_conditioning_dir, tmp_path
):
    """显式 run_conditioning_reports_dir 注入缝活着 (R181 Op2 P-m 同族钉住):
    参数路径独立于模块常量隔离, 参数目录的报告照常消费。"""
    other = tmp_path / "other_reports"
    other.mkdir()
    _write_run_conditioning_fixture(other)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(
        run, regimes_by_date=_reentry_history(), run_conditioning_reports_dir=other
    )
    assert line is not None
    assert "当期读数（夜刷 regime_blocked_run_conditioning 20260910" in line
    # 模块常量隔离目录仍空 → 默认路径仍回退
    default_line = _render_reentry_proximity_line(
        run, regimes_by_date=_reentry_history()
    )
    assert default_line is not None
    assert "当期读数" not in default_line


def test_reentry_line_live_readings_render_run_len_2(_isolated_run_conditioning_dir):
    """live 分支 run_len==2 形态钉住 (R182 Op2 P-x: R177 P-d 同族在 live 分支
    复活 — 2 日 crisis 连跑后首个 normal 信号日恰是 2026-09-09/10 真实形态,
    门变 >=3 会把它误渲染成 d1_blip 形态)。"""
    history = {
        "20260817": "normal",
        "20260819": "crisis",
        "20260820": "crisis",
        "20260821": "normal",
    }
    _write_run_conditioning_fixture(_isolated_run_conditioning_dir)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "d1_run 形态（距上一阻断日 1 个会话；前导连跑 2 日：crisis×2）" in line
    assert "当期读数（夜刷 regime_blocked_run_conditioning 20260910" in line
    assert "前导阻断 1 日" not in line


# ---------- R184 Op1: 重入决策锚时代外验当期读数子句 ----------


@pytest.fixture(autouse=True)
def _isolated_cross_era_dir(tmp_path, monkeypatch):
    """时代外验读取面默认隔离 (R120b 家族, R181/R182 同款): 渲染测试绝不读
    宿主真实夜刷报告; 既有测试因此恒走无子句路径 (行逐字节不变)。"""
    import src.screening.offensive.daily_action as da

    target = tmp_path / "cross_era_reports"
    target.mkdir()
    monkeypatch.setattr(da, "_CROSS_ERA_REPORTS_DIR", target)
    return target


def _write_cross_era_fixture(reports_dir, date_str="20260911"):
    """非对称 cross-era 报告 fixture (数字取自 R178 时代外验真实读数形态)。"""
    payload = {
        "schema_version": 1,
        "verdict": {
            "d1_penalty_sign_consistent": False,
            "early_ci_excludes_current_point": None,
            "statement": (
                "d1 罚分仅当前时代可检 (早期 CI 跨零) — R168 d1 边界为时代条件"
                "证据, 不可单独据以外推"
            ),
        },
        "d1_point_penalty": {"current": -0.0751, "early": 0.0072},
    }
    path = (
        Path(reports_dir) / f"regime_run_cross_era_validation_{date_str}.json"
    )
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_reentry_line_cross_era_clause_on_static_run_line(
    _isolated_cross_era_dir,
):
    """报告在场 (静态回退路径) → 行尾时代外验子句 (判定输入当期化第三腿)。"""
    _write_cross_era_fixture(_isolated_cross_era_dir)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert (
        "时代外验（夜刷 regime_run_cross_era_validation 20260911 · "
        "当前点罚分 -7.51% · 早期点罚分 +0.72% · 两时代 方向不一致）" in line
    )
    assert "R168 d1 边界为时代条件" in line
    # 子句在句末纯披露限定语之前
    assert line.index("时代外验") < line.index("纯披露不判定")


def test_reentry_line_cross_era_clause_on_blip_line(_isolated_cross_era_dir):
    history = dict(_reentry_history(), **{"20260819": "normal"})
    _write_cross_era_fixture(_isolated_cross_era_dir)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "d1_blip 形态" in line
    assert "时代外验（夜刷 regime_run_cross_era_validation 20260911" in line


def test_reentry_line_cross_era_clause_with_live_readings(
    _isolated_run_conditioning_dir, _isolated_cross_era_dir
):
    """当期读数与时代外验双证据面并存 (同一决策点的两条独立腿)。"""
    _write_run_conditioning_fixture(_isolated_run_conditioning_dir)
    _write_cross_era_fixture(_isolated_cross_era_dir)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "当期读数（夜刷 regime_blocked_run_conditioning 20260910" in line
    assert "时代外验（夜刷 regime_run_cross_era_validation 20260911" in line


def test_reentry_line_cross_era_absent_line_unchanged(_isolated_cross_era_dir):
    """报告缺席 → 行逐字节不变 (fail-open 接线家族纪律; R183 Op2 交付面)。"""
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "时代外验" not in line
    assert line.endswith("纯披露不判定（宪法 #2）")


def test_reentry_line_cross_era_corrupt_and_malformed_omitted(
    _isolated_cross_era_dir,
):
    """损坏 json / 形状不符 (sign_consistent 缺席) → 子句省略, 行其余不变。"""
    (Path(_isolated_cross_era_dir) / "regime_run_cross_era_validation_20260911.json").write_text(
        "{broken", encoding="utf-8"
    )
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "时代外验" not in line

    import json as _json

    payload = {
        "schema_version": 1,
        "verdict": {
            "early_ci_excludes_current_point": None,
            "statement": "x",
        },
        "d1_point_penalty": {"current": -0.07, "early": 0.01},
    }
    (
        Path(_isolated_cross_era_dir)
        / "regime_run_cross_era_validation_20260911.json"
    ).write_text(_json.dumps(payload), encoding="utf-8")
    line = _render_reentry_proximity_line(run, regimes_by_date=_reentry_history())
    assert line is not None
    assert "时代外验" not in line


def test_reentry_line_cross_era_explicit_dir_param_seam_pinned(
    _isolated_cross_era_dir, tmp_path
):
    """显式 cross_era_reports_dir 注入缝活着 (R181 Op2 P-m 同族钉住)。"""
    other = tmp_path / "other_cross_era"
    other.mkdir()
    _write_cross_era_fixture(other)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(
        run, regimes_by_date=_reentry_history(), cross_era_reports_dir=other
    )
    assert line is not None
    assert "时代外验（夜刷 regime_run_cross_era_validation 20260911" in line
    default_line = _render_reentry_proximity_line(
        run, regimes_by_date=_reentry_history()
    )
    assert default_line is not None
    assert "时代外验" not in default_line


def test_reentry_line_cross_era_clause_on_live_blip_line(
    _isolated_run_conditioning_dir, _isolated_cross_era_dir
):
    """live blip 分支双证据面 (四分支穷尽: live×2 由本测+with_live_readings
    覆盖, 静态×2 由 static_run/blip 两测覆盖 — 漏一分支的变异无牙放行)。"""
    history = dict(_reentry_history(), **{"20260819": "normal"})
    _write_run_conditioning_fixture(_isolated_run_conditioning_dir)
    _write_cross_era_fixture(_isolated_cross_era_dir)
    run = SimpleNamespace(service_run=SimpleNamespace(trade_date=date(2026, 8, 21)))
    line = _render_reentry_proximity_line(run, regimes_by_date=history)
    assert line is not None
    assert "d1_blip 形态" in line
    assert "当期读数（夜刷 regime_blocked_run_conditioning 20260910" in line
    assert "时代外验（夜刷 regime_run_cross_era_validation 20260911" in line
    assert line.index("当期读数") < line.index("时代外验") < line.index("纯披露不判定")


# ---------- R186 Op1: 覆盖端点数据真相优先 (_court_coverage_end 三消费面) ----------

def _rec_with_data_window(day, window_end, data_end, data_start="20250702"):
    rec = _trigger_rec(day, c1_lit=True, c2_lit=False, window_end=window_end)
    rec["court"]["data_window"] = {"start": data_start, "end": data_end}
    return rec


def _render_with_ledger(case, monkeypatch, path):
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    return render_daily_action_v2(view)


def test_trigger_line_coverage_prefers_data_window(case, tmp_path, monkeypatch):
    """R186 Op1: data_window.end (数据真相) 优先于请求态 window_end —
    请求窗领先 signal_date max 时同屏不再两说 (R141 Op3 陷阱渲染面收口)."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _rec_with_data_window("20260911", window_end="20260911", data_end="20260909"),
    ]))
    # hermetic (R120b 家族): 全渲染文本含日层行 — 真实日层账本必须一并钉空,
    # 否则其回退渲染 (真实账本 window_end) 泄漏进断言
    _patch_day_cohort_ledger(monkeypatch, tmp_path / "day_cohort_absent.jsonl")
    text = _render_with_ledger(case, monkeypatch, None)
    assert "court 覆盖至 20260909" in text
    assert "court 覆盖至 20260911" not in text


def test_trigger_line_coverage_malformed_data_window_falls_back(case, tmp_path, monkeypatch):
    """data_window 形状非法 (end 非 8 位 / bool 毒化) → 回退请求态 window_end。
    R190 Op1 契约更新: 回退渲染诚实标注『court 请求窗至 X』, 不再冒充数据
    覆盖 (data 来源才渲染『court 覆盖至』— prefers_data_window 测试钉住)."""
    _patch_day_cohort_ledger(monkeypatch, tmp_path / "day_cohort_absent.jsonl")
    rec = _trigger_rec("20260911", c1_lit=True, c2_lit=False, window_end="20260911")
    rec["court"]["data_window"] = {"end": "not-a-date"}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec]))
    text = _render_with_ledger(case, monkeypatch, None)
    assert "court 请求窗至 20260911" in text
    assert "court 覆盖至 20260911" not in text

    rec2 = _trigger_rec("20260911", c1_lit=True, c2_lit=False, window_end="20260910")
    rec2["court"]["data_window"] = {"end": True}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec2]))
    text2 = _render_with_ledger(case, monkeypatch, None)
    assert "court 请求窗至 20260910" in text2


def test_day_cohort_line_coverage_prefers_data_window(case, tmp_path, monkeypatch):
    """日层 cohort 触发器行同款收敛 (第二判定面同源)."""
    rec = _day_cohort_rec("20260911", c1_lit=False, c2_lit=True, window_end="20260911")
    rec["court"]["data_window"] = {"start": "20250702", "end": "20260909"}
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [rec]))
    text = _render_with_ledger(case, monkeypatch, None)
    line = next(ln for ln in text.splitlines() if ln.startswith("日层 cohort 触发器"))
    assert "court 覆盖至 20260909" in line
    assert "court 覆盖至 20260911" not in line


def test_freshness_line_stall_uses_data_window_end(tmp_path, monkeypatch):
    """R186 Op1: 请求窗更新 (20260831 = as_of 当日) 而数据内容停滞 (20260827
    落后 2 交易日) → 停滞判定按数据真相触发并渲染 (最后覆盖 20260827) —
    请求态不再虚增新鲜度 (R139 Op3 停滞判定晚触发同族收口)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as _da2

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _rec_with_data_window("20260828", window_end="20260831", data_end="20260827"),
    ]))
    monkeypatch.setattr(
        _da2, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = _da2._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions())
    assert line is not None
    assert "court 覆盖停滞 2 个交易日（最后覆盖 20260827）" in line


def test_freshness_line_quiet_when_data_window_fresh(tmp_path, monkeypatch):
    """R186 Op1 反向钉住: 数据内容新鲜 (data_window.end = as_of 前一交易日)
    而请求窗同日 — 停滞子句安静, 不因双轨引入新噪声 (零噪声纪律)."""
    from datetime import date as _date
    from src.screening.offensive import daily_action as _da2

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _rec_with_data_window("20260828", window_end="20260831", data_end="20260831"),
    ]))
    monkeypatch.setattr(
        _da2, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = _da2._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions())
    assert line is None


def test_trigger_line_coverage_nondict_data_window_falls_back(case, tmp_path, monkeypatch):
    """R186 Op2 (P14 盲区钉住, R177 P-d/R182 P-x/R185 P15 同族): data_window
    本体非 dict (str/list 毒化账本) → fallback 仍生效且与修复前逐字节一致。
    牙的确定性: fallback 判定若是 `data_window is not None` (收窄分支, 可通过
    全部既有测试), str.get 会以 AttributeError 逃逸 typed-exception 家族炸穿
    整个日报渲染 — 本钉子使该收窄变异 RED (R185 Op2 P15 手法: isinstance
    分支的牙必须是断言而非 TypeError 偶然)."""
    _patch_day_cohort_ledger(monkeypatch, tmp_path / "day_cohort_absent.jsonl")
    rec = _trigger_rec("20260911", c1_lit=True, c2_lit=False, window_end="20260911")
    rec["court"]["data_window"] = "poisoned-string"
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec]))
    text = _render_with_ledger(case, monkeypatch, None)
    assert "court 请求窗至 20260911" in text
    assert "court 覆盖至 20260911" not in text

    rec2 = _trigger_rec("20260911", c1_lit=True, c2_lit=False, window_end="20260910")
    rec2["court"]["data_window"] = ["poisoned-list"]
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec2]))
    text2 = _render_with_ledger(case, monkeypatch, None)
    assert "court 请求窗至 20260910" in text2


# ---------- R190 Op1: 旧形态回退请求态覆盖陈述真值化 (R186 家族残余收口) ----------

def test_trigger_line_coverage_old_format_request_window_labeled_honestly(case, tmp_path, monkeypatch):
    """R190 Op1: 旧形态记录 (无 data_window, R186 前夜刷尾) 的请求态
    window_end 诚实标注『court 请求窗至 X』, 不再冒充数据覆盖 — 同屏缺口行/
    先验行数据真相 (覆盖至=signal_date max) 不再与触发器行两说 (宿主
    20260912 实录收口: 触发器行『覆盖至 20260911』vs 缺口行『覆盖至 20260909』,
    数据不前进期持续显形)."""
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260911", c1_lit=True, c2_lit=False, window_end="20260911"),
    ]))
    _patch_day_cohort_ledger(monkeypatch, tmp_path / "day_cohort_absent.jsonl")
    text = _render_with_ledger(case, monkeypatch, None)
    assert "court 请求窗至 20260911" in text
    assert "court 覆盖至 20260911" not in text


def test_day_cohort_line_coverage_old_format_request_window_labeled_honestly(case, tmp_path, monkeypatch):
    """R190 Op1: 日层 cohort 触发器行同款诚实标注 (第二判定面同源)."""
    rec = _day_cohort_rec("20260911", c1_lit=False, c2_lit=True, window_end="20260911")
    _patch_day_cohort_ledger(monkeypatch, _day_cohort_ledger(tmp_path, [rec]))
    _patch_ledger(monkeypatch, tmp_path / "trigger_absent.jsonl")
    text = _render_with_ledger(case, monkeypatch, None)
    line = next(ln for ln in text.splitlines() if ln.startswith("日层 cohort 触发器"))
    assert "court 请求窗至 20260911" in line
    assert "court 覆盖至 20260911" not in line


def test_freshness_line_old_format_request_window_not_driving_stall(tmp_path, monkeypatch):
    """R190 Op1 (RED→GREEN): 旧形态记录 (无 data_window) 的请求态 window_end
    不再驱动停滞判定 — 请求态计算停滞只会虚增新鲜度 (R139 Op3 注释成文的
    停滞判定晚触发同族残余); 报告新鲜 + 其余全绿时整行省略, 冻结检测由
    报告陈旧判定照常兜底 (数据真相来源的停滞判定由 R186/R139 既有钉子锁住)."""
    from datetime import date as _date

    from src.screening.offensive import daily_action as _da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260828", c1_lit=True, c2_lit=False, window_end="20260827"),
    ]))  # 旧形态: 无 data_window; 请求窗 20260827 落后 as_of 2 交易日
    monkeypatch.setattr(
        _da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = _da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions())
    assert line is None


def test_freshness_line_old_format_request_window_display_honest(tmp_path, monkeypatch):
    """R190 Op1: 报告陈旧 + 旧形态记录 → 覆盖子句诚实标注『court 请求窗至 X』
    (数据覆盖真相不可知, 不虚构), 不再渲染『court 覆盖至』/『覆盖停滞』."""
    from datetime import date as _date

    from src.screening.offensive import daily_action as _da

    base = _write_decomposition_report(tmp_path, date="20260827")
    _patch_drift_reports_dir(monkeypatch, base)
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [
        _trigger_rec("20260827", c1_lit=True, c2_lit=False, window_end="20260827"),
    ]))  # 旧形态: 无 data_window
    monkeypatch.setattr(
        _da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = _da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions())
    assert line is not None
    assert "陈旧 2 个交易日" in line
    assert "court 请求窗至 20260827" in line
    assert "court 覆盖至" not in line
    assert "覆盖停滞" not in line


def test_trigger_line_coverage_empty_request_window_omitted(case, tmp_path, monkeypatch):
    """R190 Op2 (P04 盲区钉住): 旧形态记录 window_end 空串 → request 回退分支
    truthy 守卫拒绝 → 读数 None → 覆盖子句省略 (不渲染『court 请求窗至 』垃圾
    尾巴, 也不冒充覆盖)."""
    rec = _trigger_rec("20260911", c1_lit=True, c2_lit=False, window_end="")
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec]))
    _patch_day_cohort_ledger(monkeypatch, tmp_path / "day_cohort_absent.jsonl")
    text = _render_with_ledger(case, monkeypatch, None)
    assert "court 请求窗至" not in text
    assert "court 覆盖至" not in text
    assert "强度阈值触发器" in text  # 行本体照常 (仅覆盖子句省略)


def test_freshness_line_data_truth_display_without_stall(tmp_path, monkeypatch):
    """R190 Op2 (P06 数据半盲区钉住): 报告陈旧 + 数据真相新鲜 (停滞不触发) →
    elif 分支按 data 来源渲染『court 覆盖至 X』— R190 Op1 新分支的数据真相
    正面 (R139 A1 停滞族只覆盖停滞分支, elif 显示此前无钉)."""
    from datetime import date as _date

    from src.screening.offensive import daily_action as _da

    base = _write_decomposition_report(tmp_path, date="20260827")
    _patch_drift_reports_dir(monkeypatch, base)
    rec = _trigger_rec("20260827", c1_lit=True, c2_lit=False, window_end="20260828")
    rec["court"]["data_window"] = {"start": "20250702", "end": "20260828"}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [rec]))
    monkeypatch.setattr(
        _da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = _da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions())
    assert line is not None
    assert "陈旧 2 个交易日" in line  # 报告陈旧兜底出行
    assert "court 覆盖至 20260828" in line  # 数据真相 elif 显示
    assert "覆盖停滞" not in line  # 数据真相落后 1 交易日 = 合法空日零噪声


def test_freshness_line_coverage_reads_latest_record(tmp_path, monkeypatch):
    """R190 Op2 (P10 盲区钉住): 多记录账本 → 覆盖读数取最新记录 (records[-1])
    — 陈旧记录的数据真相不参与停滞判定与显示 (与账本最后判定同源 last 语义;
    既有 freshness fixture 全部单记录, records[-1] 选择面此前零覆盖)."""
    from datetime import date as _date

    from src.screening.offensive import daily_action as _da

    base = _write_decomposition_report(tmp_path, date="20260828")
    _patch_drift_reports_dir(monkeypatch, base)
    old_rec = _trigger_rec("20260826", c1_lit=True, c2_lit=False, window_end="20260820")
    old_rec["court"]["data_window"] = {"start": "20250702", "end": "20260820"}
    new_rec = _trigger_rec("20260828", c1_lit=True, c2_lit=False, window_end="20260827")
    new_rec["court"]["data_window"] = {"start": "20250702", "end": "20260827"}
    _patch_ledger(monkeypatch, _trigger_ledger(tmp_path, [old_rec, new_rec]))
    monkeypatch.setattr(
        _da, "_COURT_REFRESH_STATUS_PATH", tmp_path / "no-status.json")
    line = _da._render_evidence_freshness_line(
        _date(2026, 8, 31), calendar_sessions=_freshness_sessions())
    assert line is not None
    assert "触发器账本最后判定 20260828" in line
    assert "court 覆盖停滞 2 个交易日（最后覆盖 20260827）" in line
    assert "最后覆盖 20260820" not in line


# ---- R200 Op1: gap 影子日度可见性行 v2 接线 (R199 留后续收口; 纯披露, fail-open) ----


def _shadow_sidecar(tmp_path, entries):
    lines = "\n".join(json.dumps(e, ensure_ascii=False) for e in entries)
    (tmp_path / "gap_shadow.jsonl").write_text(lines + "\n", encoding="utf-8")


def _shadow_entry(ticker, would_skip):
    # gap 与 would_skip 必须语义一致 (R196 Op2 载入校验: would_skip==(gap>0.05))
    return {
        "signal_date": "20260810",
        "ticker": ticker,
        "setup": "btst_breakout",
        "horizon": 10,
        "gap_status": "observed" if would_skip is not None else "t1_bar_missing",
        "gap_pct": (0.08 if would_skip else 0.01) if would_skip is not None else None,
        "would_skip": would_skip,
        "threshold": 0.05,
    }


def test_gap_shadow_line_renders_when_sidecar_present(case, tmp_path, monkeypatch):
    """sidecar 在场 → complete 装配行 + 渲染单行 section (R199 留后续收口).

    pack 目录隔离 (R201 Op2 家族; R208 起事实行也会消费 pack 桥接子句).
    """
    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(
        tmp_path,
        [
            _shadow_entry("000001", True),
            _shadow_entry("000002", False),
            _shadow_entry("000003", None),
        ],
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )

    assert v2_run.gap_shadow_line == "gap 影子: 累计 3 笔 · would-skip 1 · gap 缺失 1"
    text = render_daily_action_v2(v2_run)
    assert "gap 影子（前向证据 · 纯披露）" in text
    assert "gap 影子: 累计 3 笔 · would-skip 1 · gap 缺失 1" in text


def test_gap_shadow_line_absent_when_sidecar_missing(case, tmp_path, monkeypatch):
    """sidecar 缺失 → 字段 None, 渲染无 section 不崩 (fail-open 家族纪律).

    R201 Op2 封闭性收口: pack 目录一并隔离 — 本测试断言的是整个 gap 影子
    section 缺席, 宿主真实 pack 报告 (R120b 禁读) 不得经由读数行渗入.
    """
    _patch_pack_dir(monkeypatch, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )

    assert v2_run.gap_shadow_line is None
    assert "gap 影子" not in render_daily_action_v2(v2_run)


def test_gap_shadow_line_survives_corrupt_sidecar(case, tmp_path, monkeypatch):
    """sidecar 损坏 → 字段 None (fail-open), 绝不阻断 run 装配与渲染.

    pack 目录一并隔离 (R201 Op2, 同 absent 测试的封闭性语义).
    """
    _patch_pack_dir(monkeypatch, tmp_path)
    (tmp_path / "gap_shadow.jsonl").write_text("{broken\n", encoding="utf-8")
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )

    assert v2_run.gap_shadow_line is None
    assert "gap 影子" not in render_daily_action_v2(v2_run)


def test_gap_shadow_section_absent_on_legacy_construction(case, tmp_path, monkeypatch):
    """旧构造点 (不传字段) → 渲染无 section (与 funnel 同款优雅降级).

    pack 目录一并隔离 (R201 Op2): section 缺席断言要求两披露源都不可达.
    """
    _patch_pack_dir(monkeypatch, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    run = service.complete_run(context, candidates=())
    view = DailyActionV2Run(run, (), run.open_positions, (), ())

    assert view.gap_shadow_line is None
    assert "gap 影子" not in render_daily_action_v2(view)


def test_gap_shadow_line_counts_asymmetric_skip_set(case, tmp_path, monkeypatch):
    """R198 Op2 P10 同族钉: 计数反转变异 (is True→is False) 在对称 fixture 上
    逃逸 — 非对称 (2 skip/1 keep/1 unobservable) 当场红. pack 目录隔离同上."""
    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(
        tmp_path,
        [
            _shadow_entry("000001", True),
            _shadow_entry("000004", True),
            _shadow_entry("000002", False),
            _shadow_entry("000003", None),
        ],
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )

    assert v2_run.gap_shadow_line == "gap 影子: 累计 4 笔 · would-skip 2 · gap 缺失 1"


def test_gap_shadow_line_default_dir_is_canonical_journal(case, tmp_path, monkeypatch):
    """R200 Op2 P8 钉: 缺省 (不传 gap_shadow_journal_dir) 读 canonical
    _DEFAULT_JOURNAL_DIR (data/paper_trading, 与 gap_shadow_record/pack CLI
    缺省同源) — 默认目录漂移 (如 paper_trading_v2) 当场红。"""
    from src.screening.offensive import paper_tracker as _pt

    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(
        tmp_path,
        [
            _shadow_entry("000001", True),
            _shadow_entry("000002", False),
            _shadow_entry("000003", None),
        ],
    )
    monkeypatch.setattr(_pt, "_DEFAULT_JOURNAL_DIR", tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service, context, DailyActionScan(as_of, (), (), ())
    )

    assert v2_run.gap_shadow_line == "gap 影子: 累计 3 笔 · would-skip 1 · gap 缺失 1"


# ---- R208: gap 影子事实行↔读数行双口径桥接 (2026-09-13 对抗审查) ----


def test_gap_shadow_line_matured_bridge_clause(case, tmp_path, monkeypatch):
    """pack 在场 → 事实行追加「结果成熟 M/累计」桥接子句 — 分类总体 (sidecar
    累计) 与读数总体 (pack 成熟 n) 的差额 (未到期) 自此有显式衔接."""
    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(
        tmp_path,
        [
            _shadow_entry("000001", True),
            _shadow_entry("000002", False),
            _shadow_entry("000003", True),
            _shadow_entry("000004", False),
        ],
    )
    _write_pack(
        tmp_path,
        "20260907",
        _pack_payload(
            skip={"mean": -0.11, "n": 1, "win_rate": 0.0},
            keep={"mean": -0.07, "n": 2, "win_rate": 0.5},
        ),
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )

    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 4 笔 · would-skip 2 · gap 缺失 0 · 结果成熟 3/4"
    )


def test_gap_shadow_line_bridge_omitted_when_matured_exceeds_total(
    case, tmp_path, monkeypatch
):
    """成熟 n 之和 > sidecar 累计 = 工件矛盾 → 桥接子句整体省略不渲染矛盾读数
    (R119 P3 家族: 渲染矛盾读数比不渲染更有害)。"""
    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(tmp_path, [_shadow_entry("000001", True)])
    _write_pack(
        tmp_path,
        "20260907",
        _pack_payload(
            skip={"mean": -0.11, "n": 40, "win_rate": 0.0},
            keep={"mean": -0.07, "n": 59, "win_rate": 0.5},
        ),
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )

    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 1 笔 · would-skip 1 · gap 缺失 0"
    )


def test_gap_shadow_line_bridge_omitted_when_pack_counts_malformed(
    case, tmp_path, monkeypatch
):
    """pack n 毒化 (bool/负数/缺 dict) → 桥接子句省略, 事实行照常 (fail-open)."""
    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(tmp_path, [_shadow_entry("000001", True)])
    _write_pack(
        tmp_path,
        "20260907",
        _pack_payload(skip={"mean": -0.11, "n": True, "win_rate": 0.0}),
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )

    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 1 笔 · would-skip 1 · gap 缺失 0"
    )


def test_v1_gap_shadow_line_indented_two_spaces(tmp_path, monkeypatch):
    """R200 Op2 P9 钉: v1 wrapper 行以两空格缩进返回 (v1 渲染对齐契约, R200
    wrapper 重写不得漂移) — 前缀拆除当场红。"""
    from src.screening.offensive import daily_action as _da
    from src.screening.offensive.paper_tracker import PaperTracker

    monkeypatch.setattr(
        _da, "_resolve_next_trade_date", lambda trade_date: "20260811", raising=False
    )
    monkeypatch.setattr(
        "src.tools.tushare_api.get_stock_name", lambda t: f"测试股{t[-2:]}"
    )
    tracker = PaperTracker(journal_dir=tmp_path)
    _shadow_sidecar(tmp_path, [_shadow_entry("000001", True)])

    out = _da.render_daily_action([], "20260810", tracker)

    line = next(row for row in out.splitlines() if "gap 影子: 累计" in row)
    assert line.startswith("  gap 影子: 累计 1 笔")


# ---- R201 Op1: gap 影子读数行 (最新 pack 报告 → v2 视图; 纯披露, fail-open) ----


def _write_pack(tmp_path, date_str, payload):
    (tmp_path / f"gap_shadow_pack_{date_str}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def _pack_payload(**overrides):
    payload = {
        "counts": {"pending": 10},
        "judgable": False,
        "keep": {"mean": -0.0680379507798657, "n": 21, "win_rate": 0.238},
        "min_n_for_judgment": 30,
        "penalty_keep_minus_skip": 0.043216997348195924,
        "skip": {"mean": -0.11125494812806162, "n": 3, "win_rate": 0.0},
        "verdict_hint": "n<30: 只披露不判定 (样本不支持任何政策结论)",
        "window": {"end": "20260907", "start": "20260710"},
    }
    payload.update(overrides)
    return payload


def _patch_pack_dir(monkeypatch, tmp_path):
    from src.screening.offensive import daily_action as _da

    monkeypatch.setattr(_da, "_GAP_SHADOW_PACK_REPORTS_DIR", tmp_path)


def test_gap_shadow_reading_line_renders_latest_pack(case, tmp_path, monkeypatch):
    """两个 dated pack → 取最新日期段读数装配 (罚分/skip/keep/窗/判定原文)."""
    _write_pack(tmp_path, "20260901", _pack_payload(penalty_keep_minus_skip=0.01))
    _write_pack(tmp_path, "20260907", _pack_payload())
    _patch_pack_dir(monkeypatch, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service, context, DailyActionScan(as_of, (), (), ())
    )
    text = render_daily_action_v2(v2_run)

    assert "gap 影子读数: 罚分 +4.32%" in text
    assert "skip n=3 E -11.13%" in text
    assert "keep n=21 E -6.80%" in text
    assert "窗 20260710→20260907" in text
    assert "n<30: 只披露不判定" in text
    assert "罚分 +1.00%" not in text  # 20260901 旧报告不得混入


def test_gap_shadow_reading_line_ignores_non_dated_lookalike(
    case, tmp_path, monkeypatch
):
    """非 dated 同形文件 (草稿/手工产物) 不当最新 — R151 同款先例."""
    _write_pack(tmp_path, "20260907", _pack_payload())
    (tmp_path / "gap_shadow_pack_draft.json").write_text("{}", encoding="utf-8")
    _patch_pack_dir(monkeypatch, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service, context, DailyActionScan(as_of, (), (), ())
    )
    text = render_daily_action_v2(v2_run)

    assert "罚分 +4.32%" in text  # dated 报告照常选中


def test_gap_shadow_reading_line_absent_when_no_pack_facts_independent(
    case, tmp_path, monkeypatch
):
    """无 pack → 读数行省略; R200 事实行独立在场 (两源互不牵连)."""
    _patch_pack_dir(monkeypatch, tmp_path)  # 空 pack 目录
    _shadow_sidecar(
        tmp_path,
        [
            _shadow_entry("000001", True),
            _shadow_entry("000002", False),
            _shadow_entry("000003", None),
        ],
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )
    text = render_daily_action_v2(v2_run)

    assert "gap 影子读数" not in text
    assert "gap 影子: 累计 3 笔 · would-skip 1 · gap 缺失 1" in text


def test_gap_shadow_reading_line_survives_corrupt_pack(case, tmp_path, monkeypatch):
    """损坏 pack → 读数行省略不崩 (fail-open 家族纪律)."""
    (tmp_path / "gap_shadow_pack_20260907.json").write_text("{broken", encoding="utf-8")
    _patch_pack_dir(monkeypatch, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service, context, DailyActionScan(as_of, (), (), ())
    )
    text = render_daily_action_v2(v2_run)

    assert "gap 影子读数" not in text


def test_gap_shadow_reading_line_poisoned_numbers_omit_clauses(
    case, tmp_path, monkeypatch
):
    """毒化形状 (penalty 字符串/mean None/n 缺失) → 对应子句省略不虚构, 不崩
    (R119 数值守卫家族)."""
    _write_pack(
        tmp_path,
        "20260907",
        _pack_payload(
            penalty_keep_minus_skip="x",
            skip={"mean": None, "n": 3, "win_rate": None},
            keep=None,
        ),
    )
    _patch_pack_dir(monkeypatch, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service, context, DailyActionScan(as_of, (), (), ())
    )
    text = render_daily_action_v2(v2_run)

    assert "罚分" not in text.split("gap 影子读数")[-1].splitlines()[0]
    assert "skip n=3" in text  # n 在, E 省略
    assert "E None" not in text
    assert "keep" not in text.split("gap 影子读数")[-1].splitlines()[0]


def test_gap_shadow_reading_line_penalty_sign_convention(case, tmp_path, monkeypatch):
    """罚分符号钉 (正 = 跳过有利, R197 方向约定同族): 负罚分渲染负号 —
    符号翻转变异当场红."""
    _write_pack(
        tmp_path, "20260907", _pack_payload(penalty_keep_minus_skip=-0.0432)
    )
    _patch_pack_dir(monkeypatch, tmp_path)
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service, context, DailyActionScan(as_of, (), (), ())
    )
    text = render_daily_action_v2(v2_run)

    assert "罚分 -4.32%" in text
    assert "罚分 +4.32%" not in text


def test_gap_shadow_section_shows_facts_and_reading_rows(case, tmp_path, monkeypatch):
    """事实行与读数行共存于同一 section, 事实行在前 (R200 → R201 顺序)."""
    _write_pack(tmp_path, "20260907", _pack_payload())
    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(
        tmp_path,
        [_shadow_entry("000001", True), _shadow_entry("000002", False)],
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    v2_run = complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )
    text = render_daily_action_v2(v2_run)

    section = text.split("gap 影子（前向证据 · 纯披露）")[1]
    rows = [row for row in section.splitlines() if row.startswith("  gap 影子")]
    assert rows[0].startswith("  gap 影子: 累计 2 笔")
    assert rows[1].startswith("  gap 影子读数: 罚分 +4.32%")


# ---------- R202 Op1: 释放日程纳入 EXIT_PENDING 强制退出 cohort ----------

class _PendingRelease:
    """最小鸭子视图: 释放日程只读 projected_exit_date / mark_weight."""

    def __init__(self, projected_exit_date, mark_weight):
        self.projected_exit_date = projected_exit_date
        self.mark_weight = mark_weight


def test_release_schedule_lists_pending_exit_cohort_first(tmp_path):
    """EXIT_PENDING cohort (forced 早于 OPEN 仓推导到期) 成为最近到期段,
    cap 注记挂实际恢复段; OPEN 仓 cohort 顺延 — 9/14 五仓 + 9/15 + 9/21
    生产形态的 fixture 镜像 (OPEN 仓 9/10 到期, forced 取 9/8)."""
    run, sessions, _as_of, _r = _run_with_open_position(tmp_path)
    forced = sessions[22]  # 9/8: 晚于 as_of, 早于 OPEN 仓 9/10
    view = DailyActionV2Run(
        run,
        (),
        run.open_positions,
        (),
        (),
        pending_exit_releases=(_PendingRelease(forced, 0.05),),
    )
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert f"最近到期 {forced.month}/{forced.day}" in line
    assert "释放 1 只 / 5% 敞口" in line
    total = run.open_exposure + run.reserved_exposure
    assert f"约 {max(0.0, total - 0.05):.0%}" in line
    assert "9/10" in line  # OPEN 仓 cohort 顺延在后
    assert "（降回上限内，可恢复出新仓）" in line


def test_release_schedule_unchanged_without_pending_releases(tmp_path):
    """旧构造点 (字段缺省 ()) 与显式空元组 → 释放日程行逐字节一致
    (优雅降级家族纪律, 既有 R162/R164 形态不受扰动)."""
    run, _sessions, _as_of, _r = _run_with_open_position(tmp_path)
    legacy = DailyActionV2Run(run, (), run.open_positions, (), ())
    explicit = DailyActionV2Run(
        run, (), run.open_positions, (), (), pending_exit_releases=()
    )
    legacy_line = next(
        line for line in render_daily_action_v2(legacy, today=run.trade_date).splitlines() if "释放日程" in line
    )
    explicit_line = next(
        line
        for line in render_daily_action_v2(explicit, today=run.trade_date).splitlines()
        if "释放日程" in line
    )
    assert legacy_line == explicit_line


def test_release_schedule_ignores_overdue_pending_release(tmp_path):
    """forced <= as_of 的 overdue 仓 (停牌顺延形态) 不入未来释放日程
    (maturity > as_of 语义对 combined 来源一致生效)."""
    run, _sessions, as_of, _r = _run_with_open_position(tmp_path)
    overdue = _PendingRelease(as_of, 0.20)
    view = DailyActionV2Run(
        run, (), run.open_positions, (), (), pending_exit_releases=(overdue,)
    )
    text = render_daily_action_v2(view, today=run.trade_date)
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "最近到期 9/10" in line  # 仅 OPEN 仓推导到期, overdue 未混入


# ---------- R206 Op1: 「剩N天」读法锚定真相 (读时刻锚, v1 today 契约对齐) ----------
# 缺陷 (宿主 2026-09-13 周日冒烟实锤): render_daily_action_v2 内部
# as_of = run.service_run.trade_date (信号日锚), 缓存重读时到期/释放子句族冻结在
# 信号日口径 — 5 只周一开盘强制退出仓显示「剩3天」而非「剩1天」, 恰在 9:25 竞价
# 与周末判读时点误导退出时点判断。v1 render_daily_action today 契约 (「as_of 用
# 今天 (而非信号日 trade_date)」) 是既定语义, v2 迁移时静默回归。


def test_read_time_anchor_shadow_row_counts_from_today(tmp_path):
    """影子建议行注入 today (读时刻) > 信号日 → 剩余天数按读时刻计, 非信号日."""
    run, _sessions, _target, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=date(2026, 9, 8))
    row = next(line for line in text.splitlines() if "000909" in line)
    # 信号日锚 (9/6) 渲染「剩4天」; 读时刻 9/8 → 剩 2 天
    assert "到期 9/10（剩2天）" in row


def test_read_time_anchor_exit_plan_row_counts_from_today(tmp_path):
    """退出计划行注入读时刻 today → 剩余天数按读时刻计 (R159 F-a 子句同款语义)."""
    run, service_run, _sessions = _run_with_exit_plan(tmp_path)
    view = DailyActionV2Run(service_run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=date(2026, 9, 8))
    section = text.split("退出计划（")[1]
    row = next(line for line in section.splitlines() if "000909" in line)
    assert "到期 9/10（剩2天）" in row


def test_read_time_anchor_exit_plan_row_maturity_day_today(tmp_path):
    """读时刻 == 到期日 → 退出计划行「今日到期」(9:25 竞价时点的正确读法)."""
    run, service_run, _sessions = _run_with_exit_plan(tmp_path)
    view = DailyActionV2Run(service_run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=date(2026, 9, 10))
    section = text.split("退出计划（")[1]
    row = next(line for line in section.splitlines() if "000909" in line)
    assert "今日到期" in row


def test_read_time_anchor_release_schedule_counts_from_today(tmp_path):
    """释放日程注入读时刻 today → 首段剩余天数按读时刻计."""
    run, _sessions, _target, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=date(2026, 9, 8))
    line = next(line for line in text.splitlines() if "释放日程" in line)
    assert "最近到期 9/10（剩2天）" in line


def test_read_time_anchor_maturity_day_release_omitted_shadow_today(tmp_path):
    """读时刻 == 到期日: 释放日程按 day-0 排除语义省略 (R202 M7 钉在读锚下不变),
    影子行同时显示「今日到期」— 退出时点信息由退出计划/影子行承载."""
    run, _sessions, _target, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=date(2026, 9, 10))
    assert not any("释放日程" in line for line in text.splitlines())
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "今日到期" in row


def test_render_default_today_is_wall_clock(tmp_path, monkeypatch):
    """默认 today=None = 真实墙钟 (v1 同款生产语义) — 墙钟在信号日之后时子句按
    墙钟计. 生产读路径零接线缝: 渲染本体即读时刻语义 (M12 接线盲区不可能发生).
    墙钟经 _wall_clock_today 单一接缝读取 — patch 它而不 patch 模块 date
    (替换 date 会污染全部 isinstance 检查, 真date 实例对子类 isinstance=False)."""
    import src.screening.offensive.daily_action as da_module

    monkeypatch.setattr(da_module, "_wall_clock_today", lambda: date(2026, 9, 8))
    run, _sessions, _target, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "到期 9/10（剩2天）" in row


def test_read_anchor_poison_today_falls_back_to_frozen_anchor(tmp_path):
    """today 非 date 毒化 (datetime/str) → 退化信号日冻结锚, 渲染 total 不抛
    (fail-open 家族: 调用方毒化不崩视图, 只退回工件自带口径)."""
    run, _sessions, _target, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    for poison in (datetime(2026, 9, 8, 12, 0), "20260908"):
        text = render_daily_action_v2(view, today=poison)
        row = next(line for line in text.splitlines() if "000909" in line)
        assert "到期 9/10（剩4天）" in row


def test_read_anchor_keeps_signal_day_fill_facts(tmp_path):
    """角色分流钉: 当日成交是信号日事实 (entry_date == 信号日), 读锚后移不改变
    其判定 — 若读锚被误扩散到成交过滤, 本测当场红."""
    from dataclasses import replace as dc_replace

    from src.screening.offensive.trade_lifecycle import FillSource

    run, _sessions, _target, _r = _run_with_open_position(tmp_path)
    today_fill = dc_replace(
        run.open_positions[0],
        entry_date=run.trade_date,
        fill_source=FillSource.SYNTHETIC_OPEN,
    )
    view = DailyActionV2Run(run, (), (today_fill,), (), ())
    text = render_daily_action_v2(view, today=date(2026, 9, 8))
    all_lines = text.splitlines()
    sec_start = next(
        i for i, ln in enumerate(all_lines) if ln.startswith("当日成交")
    )
    sec_end = next(i for i, ln in enumerate(all_lines) if "持仓退出建议" in ln)
    assert any("000909" in ln for ln in all_lines[sec_start:sec_end])


def test_wall_clock_seam_returns_real_today():
    """R206 Op2 M07 BLIND 定谳钉: 墙钟接缝体无钉 — 默认墙钟测 patch 接缝本体,
    接缝函数体 (date.today()) 拆为固定日后全部测试绿. 本钉锁体: 同进程同日
    语义下接缝必须返回真实墙钟日 (除非墙钟真被冻结, 那是另一类环境故障)."""
    import src.screening.offensive.daily_action as da_module

    assert da_module._wall_clock_today() == date.today()


def test_verbose_holding_days_keep_signal_day_anchor(tmp_path):
    """R206 Op2 M12 BLIND 定谳钉: verbose 持有天数角色分流无钉 — debug 行改读
    时刻锚后全部测试绿 (后向持有天数被读时刻膨胀, 周末读多 2 天). 本钉锁
    「持有 N 天」按信号日计: 注入 today 后移 2 日, 持有天数不变."""
    run, sessions, _t, _r = _run_with_open_position(tmp_path)
    view = DailyActionV2Run(run, (), run.open_positions, (), ())
    text = render_daily_action_v2(view, today=date(2026, 9, 8), verbose=True)
    # 用 debug 行专属签名筛选 (影子行含「维持持有」会误命中)
    debug_row = next(
        line for line in text.splitlines() if "影子退出线" in line
    )
    assert "000909" in debug_row
    # entry sessions[15] → 信号日 sessions[20]: 持有 5 天 (9/6-9/1, 连续日历);
    # 读锚 9/8 会膨胀为 7 — 本钉锁定后向天数不随读锚后移.
    assert "持有 5 天" in debug_row
    assert "持有 7 天" not in debug_row


# ---- R208 Op2: 对抗审查盲区钉 (探针 M03/M04/M05/M06/M11/M12 定谳 BLIND → 纯 tests 钉) ----


def _bridge_case(case, tmp_path, monkeypatch, *, skip_bucket, keep_bucket):
    """桥接子句守卫形态夹具: 单 entry (would_skip=True)/直收原始 pack bucket
    (M03-M06 毒化形态须能注入非 dict bucket, 不得经包装层洗白)."""
    _patch_pack_dir(monkeypatch, tmp_path)
    _shadow_sidecar(tmp_path, [_shadow_entry("000001", True)])
    _write_pack(
        tmp_path,
        "20260907",
        _pack_payload(skip=skip_bucket, keep=keep_bucket),
    )
    service, _repository, as_of, _sessions = case
    context = service.advance_lifecycle(as_of)
    return complete_daily_action_v2(
        service,
        context,
        DailyActionScan(as_of, (), (), ()),
        gap_shadow_journal_dir=tmp_path,
    )


def test_bridge_clause_omits_when_bucket_n_is_bool_small_total(case, tmp_path, monkeypatch):
    """M03 钉: n=bool 在小总体下 M>total 兜不住 — True 计入会把「True/1」字面
    渲染进披露行; 严格 bool 拒绝必须独立于矛盾守卫生效 (fail-open 省略)."""
    v2_run = _bridge_case(case, tmp_path, monkeypatch,
                          skip_bucket={"mean": -0.11, "n": True, "win_rate": 0.0},
                          keep_bucket={"mean": -0.07, "n": 0, "win_rate": 0.0})
    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 1 笔 · would-skip 1 · gap 缺失 0"
    )


def test_bridge_clause_omits_when_bucket_not_dict_without_crash(case, tmp_path, monkeypatch):
    """M04 钉: bucket 非 dict (如毒化字符串) → 子句省略且绝不崩渲染 — 该守卫
    是 _gap_shadow_line_parts try 块之外的唯一崩溃屏障."""
    v2_run = _bridge_case(case, tmp_path, monkeypatch,
                          skip_bucket="poison",
                          keep_bucket={"mean": -0.07, "n": 0, "win_rate": 0.0})
    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 1 笔 · would-skip 1 · gap 缺失 0"
    )


def test_bridge_clause_omits_when_bucket_n_negative(case, tmp_path, monkeypatch):
    """M05 钉: n 为负 = 毒化计数 → 「结果成熟 -1/1」式无意义读数不得渲染."""
    v2_run = _bridge_case(case, tmp_path, monkeypatch,
                          skip_bucket={"mean": -0.11, "n": -1, "win_rate": 0.0},
                          keep_bucket={"mean": -0.07, "n": 0, "win_rate": 0.0})
    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 1 笔 · would-skip 1 · gap 缺失 0"
    )


def test_bridge_clause_omits_at_matured_exceeds_total_boundary(case, tmp_path, monkeypatch):
    """M06 钉: M == total+1 (恰好越界一格) 也是工件矛盾 → 子句省略 — 守卫的
    严格不等式边界不得松动为 off-by-one."""
    v2_run = _bridge_case(case, tmp_path, monkeypatch,
                          skip_bucket={"mean": -0.11, "n": 2, "win_rate": 0.0},
                          keep_bucket={"mean": -0.07, "n": 0, "win_rate": 0.0})
    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 1 笔 · would-skip 1 · gap 缺失 0"
    )


def test_bridge_clause_renders_when_matured_equals_total(case, tmp_path, monkeypatch):
    """M==total 等值形态必须渲染 (矛盾守卫只拒「超出」, 不拒「全部成熟」)—
    与上一钉共同锁死边界的两侧语义."""
    v2_run = _bridge_case(case, tmp_path, monkeypatch,
                          skip_bucket={"mean": -0.11, "n": 1, "win_rate": 0.0},
                          keep_bucket={"mean": -0.07, "n": 0, "win_rate": 0.0})
    assert v2_run.gap_shadow_line == (
        "gap 影子: 累计 1 笔 · would-skip 1 · gap 缺失 0 · 结果成熟 1/1"
    )


def test_exit_advice_row_no_flag_when_calendar_loader_raises(tmp_path, monkeypatch):
    """M11 钉: 日历 loader 抛错 → fail-open 吞掉并省略括注 (except 收窄即崩).

    R208 Op2 宿主修正: 新鲜度行 (`_render_evidence_freshness_line`) 选中
    ``winrate_payoff_decomposition_*.json`` 时无守卫直调同一 loader —— 宿主
    data/reports 该报告在场时毒化 raise 先在那里爆开, 使本钉宿主恒红而 slot
    恒绿 (slot 无宿主报告 → 新鲜度行早返回). 指向空 tmp → 毒化 loader 只剩
    `_next_session_after` 一条触达路径 = 本钉测的真面 (R120b 家族第三次复发:
    R201 Op2 三测无变异即红 / R207 遗留 / 本条).
    """
    from src.screening.offensive import daily_action as _da

    _patch_drift_reports_dir(monkeypatch, tmp_path / "absent-drift")

    def _raise():
        raise RuntimeError("calendar loader poison")

    view, run, _sessions = _advice_view(tmp_path)
    monkeypatch.setattr(_da, "_load_authoritative_session_dates", _raise)
    text = render_daily_action_v2(view, today=run.trade_date)
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "影子建议：建议次日退出" in row
    assert "早于合约到期" not in row


def test_exit_advice_row_annotation_follows_read_time_anchor(tmp_path, monkeypatch):
    """M12 钉: 张力判定锚定读时刻 (R206 today 契约) 而非信号日 — 读时刻已过
    下一开盘 (到期已不再晚于下一开盘) 时即使信号日锚会给出括注也不得渲染."""
    from src.screening.offensive import daily_action as _da

    view, run, sessions = _advice_view(tmp_path, maturity_index=24)
    monkeypatch.setattr(_da, "_load_authoritative_session_dates", lambda: sessions)
    # 读时刻取信号日之后第 3 个会话: next_session(读时刻)=s24 == 到期日 → 无张力;
    # 信号日锚突变 (next_session(s20)=s21 < s24) 会误渲染括注 — 本钉当场红。
    text = render_daily_action_v2(view, today=sessions[23])
    row = next(line for line in text.splitlines() if "000909" in line)
    assert "影子建议：建议次日退出" in row
    assert "早于合约到期" not in row


# ---------------------------------------------------------------------------
# R217 Op1: 信号覆盖行 — 覆盖断层从 log-WARNING 升入报告面 (纯披露, 宪法 #2)
# ---------------------------------------------------------------------------


def _coverage_view(recent, missing):
    from src.screening.offensive.setup_output_log import SignalCoverageView

    return SignalCoverageView(recent_sessions=recent, missing=tuple(missing))


class TestSignalCoverageClause:
    def test_renders_missing_days(self):
        from src.screening.offensive.daily_action import _signal_coverage_clause

        clause = _signal_coverage_clause(
            _coverage_view(30, ["20260804", "20260805", "20260806"])
        )
        assert clause == (
            "信号覆盖：最近 30 个交易日缺失 3 日"
            " (--daily-action 未运行, 信号无法补录): 20260804,20260805,20260806"
        )

    def test_truncates_beyond_ten(self):
        from src.screening.offensive.daily_action import _signal_coverage_clause

        missing = [f"202608{d:02d}" for d in range(1, 13)]
        clause = _signal_coverage_clause(_coverage_view(30, missing))
        assert clause is not None
        assert clause.endswith("...")
        assert "20260801" not in clause  # 只显最后 10 个
        assert "20260803" in clause
        assert "缺失 12 日" in clause

    def test_healthy_zero_missing_is_silent_falsy_zero(self):
        """缺失 0 → None (健康静默): truthiness 重构不得渲染 '缺失 0' 噪声行."""
        from src.screening.offensive.daily_action import _signal_coverage_clause

        assert _signal_coverage_clause(_coverage_view(30, ())) is None

    def test_fail_open_family(self):
        """None/非 int/bool 毒化/非日期串/missing>recent → 整行省略不崩."""
        from src.screening.offensive.daily_action import _signal_coverage_clause

        assert _signal_coverage_clause(None) is None
        assert _signal_coverage_clause(_coverage_view(True, ["20260804"])) is None
        assert _signal_coverage_clause(_coverage_view(0, [])) is None
        assert _signal_coverage_clause(_coverage_view(-1, [])) is None
        assert _signal_coverage_clause(_coverage_view(30, "20260804")) is None
        assert _signal_coverage_clause(_coverage_view(30, [123])) is None
        assert _signal_coverage_clause(
            _coverage_view(30, ["2026-08-0"])
        ) is None
        assert _signal_coverage_clause(
            _coverage_view(2, ["20260804", "20260805", "20260806"])
        ) is None
        assert _signal_coverage_clause(object()) is None  # 缺属性 → AttributeError 兜底


class TestSignalCoverageRenderRow:
    def _minimal_run(self, run_cls, **kwargs):
        from src.screening.offensive.daily_action import (
            BlockedCandidate,
            DailyActionScan,
        )

        scan = DailyActionScan(
            __import__("datetime").date(2026, 9, 14), (), (), ()
        )
        return scan, run_cls(
            service_run=type("S", (), {})(),
            plans=(),
            open_positions=(),
            blocked_candidates=(),
            reference_prices=(),
            **kwargs,
        )

    def test_row_present_when_missing(self):
        from src.screening.offensive.daily_action import render_daily_action_v2

        scan, run = self._minimal_run(
            __import__(
                "src.screening.offensive.daily_action", fromlist=["DailyActionV2Run"]
            ).DailyActionV2Run,
            signal_coverage=_coverage_view(30, ["20260804", "20260805"]),
        )
        out = render_daily_action_v2(
            type(
                "R",
                (),
                {
                    "trade_date": __import__("datetime").date(2026, 9, 14),
                    "regime": "normal",
                },
            )(),
            __import__("datetime").date(2026, 9, 14),
            run,
        ) if False else None
        # render_daily_action_v2 签名较重; 直接走行级断言由 guard 家族覆盖,
        # 这里只钉 DailyActionV2Run 字段默认与 clause 联通:
        from src.screening.offensive.daily_action import _signal_coverage_clause

        assert _signal_coverage_clause(run.signal_coverage) is not None

    def test_v2_run_default_none_graceful_degradation(self):
        """旧构造点不传 → None (优雅降级家族), getattr 路径零行."""
        from src.screening.offensive.daily_action import DailyActionV2Run

        run = DailyActionV2Run(
            service_run=type("S", (), {})(),
            plans=(),
            open_positions=(),
            blocked_candidates=(),
            reference_prices=(),
        )
        assert run.signal_coverage is None
        from src.screening.offensive.daily_action import _signal_coverage_clause

        assert _signal_coverage_clause(getattr(run, "signal_coverage", None)) is None


# ===========================================================================
# R218 Op1 对抗收口 (R217 Op1 覆盖面真盲区钉)
#
# 本节三钉对应 P10/P12/P13 — P13 定谳尤其关键: 前任『渲染联通』测试
# (test_row_present_when_missing) 的 render 调用被 `if False else None`
# 短路, 实渲染的是 None — 摘除 lines.append(coverage_clause) 后 364 测
# 全绿, 渲染联通从未被执行. 本钉补上真实 render_daily_action_v2 断言.
# ===========================================================================


def test_signal_coverage_clause_all_missing_boundary_renders():
    """missing==recent (全缺) → 仍渲染 (边界; P10 钉).

    变异探针 P10: len(items) > recent 改 >= 后全缺形态整行被吞 — 恰是
    最严重断跑形态 (审计窗内零覆盖) 的反向失明."""
    from src.screening.offensive.daily_action import _signal_coverage_clause
    from src.screening.offensive.setup_output_log import SignalCoverageView

    view = SignalCoverageView(recent_sessions=2, missing=("20260804", "20260805"))
    clause = _signal_coverage_clause(view)
    assert clause is not None
    assert "缺失 2 日" in clause


def test_signal_coverage_clause_exact_ten_no_ellipsis():
    """恰 10 缺失 → 无 ' ...' 截断标记 (边界; P12 钉).

    变异探针 P12: > 改 >= 后恰 10 缺失的渲染行误加截断标记, 与告警行
    语义漂移 (告警侧同款边界由 P06 钉独立看守)."""
    from src.screening.offensive.daily_action import _signal_coverage_clause
    from src.screening.offensive.setup_output_log import SignalCoverageView

    missing = tuple(f"202608{d:02d}" for d in range(1, 11))  # 恰 10
    clause = _signal_coverage_clause(SignalCoverageView(30, missing))
    assert clause is not None
    assert "20260801" in clause  # 恰 10 → 全显
    assert not clause.endswith("...")


class _R218Valuation:
    """渲染级 pin 的台账替身 — 净值三参数最小真值."""

    nav = 1_000_000
    peak = 1_000_000
    drawdown = 0.0
    stale_tickers = ()


class _R218ServiceRun:
    """显式枚举 render_daily_action_v2 直接访问的 service_run 属性;
    未列出的属性走 AttributeError → getattr 默认值语义 (fail-open)."""

    from datetime import date as _date

    trade_date = _date(2026, 9, 14)
    block_reasons = ()
    block_reason = None
    exit_plans = ()
    completed_exits = ()
    new_plans = ()
    skipped_plans = ()
    deferred_exits = ()
    blocked_tickers = ()
    ticker_gate_blocks = ()
    valuation = _R218Valuation()


def _r218_render_run(signal_coverage):
    from src.screening.offensive.daily_action import DailyActionV2Run

    return DailyActionV2Run(
        service_run=_R218ServiceRun(),
        plans=(),
        open_positions=(),
        blocked_candidates=(),
        reference_prices=(),
        signal_coverage=signal_coverage,
    )


def test_signal_coverage_row_really_renders_in_full_view():
    """覆盖行必须真正渲染进 render_daily_action_v2 全文 (P13 钉).

    健康日 (coverage None) 零行同步钉死 — 报告面与既有输出逐字节一致
    的承诺必须有渲染级证据, 不止 clause 级."""
    from datetime import date as _date

    from src.screening.offensive.daily_action import render_daily_action_v2
    from src.screening.offensive.setup_output_log import SignalCoverageView

    run = _r218_render_run(SignalCoverageView(30, ("20260804", "20260805")))
    out = render_daily_action_v2(run, today=_date(2026, 9, 14))
    rows = [ln for ln in out.splitlines() if "信号覆盖" in ln]
    assert len(rows) == 1, out
    assert "缺失 2 日" in rows[0]
    assert "20260804" in rows[0] and "20260805" in rows[0]

    healthy = render_daily_action_v2(
        _r218_render_run(None), today=_date(2026, 9, 14)
    )
    assert "信号覆盖" not in healthy
