"""--daily-action — Phase A 核心: 每日机械交易动作 (移除情绪决策)。

输入: 全市场 price_cache + fund_flow store + paper_trading 状态
输出: 今日的具体动作 (BUY/EXIT/SKIP) + 入场价 + 止损 + 仓位 + 风险计划

设计原则 (Phase A "稳定小 edge"):
- 用 Phase 0 验证过的 setup 分布作 Kelly 先验 (不动态拟合, 防过拟合)
- 全市场扫描 (不依赖 --auto 的 score_b 候选池 — 凸性 setup 要极端股票, 不是"好股票")
- drawdown 熔断自动降仓/清仓 (移除"亏时恐慌" 的情绪)
- 预提交止损 + 时间退出 (移除"希望/恐惧")
- 每笔写入 paper_trading journal (暴露行为偏差, 30 天后复盘)
"""

from __future__ import annotations

import json
import logging
import math
from numbers import Real
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from src.screening.offensive.daily_action_service import (
    SETUP_HOLDING_SESSIONS,
    ActionItem,
    PlanCandidate,
    RegimeAuthorization,
)
from src.screening.offensive.daily_action_snapshot import VerifiedDailyActionSnapshot
from src.screening.offensive.data.fund_flow_store import FundFlowRecord
from src.screening.offensive.known_distributions import (
    BTST_EXECUTABLE_REFERENCE,
    get_known_distribution,
)
from src.screening.offensive.paper_tracker import PaperTracker, TradeAction
from src.screening.offensive.price_returns import chained_return_pct
from src.screening.offensive.risk_framework import build_risk_plan
from src.screening.offensive.setups.btst_breakout import BtstBreakoutSetup
from src.screening.offensive.setups.oversold_bounce import OversoldBounceSetup
from src.screening.offensive.statistics import Distribution
from src.tools.ashare_board_utils import is_excluded_ticker
from src.utils.atomic_files import atomic_write_csv, atomic_write_json
from src.utils.date_utils import SignalSessionUnavailable, resolve_signal_session

logger = logging.getLogger(__name__)

# Phase A: 多 setup (BTST T+10 + OversoldBounce T+5), 单仓位上限, 严格风控
# 优化: per-setup 仓位上限 — BTST 有统计显著的 alpha (E=+8.15%), 可分配更大仓位;
# OversoldBounce 无可证明 alpha (E=+0.34%, CI 跨 0), 严格限制仓位.
_MAX_POSITION_PCT = 0.10  # 默认单票上限
_MAX_POSITION_PCT_BY_SETUP: dict[str, float] = {
    "btst_breakout": 0.10,       # v2 ledger stays at 10% until canonical regime evidence is bound
    "oversold_bounce": 0.05,     # OB: 无 alpha, 限制到 5% (即使恢复也低仓位)
}
_MAX_PORTFOLO_PCT = 0.60  # 组合 ≤ 60%
# 最低入场价: 低价股 (<3 元) 尾部亏损严重 (002217 @2.61 → -35.6%, 002560 @12.90 → -31.5%).
# 回测: price>=3 去掉 2 笔垃圾股, E[r] +8.15%→+8.40%, worst -35.6%→-31.5%.
_MIN_ENTRY_PRICE = 3.0
# 最低 trigger_strength: 过滤掉 ranker 底部的垃圾信号.
# 2026-07-12 (5 因子 ranker + T+10) 阈值敏感性回测 (626 只 A 股, 1308 信号):
#   ts>=0.35: n=1114, WR 61.0%, +7.16%, Sharpe 0.365 (旧值)
#   ts>=0.50: n=777,  WR 62.8%, +7.54%, Sharpe 0.383 ← 取此 (平衡 WR/收益/样本量)
#   ts>=0.55: n=634,  WR 64.0%, +7.33%, Sharpe 0.391 (Sharpe 最优但样本少)
#   ts>=0.70: n=330,  WR 65.5%, +7.78%, Sharpe 0.397 (WR 最高但仅 25% 样本)
# 0.50 在 WR (+1.8pp)、收益 (+0.38pp)、Sharpe 上均优于 0.35, 且保留 70% 样本.
_MIN_TRIGGER_STRENGTH = 0.50
_USE_TUSHARE_PRICES = True  # akshare 在本 env 代理封了
_CN_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")
# 买入窗口截止: 信号日 S → 计划买入日 = S 下一交易日开盘. 在买入日当天, 超过此时刻
# 即视为窗口已过, 不再输出新 BUY (避免事后补单/盘中追单).
# 设为 17:00 (而非开盘 09:30): 与信号日 17:00 数据就绪规则统一 —— 只要当天未过 17:00,
# 用户都能看到 "昨日信号 → 今日买入" 的完整计划用于研究盘面; 17:00 后切换到次日信号,
# 旧信号的计划自动失效. paper trading 计划非实盘自动下单, 盘中可读无下单风险.
_ENTRY_WINDOW_CUTOFF = time(17, 0)

# 已验证的 setup 配置 (Phase 0 通过的 setup + 对应 known_distribution)
# (setup_name, setup_class, horizon)
_VERIFIED_SETUPS = [
    ("btst_breakout", BtstBreakoutSetup, 10),  # T+10: 用户 "未来10天" 目标; E[r]+6.57% > T+8 +5.43%; 在 DEFAULT_HORIZONS 内
    ("oversold_bounce", OversoldBounceSetup, 5),
]

# regime 仓位放大已移除 (2026-08-14, 对抗性审查 P1a): 原 crisis=1.2×/risk_off=1.1×
# 加仓表依据 data/paper_trading_backtest 192 笔成交 (crisis 76%/+16.93%), 但该口径有
# 双重缺陷 — (a) 非诚实执行 (信号日 close 入场无滑点; court 发现回放线束传 None 绕过
# _execution_adjusted_return), (b) 成交宇宙选择偏差 (只统计实际买入票, 非全触发候选).
# 诚实 court (T+1开盘+滑点, 全候选, 同窗口 2026-01→07) 结论相反: crisis 9%/-8.98% (n=11),
# risk_off 8%/-16.12% (n=13) — 灾难 regime 该阻断而非加仓. 且加仓系数表从未生效
# (_REGIME_SIZING_EVIDENCE_BOUND 恒 False), 留着只是挂着引信的错误开关.
# 见 data/reports/regime_gate_decision_pack_2026-08-09.md.

# regime gate (2026-08-14 接线, R-5.F 收口): 信号日 regime ∈ {crisis, risk_off} 不开新仓.
# 证据链:
#   1. 诚实 court (T+1开盘+滑点, 全候选, 2026H1): crisis 9%/-8.98% (n=11), risk_off
#      8%/-16.12% (n=13) 灾难; gated BTST-only NAV 1.430 vs ungated 1.133 (+26pp).
#   2. 跨期复现 (2025H2, fund_flow 可得的唯一独立窗口): gated 159 笔 51.4%/+3.97%
#      vs ungated 173 笔 50.0%/+3.71% — 牛市段零成本 (NAV 1.587 vs 1.594), 方向为正.
#   3. 止损×gate 联合网格 (两窗 × {ungated,gated} × {none,fixed8}): fixed8 止损在全部
#      4 组合降收益 (胜率 -9~12pp), gated+无止损 两窗 per-trade 全优 — gate 替代止损.
#   数据局限: 2022/2024 跨期被 fund_flow 缓存阻塞 (2025-07 起), 无法验证.
# detect 照跑 (面板继续积累危机日对照组), 仅在仓位/计划层阻断.
# 见 data/reports/regime_gate_decision_pack_2026-08-09.md,
#     data/reports/stop_loss_x_regime_gate_court_20260814.json.
_REGIME_GATE_BLOCK_REGIMES = frozenset({"crisis", "risk_off"})

# v2 ledger 可承接的 setup 白名单. PlanCandidate.__post_init__ 硬拒白名单外 setup —
# scan 层必须先拦截, 否则按文档恢复 OB (DAILY_ACTION_DISABLED_SETUPS=none) 后,
# OB 命中会在构造 PlanCandidate 时抛异常 → 当日全部新计划 (含 BTST) 被 fail-closed.
_LEDGER_ENABLED_SETUPS = ("btst_breakout",)


def _enforce_open_cap() -> bool:
    """C-PORTFOLIO-CAP (20260710): 组合上限是否计入已开仓位.

    默认 true (修复生效): generate_daily_action 的 portfolio_position_used 从
    tracker.state.open_exposure 起算, T+10 跨日持仓计入 60% 上限 → 敞口守上限.
    真实 journal 曾因 per-run 重置峰值 260% (26 仓), 61 天超 60%.

    设 DAILY_ACTION_ENFORCE_OPEN_CAP=false 可恢复旧 per-run 行为 (逃生口,
    供 owner 对比; 默认行为是修复后的正确口径).
    """
    raw = os.environ.get("DAILY_ACTION_ENFORCE_OPEN_CAP", "").strip().lower()
    return raw not in {"0", "false", "no", "off"}


# 默认暂停的 setup (运行时不进 setup_configs, 不产生 BUY).
# OversoldBounce: 2026 实测 E[r]=+0.34% (n=59) 统计上不异于 0 (95% CI 跨 0, p≈0.85),
# 且尾部亏损比 BTST 更厚 (亏损>10% 占比 20% vs 11%); 暂停避免占用 BTST 的仓位配额.
# 可通过 DAILY_ACTION_DISABLED_SETUPS=none 恢复 (补全历史数据重跑后再决定去留).
_DEFAULT_DISABLED_SETUPS = {"oversold_bounce"}


def _env_setup_disable_list() -> set[str]:
    """解析 DAILY_ACTION_DISABLED_SETUPS → 暂停的 setup 名集合.

    默认含 ``_DEFAULT_DISABLED_SETUPS`` (当前为 oversold_bounce). env 可追加逗号分隔的
    setup 名 (如 ``"oversold_bounce,btst_breakout"``); 特殊值 ``"none"`` 清空默认
    (恢复全部 setup), 便于补全历史数据重跑后一键恢复验证.
    """
    disabled = set(_DEFAULT_DISABLED_SETUPS)
    raw = os.environ.get("DAILY_ACTION_DISABLED_SETUPS", "")
    if raw.strip().lower() == "none":
        return set()
    disabled.update(s.strip() for s in raw.split(",") if s.strip())
    return disabled


def _load_backtest_setup_performance() -> Any | None:
    """Load local paper-backtest setup performance for operator disclosure.

    This is best-effort disclosure only. ``--daily-action`` must still render if
    the local backtest artifact is absent or corrupt.
    """
    try:
        from src.screening.offensive.setup_performance import summarize_setup_performance

        regimes_by_date: dict[str, str] = {}
        regime_path = Path("data/reports/regime_history.json")
        if regime_path.exists():
            regimes_by_date = {str(k): str(v) for k, v in json.loads(regime_path.read_text(encoding="utf-8")).items()}
        return summarize_setup_performance(
            Path("data/paper_trading_backtest/journal.jsonl"),
            regimes_by_date=regimes_by_date,
        )
    except Exception:
        logger.debug("daily-action setup performance disclosure unavailable", exc_info=True)
        return None


# 回测证据纪元半衰 (R74 F1): journal 平仓记录早于该天数即为不同市场纪元 —
# 数字可以照实展示, 但纪元错位必须与数字同行响亮披露, 不许操作员自行发现.
_BACKTEST_STALE_DAYS = 180


def _backtest_staleness_suffix(report: Any | None) -> str:
    """journal as-of + 陈旧标记 — 证据的时间纪元与数字同行披露 (R74)."""
    last = getattr(report, "last_exit_date", None)
    if not last:
        return ""
    try:
        last_day = datetime.strptime(str(last), "%Y%m%d").date()
    except ValueError:
        return ""
    age_days = (date.today() - last_day).days
    if age_days > _BACKTEST_STALE_DAYS:
        return f" (截至{last_day.isoformat()} ⚠陈旧)"
    return f" (截至{last_day.isoformat()})"


def _format_backtest_stats(stats: Any | None) -> str:
    if stats is None or getattr(stats, "n", 0) <= 0:
        return ""
    base = f" (真实回测 n={stats.n} winrate={stats.winrate:.0%} E={stats.expected_return:+.2%})"
    # autodev-32 /loop session 6: small-n warning prevents operator from
    # over-weighting a setup based on a few lucky trades.
    if getattr(stats, "low_confidence", False):
        base += " ⚠少样本"
    return base


def _setup_policy_lines(disabled_setups: set[str] | None = None, *, explain: bool = False) -> list[str]:
    """Render active/paused setup policy with first-principles backtest evidence."""
    disabled = _env_setup_disable_list() if disabled_setups is None else set(disabled_setups)
    report = _load_backtest_setup_performance()
    by_setup = getattr(report, "by_setup", {}) if report is not None else {}
    staleness = _backtest_staleness_suffix(report)

    active_parts: list[str] = []
    paused_parts: list[str] = []
    for name, _cls, _horizon in _VERIFIED_SETUPS:
        stats = by_setup.get(name)
        part = f"{_setup_display_name(name)}{_format_backtest_stats(stats)}{staleness}"
        if name in disabled:
            if name == "oversold_bounce":
                # 暂停理由 = 统计不显著 + 尾部更厚 (不是 crisis 分层; n=21 太小不可靠).
                # 默认只标 "默认暂停"; 完整理由 (CI 跨 0/尾部更厚) 进 --verbose.
                if explain:
                    n = getattr(stats, "n", 0) if stats is not None else 0
                    er = getattr(stats, "expected_return", None) if stats is not None else None
                    evidence_note = f" E={er:+.2%} (n={n}, CI 跨 0 不显著)" if er is not None and n > 0 else ""
                    part = f"{part} — 默认暂停: 实测{evidence_note}, 尾部亏损比 BTST 厚"
                else:
                    part = f"{part} — 默认暂停"
            paused_parts.append(part)
        else:
            active_parts.append(part)

    lines: list[str] = []
    if active_parts:
        lines.append(f"启用 setup: {', '.join(active_parts)}")
    if paused_parts:
        lines.append(f"暂停 setup: {', '.join(paused_parts)}")
    skipped = getattr(report, "skipped_exits", 0)
    if skipped:
        lines.append(f"  提示: {skipped} 条平仓记录缺 realized 标记, 已跳过 (不影响统计完整性)")
    return lines


def _setup_display_name(setup_name: str) -> str:
    """setup 英文标识 → 中文显示名 (保留英文代号便于与文档/日志对照).

    render 输出面向 operator 阅读, 纯英文 setup 名 (btst_breakout/oversold_bounce)
    不直观. 映射为"中文名(英文代号)"格式, 既好看又能与 known_distributions / journal
    里的英文键对上. 未知 setup 原样返回.
    """
    _NAMES = {
        "btst_breakout": "涨停突破",
        "oversold_bounce": "超跌反弹",
    }
    zh = _NAMES.get(str(setup_name or "").strip())
    return f"{zh}({setup_name})" if zh else setup_name


def _load_st_tickers() -> set[str]:
    """加载 ST/*ST 股票集合 (6位代码), 用于 full_market 扫描时过滤.

    --auto 的候选池在 Layer A 第一步就过滤 ST (candidate_pool_compute_pipeline_helpers.py:159),
    但 --daily-action 的 full_market 直扫 price_cache (不经候选池), 需独立过滤.
    ST 股超跌常见, OversoldBounce 容易误命中 (如 002217 ST合力泰).

    数据源: tushare stock_basic (name 含 ST). 失败时空集 (不阻塞).
    """
    from src.tools.tushare_api import get_tushare_token

    token = get_tushare_token()
    if not token:
        return set()
    try:
        import tushare as ts

        pro = ts.pro_api(token=token)
        basic = pro.stock_basic(exchange="", list_status="L", fields="ts_code,name")
        st_codes: set[str] = set()
        for _, row in basic.iterrows():
            name = str(row.get("name", ""))
            if "ST" in name.upper():  # 含 ST, *ST
                st_codes.add(str(row["ts_code"])[:6])
        return st_codes
    except Exception:
        logger.warning("daily_action: failed to fetch ST tickers from tushare, ST filter offline", exc_info=True)
        return set()


def _compact_trade_date(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) == 8 and text.isdigit():
        return text
    try:
        return pd.to_datetime(text).strftime("%Y%m%d")
    except Exception:
        logger.warning("daily_action: _compact_trade_date failed for %r, returning empty", text, exc_info=True)
        return ""


def _load_regime_history() -> dict[str, str]:
    """读取 regime_history.json → {YYYYMMDD: regime_label} (缺失返回空 dict)."""
    regime_path = Path("data/reports/regime_history.json")
    if regime_path.exists():
        try:
            return {str(k): str(v) for k, v in json.loads(regime_path.read_text(encoding="utf-8")).items()}
        except Exception:
            logger.warning("daily_action: failed to parse %s, regime lookup disabled", regime_path, exc_info=True)
    return {}


def _regime_from_history(trade_date: str) -> str:
    """从 regime_history.json 查 regime 标签; 缺失/无记录 → 'normal' (响亮).

    语义分层 (R73): 生产 v2 路径的入场 gate 用 manifest 钉住的
    ``snapshot.regime`` (regime_row 经指纹绑定, 缺失即 BLOCKED — fail-closed,
    绝不到达本函数); 本函数只服务 display/legacy/research 消费面。这些路径
    缺失标签时按 'normal' 放行是 fail-open, 必须响亮披露而非静默 (P2-1:
    宽吞会假装没看到缺口)。
    """
    if not trade_date:
        logger.warning("daily_action: regime 查询日期为空, 按 normal 放行 (display/legacy 路径)")
        return "normal"
    history = _load_regime_history()
    label = history.get(trade_date)
    if label is None:
        logger.warning(
            "daily_action: regime_history 缺 %s 标签, 按 normal 放行 "
            "(display/legacy 路径; v2 生产 gate 用 manifest 钉住的 regime_row 不受影响)",
            trade_date,
        )
        return "normal"
    return label


def _resolve_trade_date_and_regime(*, wall_clock_guard: bool = True) -> tuple[str, str]:
    """从 price_cache + regime_history 确定 trade_date 和 regime.

    不依赖 --auto 报告 (报告的候选池是 score_b 排序, 与凸性 setup 脱节).
    trade_date = price_cache 最新有数据的交易日; regime = regime_history.json 的标签.

    17:00 guard: A 股资金流 ~17:00 才完成当日入库, 盘中 price_cache 可能已含当日
    收盘价但资金流/其它信号未就绪. 若 price_cache 最新日 > 规则计算的信号日 (未过
    17:00 取昨天), 回退到信号日, 避免用不完整的当日数据出信号. 这与 ``--auto`` 的
    ``_resolve_default_end_date`` 用同一套 17:00 规则 (``resolve_signal_date``),
    保证两个系统的信号日对齐, 不再触发 staleness 保护.
    """
    price_dir = Path("data/price_cache")
    regimes_by_date = _load_regime_history()

    # 从任意一个 price_cache CSV 取最新日期
    latest_date = ""
    for csv in price_dir.glob("*.csv"):
        try:
            df = pd.read_csv(csv, dtype={"date": str}, usecols=["date"])
            # Vectorized date normalization — per-row _compact_trade_date calls
            # pd.to_datetime individually (~0.1ms each), costing 1541 rows × 777
            # files = 88s. Vectorized pd.to_datetime processes the entire column
            # at once, giving ~100x speedup.
            raw_dates = df["date"].dropna().astype(str).str.strip()
            # Filter out empty strings early (they become NaN via to_datetime)
            raw_dates = raw_dates[raw_dates.str.len() > 0]
            if len(raw_dates) == 0:
                continue
            mask_compact = raw_dates.str.len().eq(8) & raw_dates.str.isdigit()
            compact_dates = raw_dates[mask_compact]
            non_compact = raw_dates[~mask_compact]
            if len(non_compact) > 0:
                # errors='coerce' turns unparseable dates into NaT → drop them
                converted = pd.to_datetime(non_compact, errors="coerce").dt.strftime("%Y%m%d")
                converted = converted.dropna()
                converted = converted[converted != ""]  # drop empty results
                compact_dates = pd.concat([compact_dates, converted])
            d = compact_dates.max() if len(compact_dates) > 0 else ""
            if d and str(d) > latest_date:
                latest_date = str(d)
        except Exception:
            continue
    if not latest_date:
        latest_date = datetime.now().strftime("%Y%m%d")

    # 17:00 guard: price_cache 最新日若领先于规则信号日 (如盘前已注入当日), 回退到信号日.
    # 用统一的 resolve_signal_session (spec 8.1) 计算规则信号日, 不再内联重复 17:00 逻辑;
    # 无权威日历时 (SignalSessionUnavailable) 保持 price_cache 最新日 (与旧的空 eligible 分支一致).
    if wall_clock_guard:
        now = _current_cn_datetime()
        try:
            rule_signal = resolve_signal_session(
                now_cn=now,
                open_sessions=_load_authoritative_session_dates(),
            )
        except SignalSessionUnavailable:
            rule_signal = None
        if rule_signal is not None:
            latest_date = min(latest_date, rule_signal.strftime("%Y%m%d"))

    regime = regimes_by_date.get(latest_date, "normal")
    return latest_date, regime


def _latest_auto_report_date() -> str:
    """返回最新 auto_screening 报告日期; 缺失/解析失败时返回空字符串."""
    try:
        from src.screening.consecutive_recommendation import resolve_report_dir
        from src.screening.data_quality_audit import _find_latest_report

        latest = _find_latest_report(resolve_report_dir())
        if latest is None:
            return ""
        try:
            payload = json.loads(latest.read_text(encoding="utf-8"))
            date = str(payload.get("date", "") or "").replace("-", "")
            if len(date) == 8 and date.isdigit():
                return date
        except Exception:
            pass
        stem_date = latest.stem.replace("auto_screening_", "")[:8]
        return stem_date if stem_date.isdigit() else ""
    except Exception:
        return ""


def _load_auto_topn_tickers(trade_date: str) -> set[str]:
    """加载信号日 ``--auto`` 报告的 Top-N ticker 集合 (供双信号收敛标记).

    C-DUAL-SIGNAL-CONVERGENCE (20260710): empirical dogfood 发现 BTST 命中里,
    同日也在 ``--auto`` Top-N 的子集历史胜率更高 (76% vs 66%, n=34 vs 99,
    median +7.35% vs +5.67%; ⚠ n 小未达统计显著, 仅供 operator 参考).
    两个独立方法 (BTST 动量突破 + --auto 四策略评分) 同日收敛 = 更强信号.
    本 helper 读 ``auto_screening_{trade_date}.json`` 的 recommendations ticker.

    报告缺失/无信号日 → 空集合 (收敛标记降级为不显示, 不阻塞渲染).
    """
    if not trade_date:
        return set()
    try:
        from src.screening.consecutive_recommendation import resolve_report_dir

        path = resolve_report_dir() / f"auto_screening_{trade_date}.json"
        if not path.exists():
            return set()
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {str(r.get("ticker", "")).split(".")[0] for r in payload.get("recommendations", []) if r.get("ticker")}
    except Exception:
        logger.debug("daily_action: --auto Top-N 加载失败, 收敛标记降级", exc_info=True)
        return set()


def _load_ticker_to_industry_from_snapshots(
    tickers: list[str],
    *,
    snapshot_dir: Path | str = Path("data/snapshots"),
) -> dict[str, str]:
    needed = set(tickers)
    if not needed:
        return {}

    result: dict[str, str] = {}

    # 第一层 (对抗审查 BUG-2, 2026-08-17): --auto 落盘的全市场 SW L1 映射
    # (cache_refresh._persist_sw_industry_snapshot)。此前只靠候选池快照并集,
    # 涨停注入票 (从未进池) 拿不到行业 → BTST 条件3 以「行业缺失=miss」静默
    # 砍掉 (8-14 涨停 62 只中 15 只死在该缺口)。文件缺失/损坏静默落回第二层,
    # 行为回到修复前 — 不改变 fail 语义, 只消除数据管道覆盖缺口.
    sw_snapshot = Path(snapshot_dir) / "sw_industry_latest.json"
    try:
        payload = json.loads(sw_snapshot.read_text(encoding="utf-8"))
        mapping = payload.get("mapping") if isinstance(payload, dict) else None
        if isinstance(mapping, dict):
            for code, industry in mapping.items():
                code6 = str(code)[:6]
                if code6 in needed and industry:
                    result[code6] = str(industry)
    except (OSError, json.JSONDecodeError):
        pass

    # 第二层: 候选池快照并集 (原路径, 离线兜底; SW 文件已覆盖的不再覆盖).
    if not needed.issubset(result):
        snapshots = Path(snapshot_dir)
        for path in sorted(snapshots.glob("candidate_pool_*.json"), reverse=True):
            if needed.issubset(result):
                break
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(payload, list):
                records = payload
            elif isinstance(payload, dict):
                records = []
                for key in ("recommendations", "candidates", "candidate_pool", "selected_candidates", "shadow_candidates"):
                    value = payload.get(key)
                    if isinstance(value, list):
                        records.extend(value)
            else:
                records = []
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                ticker = str(rec.get("ticker") or rec.get("ts_code") or "")[:6]
                industry = str(rec.get("industry_sw") or rec.get("industry") or "").strip()
                if ticker in needed and industry and ticker not in result:
                    result[ticker] = industry
    return result


def _load_industry_day_pct_by_ticker(trade_date: str, tickers: list[str]) -> dict[str, float]:
    """Load real SW L1 one-day pct change for the scan date, keyed by ticker."""

    if not tickers:
        return {}
    try:
        from scripts.setup_research import load_industry_day_pct

        ticker_to_industry = _load_ticker_to_industry_from_snapshots(tickers)
        industry_day_pct = load_industry_day_pct()
    except Exception as exc:  # noqa: BLE001 - missing context should degrade BTST, not crash daily action
        logger.warning("加载行业日涨幅失败, BTST 行业条件将降级 (degraded=True, 不再静默全杀): %s", exc)
        return {}

    result: dict[str, float] = {}
    for ticker, industry in ticker_to_industry.items():
        value = industry_day_pct.get((industry, trade_date))
        if value is not None:
            result[ticker] = float(value)
    return result


def _load_authoritative_session_dates() -> tuple[date, ...]:
    """Load explicit local open sessions (forward-inclusive); never fetch here.

    Prefers ``trade_calendar.json`` — the real A-share open-session calendar
    (including future sessions), refreshed by ``--auto`` via
    :func:`refresh_authoritative_trade_calendar`. This is what lets the service
    compute the next-day entry and the T+10 BTST horizon.

    Falls back to ``regime_history.json`` (a *historical* regime record that can
    never contain future sessions) only when the forward calendar is absent, so
    behaviour degrades gracefully instead of crashing. ``DAILY_ACTION_CALENDAR_PATH``
    overrides both. Reading stays local and deterministic at ``--daily-action``
    time.
    """
    configured = os.environ.get("DAILY_ACTION_CALENDAR_PATH", "").strip()
    if configured:
        path = Path(configured)
    else:
        forward = Path("data/reports/trade_calendar.json")
        path = forward if forward.exists() else Path("data/reports/regime_history.json")
    if not path.exists():
        return ()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw_dates = payload.keys() if isinstance(payload, dict) else payload
        sessions = []
        for raw in raw_dates:
            compact = _compact_trade_date(raw)
            if compact:
                sessions.append(datetime.strptime(compact, "%Y%m%d").date())
        return tuple(sorted(set(sessions)))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        logger.warning("invalid local daily-action calendar: %s", path, exc_info=True)
        return ()


def refresh_authoritative_trade_calendar(
    reports_dir: Path | str | None = None,
    *,
    start: str = "20200101",
    forward_days: int = 90,
    fetch: Callable[[str, str], list[str]] | None = None,
) -> Path | None:
    """Fetch and persist a forward-inclusive A-share open-session calendar.

    ``regime_history.json`` is historical only, so ``--daily-action`` could not
    resolve the next-day entry or the T+10 horizon and returned
    ``calendar_unavailable`` with zero plans. This writes
    ``trade_calendar.json`` spanning ``start`` .. today+``forward_days`` using
    the authoritative exchange calendar (tushare ``trade_cal``), giving the
    deterministic daily-action loader real forward sessions.

    Never overwrites an existing calendar with an empty result (a provider
    failure must not blind the next run). Returns the written path, or ``None``
    when the authoritative source produced nothing.
    """
    if fetch is None:
        from src.tools.tushare_api import get_open_trade_dates as fetch

    reports = Path(reports_dir) if reports_dir is not None else Path("data/reports")
    end = (_current_cn_datetime().date() + timedelta(days=forward_days)).strftime("%Y%m%d")
    try:
        raw_sessions = fetch(start, end)
    except Exception:
        logger.warning("trade calendar fetch failed for %s-%s", start, end, exc_info=True)
        return None
    normalized = sorted(
        {_compact_trade_date(value) for value in (raw_sessions or []) if _compact_trade_date(value)}
    )
    if not normalized:
        # Fail closed: never clobber a previously-good calendar with nothing.
        return None
    # 前向覆盖下限: 日历年尾数据商未发布次年日历时, 截断的日历照常覆盖写会让
    # T+10 horizon 在次年静默失效 (calendar_unavailable 被误读为"今日无信号").
    # 前向覆盖不足 30 天时保留旧文件并告警.
    last_session = normalized[-1]
    from datetime import datetime as _dt_cls

    last_date = _dt_cls.strptime(last_session, "%Y%m%d").date()
    min_forward = _current_cn_datetime().date() + timedelta(days=30)
    if last_date < min_forward:
        logger.warning(
            "trade calendar forward coverage too short (%s < %s), keeping existing file",
            last_date,
            min_forward,
        )
        return None
    reports.mkdir(parents=True, exist_ok=True)
    target = reports / "trade_calendar.json"
    atomic_write_json(target, normalized)
    return target


def _resolve_next_trade_date(
    trade_date: str, sessions: tuple[date, ...] | None = None
) -> str:
    """Resolve from local authoritative sessions, failing closed on missing coverage."""
    try:
        from src.paper_trading.btst_trade_calendar import TradingSessionCalendar

        signal = datetime.strptime(_compact_trade_date(trade_date), "%Y%m%d").date()
        calendar = TradingSessionCalendar(
            _load_authoritative_session_dates() if sessions is None else sessions
        )
        if not calendar.contains_session(signal):
            return ""
        return calendar.next_session(signal).strftime("%Y%m%d")
    except (TypeError, ValueError):
        return ""


def _wall_clock_today() -> date:
    """生产墙钟单一接缝 (R206 Op1): 「剩N天」读时刻锚的默认取值点.

    独立函数而非内联 date.today() — 测试注入墙钟时 patch 此接缝而不 patch
    模块 date (替换 date 类会污染全部 isinstance 检查: 真 date 实例对
    date 子类 isinstance 为 False, R206 RED 期实证).
    """
    return date.today()


def _coerce_today_yyyymmdd(today: date | str | None) -> str:
    """Normalize an injectable "today" to ``YYYYMMDD``.

    ``None`` falls back to the real wall clock — the production default.
    Tests pass an explicit value so calendar drift can never turn them red
    (R90 family: a test that depends on wall-clock-vs-fixture arithmetic
    silently goes red once the calendar crosses the fixture date).
    """

    if today is None:
        return datetime.now().strftime("%Y%m%d")
    if isinstance(today, datetime):
        return today.strftime("%Y%m%d")
    if isinstance(today, date):
        return today.strftime("%Y%m%d")
    return str(today).replace("-", "")


def _current_cn_datetime() -> datetime:
    """Current wall time in the A-share operating timezone."""
    return datetime.now(_CN_TZ)


def _normalize_now_to_cn(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now
    return now.astimezone(_CN_TZ)


def _missed_entry_window_reason(
    trade_date: str,
    *,
    now: datetime | None = None,
    sessions: tuple[date, ...] | None = None,
) -> str:
    """Return a blocking reason when the signal's next-open entry window has passed."""
    signal_date = str(trade_date or "").strip().replace("-", "")
    if len(signal_date) != 8 or not signal_date.isdigit():
        return ""

    next_trade_date = (
        _resolve_next_trade_date(signal_date)
        if sessions is None
        else _resolve_next_trade_date(signal_date, sessions)
    )
    if len(next_trade_date) != 8 or not next_trade_date.isdigit():
        return "calendar_unavailable: 本地权威交易日历缺少信号日或下一开市日覆盖"

    now_cn = _normalize_now_to_cn(now or _current_cn_datetime())
    now_date = now_cn.strftime("%Y%m%d")
    window_has_passed = now_date > next_trade_date or (now_date == next_trade_date and now_cn.time() >= _ENTRY_WINDOW_CUTOFF)
    if not window_has_passed:
        return ""

    cutoff_label = f"{_ENTRY_WINDOW_CUTOFF.hour:02d}:{_ENTRY_WINDOW_CUTOFF.minute:02d}"
    return f"信号日 {signal_date} 对应计划买入日 {next_trade_date} 开盘, " f"当前时间 {now_cn.strftime('%Y%m%d %H:%M')} 已过 {cutoff_label} 买入窗口已错过; " "为避免盘中追单或事后补单, 本次不输出新 BUY. " f"请在 {next_trade_date} 收盘数据完成后刷新缓存, 再生成下一交易日计划"


@dataclass
class DailyAction:
    """今日单只票的动作。"""

    ticker: str
    setup: str
    action: str  # "BUY" | "SKIP"
    kelly_pct: float
    entry_price: float
    soft_stop: float
    hard_stop: float
    time_exit: str
    invalidation_condition: str
    distribution_summary: str  # "n=5374 winrate=51% cv=1.53 E=+2.6%"
    reasoning: str
    # Bug B (2026-07-10): 命中基于残缺条件 (如资金流历史 < 5 日无法判均值) 时为 True.
    # 当前 fund_flow_cache 普遍浅, 绝大多数 BTST 命中是 degraded — 运行时检测口径
    # 比 known_distributions 的深历史回测更宽松 (少了资金流均值过滤), 必须向 operator 披露.
    degraded: bool = False
    degradation_reason: str = ""
    # trigger_strength: setup detect 产出的 0-1 触发强度 (星期+板块+区间位置+波动率压缩).
    # 决定同 setup 内候选的排序, render 需展示让排序可解释. 默认 0 兼容旧构造.
    trigger_strength: float = 0.0
    # block_reason: 候选被风控过滤的具体原因 (价格/强度/行业/敞口), render 展示让 operator 知道为何没买.
    # 空字符串 = 未被过滤 (已录入或未进过滤循环).
    block_reason: str = ""
    # metadata: setup detect 产出的结构化诊断 (fund flow / pre_runup / industry / 阈值等),
    # 供 live setup 输出记录器落盘, 为将来跨周期验证攒样本外数据. 默认空 dict.
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class BlockedCandidate:
    ticker: str
    reason: str
    reference_price: float
    # setup / entry_price 别名: setup_output_log._record 按 legacy 字段名取数
    # (setup/block_reason/entry_price/trigger_strength), v2 迁移后 blocked 行曾
    # 全部退化为空壳. 默认空值兼容旧构造.
    setup: str = ""
    trigger_strength: float = 0.0
    # metadata: detect 诊断 (强度分量等), 供"触发强度不足"等阻断原因下钻到
    # 具体维度. compare=False: dict 不可哈希, 且诊断不影响候选身份.
    metadata: dict = field(default_factory=dict, compare=False)

    @property
    def block_reason(self) -> str:
        return self.reason

    @property
    def entry_price(self) -> float:
        return self.reference_price


@dataclass(frozen=True)
class ScanFunnel:
    """扫描漏斗计数 (snapshot 路径): 回答"为什么只有这几只候选".

    未命中票从来不是"候选", 只在计数里可见 — 漏斗把沉默的大多数变成数字.
    prefilter 阶段标签 "涨幅≥9.5%" 是全板块公共下限的宽松预筛: 20%/30% 板的
    大涨非涨停日也计入, detect 内部才按板块自适应阈值精确判定涨停.
    多 setup 同时启用时计数按 ticker×setup 评估次数计 (当前仅 btst 启用,
    评估次数 = 票数).

    闭合扩展 (2026-08-23 对抗审查 Item 3): universe/verify_blocked/
    excluded_permanent/data_rejected 把首数与宇宙的差额变成可解释数字 —
    此前 "扫描 1645" 与宇宙 1733 的 88 差额静默不可见, 票可以在无痕通道里
    从"命中已建仓"变成"从未存在" (2026-08-20 事件). universe 为 None 时
    (旧构造点) 渲染退化为旧格式.
    """

    scannable: int
    prefilter_passed: int
    hits: int
    universe: int | None = None
    verify_blocked: int = 0
    excluded_permanent: int = 0
    data_rejected: int = 0
    # R191 Op1: 就绪门拦截通道 — scannable_tickers 在验证拒绝之外还有两道过滤
    # (manifest 成员资格 / 无 scannable 能力), 此前这批票在宇宙→扫描之间无痕
    # 消失, 闭合格式算术不闭合 (2026-09-12 实录: 1991→1912 差 79 = st_stock 70
    # / suspended 8 / price_missing_unexplained 1). readiness_miss_stages 按
    # 启用 setup 的 block_reasons 分桶 (每票恰计一次, 多原因排序 + 号连接;
    # 无启用 setup → no_enabled_setup, 不在 manifest → not_in_readiness).
    readiness_excluded: int = 0
    readiness_miss_stages: dict[str, int] | None = None
    # plan_eligible 拦截通道 (candidate_not_plan_eligible): 此前只进 blocked
    # 列表, 漏斗头算术对它断链.
    not_plan_eligible: int = 0
    # prefilter→hits 之间的 per-condition 分桶 (R80 Op2): 检测器 miss_stage 标签
    # → 票数 (如 c2_flow_below_mean=66). None = 旧构造点退化旧格式; 未标注 miss
    # 落 'unattributed' 桶. 零命中日自解释的地基 — 0828 取证曾只能手工复现.
    detect_miss_stages: dict[str, int] | None = None


@dataclass(frozen=True)
class DailyActionScan:
    signal_date: date
    candidates: tuple[PlanCandidate, ...]
    blocked_candidates: tuple[BlockedCandidate, ...]
    reference_prices: tuple[tuple[str, float], ...] = ()
    snapshot_id: str | None = None
    funnel: ScanFunnel | None = None
    # 信号日 regime (verified snapshot 携带): 渲染层披露 "今日为何能/不能开新仓"
    # 的前置条件 — 此前只能从 "有无计划" 反推, 危机日阻断时 operator 看不到原因.
    regime: str | None = None


@dataclass(frozen=True)
class PlanDetail:
    """新计划的操作员可读详情 — 渲染层只格式化, 不再自行取数.

    由 complete_daily_action_v2 从 PlanCandidate (trigger_strength/metadata) +
    冻结先验分布 + 交易日历 (T+N 到期日) 一次性组装. 止盈止损口径 = 策略真实
    合约: 默认退出只有 T+N 时间退出; 止损价仅披露参考 (止损×gate 联合网格证
    fixed8 止损 4/4 组合降收益 → 止损执行不落地, gate 替代止损), 无止盈规则
    (凸性策略让利润奔跑到期). 见 data/reports/regime_gate_decision_pack_2026-08-09.md.
    """

    ticker: str
    setup: str
    horizon: int
    trigger_strength: float
    expected_exit_date: date | None
    distribution: Distribution | None
    # compare=False: dict 不可哈希, 且诊断不影响详情身份 (与 PlanCandidate 同例).
    metadata: dict = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class PendingPlanRef:
    """既有待成交计划的只读引用 — 渲染对账 join 的台账侧输入.

    2026-08-20 事件: 22:47 重跑的操作员视图对 18:09 创建的待成交计划只字未提
    (摘要"无新计划"与敞口行"待成交 6%"同屏互不引用). 本结构把"本信号日台账
    里已有、但本次扫描未再检出"的计划显式带进渲染层 — 真相只能被陈述, 不能
    因为某次运行没看见就消失.
    """

    ticker: str
    planned_entry_date: date | None
    planned_weight: float | None
    # PLAN_CREATED 事件的 occurred_at (ISO 字符串); 无事件记录时 None → 渲染"—"
    created_at: str | None = None


@dataclass(frozen=True)
class DailyActionV2Run:
    service_run: Any
    plans: tuple[Any, ...]
    open_positions: tuple[Any, ...]
    blocked_candidates: tuple[BlockedCandidate, ...]
    reference_prices: tuple[tuple[str, float], ...]
    # plan_details: 新计划区的完整交易计划 (买入/理由/先验/退出). 可选 —
    # DailyActionService.render 等旧构造点不传, 渲染退化为单行格式.
    plan_details: tuple[PlanDetail, ...] = ()
    # funnel: 扫描漏斗计数 (snapshot 路径产出); None 时渲染省略漏斗行.
    funnel: ScanFunnel | None = None
    # capacity_skipped: 计划层容量拦截 (行业集中/组合敞口/单票上限) — 漏斗
    # 算术闭合的第三项 (命中 = 可计划 + 不可计划 + 容量拦截). 旧构造点不传
    # (与 funnel 同例的优雅降级).
    capacity_skipped: tuple[Any, ...] = ()
    # regime: 信号日市场状态 (crisis/risk_off 会阻断新仓), None 时渲染省略.
    regime: str | None = None
    # undetected_pending_plans: 本信号日台账已有、本次扫描未再检出的待成交计划
    # (渲染对账 join 的第四态). None/空时渲染省略, 旧构造点不受影响.
    undetected_pending_plans: tuple[PendingPlanRef, ...] = ()
    # gap_shadow_line: 影子日度可见性行 (R200 Op1; 纯披露 宪法 #2, fail-open
    # 家族纪律). complete 装配时读 canonical sidecar 位置 (双源记录唯一落点),
    # 缺失/损坏 → None 渲染整节省略, 旧构造点不受影响 (与 funnel 同款优雅降级).
    gap_shadow_line: str | None = None
    # pending_exit_releases: EXIT_PENDING 持仓的释放日程投影 (R202 Op1; 纯披露
    # 宪法 #2). forced_exit_target_date 是台账持久化的强制退出事实, 前瞻敞口
    # 恢复日程必须含它 (9/11 实录: 最大释放 cohort 于释放前一日从日程消失,
    # cap 恢复注记挂错日期). 旧构造点不传 → () 优雅降级 (与 funnel 同款).
    pending_exit_releases: tuple[Any, ...] = ()
    # signal_coverage: 信号覆盖快照 (R217 Op1; 纯披露 宪法 #2) — 覆盖断层
    # (setup_output_log 缺失日) 从 log-WARNING 升入报告面, 9:25 决策面与
    # JSON 消费者可见. 旧构造点不传 → None 渲染省略 (与 funnel 同款优雅降级);
    # 健康日 (缺失 0) 零行, 与既有输出逐字节一致.
    signal_coverage: Any | None = None


_BLOCK_REASON_ZH = {
    "daily_action_readiness_missing": "就绪清单缺失",
    "readiness_snapshot_load_failed": "就绪快照加载失败",
    "readiness_manifest_invalid": "就绪清单无效",
    "readiness_schema_unsupported": "就绪清单版本不支持",
    "readiness_date_mismatch": "就绪清单日期不匹配",
    "readiness_manifest_not_healthy": "就绪清单不健康",
    "readiness_identity_mismatch": "就绪身份不匹配",
    "snapshot_fingerprint_mismatch": "快照指纹不匹配",
    "readiness_scan_failed": "就绪快照扫描失败",
    # 证据写入失败 (2026-08-23 Item 3): 日志是 panel 样本外证据的载体, 写失败
    # 时新计划必须阻断 (计划不得脱离证据创建), 生命周期结算照常渲染.
    "setup_output_log_write_failed": "信号日志写入失败（新计划已阻断，已结算生命周期照常显示；请重跑）",
    "calendar_unavailable": "交易日历不可用",
    "incomplete_setup_data": "setup 数据不完整",
    "setup_disabled_by_default": "setup 默认暂停",
    "setup_not_ledger_enabled": "setup 未在台账启用",
    "drawdown_circuit_breaker": "组合回撤熔断",
    "entry_window_missed": "入场窗口已过（当前已过入场日 09:30，新计划将按不可执行的开盘价记账）",
    "detector_degraded": "检测器降级",
    "regime_gate_halt": "regime 闸（危机/避险日不开新仓）",
    "regime_authorization_evidence_unavailable": "regime 加仓证据暂不可验，按 10% 单票上限披露",
    "trigger_strength_below_threshold": "触发强度不足",
    "stale_price_cache": "价格缓存过期",
    "candidate_not_plan_eligible": "候选不具备计划资格",
    "entry_price_below_minimum": "入场价低于最低门槛",
    # auto_pipeline 的就绪发布未达 healthy 时, --auto 报告 payload 携带此码
    # (canonical manifest 缺位, 只有降级 attempt 记录) — 8/14 实证它曾以原始
    # snake_case 漏到 --auto 摘要, 操作员无法读.
    "readiness_attempt": "就绪清单未发布，仅有降级尝试记录",
}


def _block_reason_zh(reason: str | None, *, verbose: bool = False) -> str:
    if not reason:
        return "未知数据护栏"
    # 运行级阻断码与 manifest 门控码共用一张渲染词汇表 (与 _run_block_reason_zh
    # 同序): 门控码偶会经 global_reason 通道到达运行级渲染, 缺表时不能只回退
    # "数据护栏未通过" 这种无信息泛化文案.
    label = _BLOCK_REASON_ZH.get(str(reason)) or _DEBUG_GATE_REASON_ZH.get(str(reason), "数据护栏未通过")
    return f"{label}（{reason}）" if verbose else label


def _format_drawdown(drawdown: float) -> str:
    """回撤显示: 0 (含 -0.0) 时不带符号, 避免 '+0.0%' 误导; 否则带 +/- 符号."""
    formatted = f"{drawdown:+.1%}"
    return "0.0%" if formatted in ("+0.0%", "-0.0%") else formatted


def _disp_width(text: str) -> int:
    """CJK 感知的显示宽度: 东亚宽/全角字符计 2, 其余计 1.

    终端对齐需要按显示宽度而非字符数 — 否则「亨通光电」与「阿莱德」在
    len() 下只差 1, 在屏幕上却差 2 列, 列就永远对不齐.
    """
    import unicodedata

    return sum(
        2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1 for ch in text
    )


def _pad_to(text: str, width: int) -> str:
    """把 text 右补空格到指定显示宽度, 供多行同列对齐."""
    return text + " " * max(0, width - _disp_width(text))


def _render_section(title: str, rows: Sequence[str]) -> list[str]:
    """输出一节: 标题 + 缩进行; 无行时显式输出「无」.

    空节用「无」而非整节省略 — 操作员因此能区分「今天没有这类事件」与
    「这次运行没产出这类事件」两种状态, 避免把静默当成健康.
    """
    lines = [title]
    if rows:
        lines.extend(f"  {row}" for row in rows)
    else:
        lines.append("  无")
    return lines


def _weekday_zh(d: date) -> str:
    return "一二三四五六日"[d.weekday()]


def _format_created_at(raw: str | None) -> str:
    """台账事件 occurred_at (ISO UTC) → 北京时间 "MM-DD HH:MM" 短格式.

    退化链: 无记录→"—"; 解析/时区失败→原样字符串. 渲染辅助, 绝不抛.
    """
    if not raw:
        return "—"
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            return raw
        return parsed.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%m-%d %H:%M")
    except (ValueError, TypeError, OSError):
        return raw


# 强度分量 metadata key → 中文标签 (与 btst_breakout detect 的 strength 公式同序).
# board_score 是"上市板"质量分 (002/300/301/688/60x=0.95, 000/001 深主板=0.0),
# 不是行业板块效应 — 行业动量是独立条件 (行业当日>2%) 与本分量无关. 旧标签
# 「板块」与下一行「行业当日 +X%」并排会被误读成行业动量 (2026-08-18 审查项 4).
_STRENGTH_COMPONENT_LABELS = (
    ("board_score", "上市板"),
    ("low_vol_score", "低波"),
    ("squeeze_score", "压缩"),
    ("volume_score", "量能"),
    ("range_score", "振幅"),
)


def _finite_float(value: Any) -> float | None:
    """metadata 取值守卫: 非数值/NaN/inf 一律视为缺失 (该段省略, 不编造)."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _fmt_ref_price(value: Any) -> str:
    """参考价展示守卫: 非正/非有限数值 (None/0/NaN/inf) 显式报缺失.

    NaN 是 truthy — `if ref` 会把 NaN 渲染成 "参考价 ~nan" (falsy/NaN 家族).
    """
    finite = _finite_float(value)
    return f"参考价 ~{finite:.2f}" if finite is not None and finite > 0 else "参考价缺失"


def _format_plan_detail_rows(
    detail: PlanDetail,
    *,
    reference_price: float | None,
    planned_entry_date: date | None,
    converge: bool,
) -> list[str]:
    """新计划的完整交易计划块: 买入价位口径 / 买入理由 / 先验胜率赔率 / 退出合约.

    行首带 2 空格 — _render_section 统一再缩进 2, 渲染后共 4 列, 从属于上方
    计划首行. 逐票字段 (涨停结构/失效参考价) 来自 detect metadata, 缺失即整段
    省略, 绝不编造; setup 级冻结先验与 T+N 退出合约不依赖逐票数据, 始终展示.
    """
    md = detail.metadata or {}
    rows: list[str] = []

    # 买入价位: 策略的真实执行口径 = 入场日开盘价 (参考价只是信号日收盘);
    # 开盘涨停/停牌由 classify_open_fill fail-closed 自动跳过该计划.
    if planned_entry_date is not None:
        buy_row = f"  买入：{planned_entry_date.month}/{planned_entry_date.day}（周{_weekday_zh(planned_entry_date)}）开盘价执行"
        if reference_price:
            buy_row += f"（参考价 ~{reference_price:.2f} 为信号日收盘，非挂单价）"
        buy_row += "；开盘涨停/停牌自动放弃"
        rows.append(buy_row)

    # 买入理由: 强度 (候选排序与仓位的真实依据) + 5 分量 + 能量耦合 bonus.
    reason = f"  理由：强度 {detail.trigger_strength:.2f}"
    components = [
        f"{label} {score:.2f}"
        for key, label in _STRENGTH_COMPONENT_LABELS
        if (score := _finite_float(md.get(key))) is not None
    ]
    energy_bonus = _finite_float(md.get("energy_bonus"))
    if components:
        reason += f"（{' · '.join(components)}"
        if energy_bonus:
            reason += f" + 能量耦合 {energy_bonus:.2f}"
        reason += "）"
    if converge:
        reason += "  ⭐双信号"
    rows.append(reason)

    # 涨停结构 (逐票): 幅度/连板/涨停前 5 日/主力净流入/行业当日, 缺哪段省哪段.
    structure: list[str] = []
    pct = _finite_float(md.get("pct_change"))
    if pct is not None:
        streak_raw = _finite_float(md.get("limit_up_streak"))
        streak = int(streak_raw) if streak_raw is not None else 1
        streak_label = "首板" if streak <= 1 else f"{streak} 连板"
        structure.append(f"涨停 {pct:+.1f}%（{streak_label}）")
    pre_runup = _finite_float(md.get("pre_5d_runup_pct"))
    if pre_runup is not None:
        structure.append(f"涨停前 5 日 {pre_runup:+.1f}%")
    inflow = _finite_float(md.get("main_net_inflow"))
    if inflow is not None:
        structure.append(f"主力{'净流入' if inflow >= 0 else '净流出'} {abs(inflow) / 1e8:.1f} 亿")
    industry_pct = _finite_float(md.get("industry_pct"))
    if industry_pct is not None:
        structure.append(f"行业当日 {industry_pct:+.1f}%")
    if structure:
        rows.append(f"  {' · '.join(structure)}")

    # 先验胜率赔率: 冻结分布 (披露层 — 仓位不消费这些数字, 见 known_distributions 头注).
    # 标签口径中性 (2026-08-19 重校准后先验即 court 扣费口径, 不再统一标「未扣费」):
    # 扣费与否由 Distribution.provenance 表达, 样本出处脚注 (含执行口径参考)
    # 在新计划区末尾渲染一次, 不逐票重复.
    dist = detail.distribution
    if dist is not None:
        payoff = dist.avg_gain / abs(dist.avg_loss) if dist.avg_loss else None
        payoff_text = f" · 盈亏比 {payoff:.1f}（盈 {dist.avg_gain:+.1%} / 亏 {dist.avg_loss:+.1%}）" if payoff else ""
        rows.append(
            f"  先验（T+{detail.horizon} 历史回放 n={dist.n}）：胜率 {dist.winrate:.0%}"
            f"{payoff_text} · 期望 {dist.expected_return:+.1%}"
            f"（CI90 {dist.ci_low:+.1%}~{dist.ci_high:+.1%}）"
        )

    # 退出合约: 默认退出只有 T+N 时间退出 (到期无条件卖出), 无止盈规则
    # (凸性策略让利润奔跑到期).
    if detail.expected_exit_date is not None:
        exit_label = f"预计 {detail.expected_exit_date.month}/{detail.expected_exit_date.day}（周{_weekday_zh(detail.expected_exit_date)}）到期"
    else:
        exit_label = f"第 {detail.horizon} 个持有交易日到期"
    rows.append(f"  退出：T+{detail.horizon} 时间退出（{exit_label}，无条件卖出）— 本策略默认退出")

    # 失效参考价: 仅披露参考 — 止损×gate 联合网格证 fixed8 止损 4/4 组合降收益,
    # paper P&L 不按止损出场; 供人工跟单自行参考. 盘整区底部过远时 detect 会用
    # 兜底 pct 截断 (stop_price > range_low), 此时明示"兜底"以免把止损线误读成
    # 真实底部 (真实例: 600487 20260814 底部 45.60 vs 兜底线 57.94).
    range_low = _finite_float(md.get("range_low"))
    range_stop_pct = _finite_float(md.get("range_based_stop_pct"))
    if range_low is not None and range_stop_pct is not None and reference_price:
        stop_price = reference_price * (1 + range_stop_pct)
        if range_low < stop_price - 0.01:
            anchor = f"{range_stop_pct:+.1%} 兜底，真实盘整区底部 {range_low:.2f} 过远"
        else:
            anchor = f"盘整区底部 {range_low:.2f}，{range_stop_pct:+.1%}"
        rows.append(
            f"  失效参考：跌破 {stop_price:.2f}（{anchor}）"
            f"— 仅披露参考，回测证明不执行止损更优"
        )
    return rows


# ---------------------------------------------------------------------------
# 诊断明细 (--verbose) 翻译层
# 每行 = 代码+名称 + 持仓状态 (浮盈亏/持有天数, 仅持有中) + 中文含义 + 执行状态.
# 原始审计码不在终端视图重复携带 — 中文措辞由下方映射表逐一翻译, 未知码
# fail-closed 回退为原文内联显示 (不崩溃、不吞信息, 新增枚举值无需同步改
# 这里也能安全渲染); key=value 原始码持久在 JSON 报告/事件日志, 供日志对照.
# ---------------------------------------------------------------------------

# ActionItem.reason (入场/退出/生命周期) + 影子退出评估 reason, 按业务含义措辞.
_DEBUG_REASON_ZH = {
    # 计划/入场
    "entry_planned": "新计划已登记",
    "entry_filled": "计划已按开盘价成交",
    "entry_expired": "计划已过入场日未成交，自动作废",
    "entry_not_due": "未到入场日，计划继续等待",
    "entry_queue_unknown": "入场日开盘队列状态未知，按计划未成交处理",
    "entry_unexecutable": "入场日开盘不可成交（涨停/停牌等），计划跳过",
    "entry_calendar_unavailable": "交易日历不可用，计划无法结算",
    "cost_version_mismatch": "执行成本版本与登记时不一致，计划跳过",
    "higher_priority_pending": "有更高优先级计划未结算，本计划等待",
    "portfolio_capacity": "组合敞口达上限，计划跳过",
    "ticker_capacity": "单票仓位达上限，计划跳过",
    "lot_floor_zero_shares": "目标金额不足一手（100 股），计划跳过",
    "cash_capacity": "现金不足，计划跳过",
    # 退出
    "maximum_holding_session": "持有期届满，计划到期开盘退出",
    "pending_exit": "已标记退出，等待强制退出日结算",
    "exit_filled": "已按开盘价完成退出",
    "unexecutable_proxy": "当日不可成交（停牌/跌停），退出延期",
    "unknown_queue": "当日成交状态未知，退出延期",
    "forced_realization_stale": "延期超上限，按最后可得价强制了结",
    # 影子退出评估
    "hold": "未触发退出条件",
    "close_below_trailing_line": "收盘跌破移动退出线",
    "insufficient_data": "数据不足，无法评估",
}

_DEBUG_EXECUTION_ZH = {
    "pending": "待成交",
    "paper": "模拟执行",
    "broker_confirmed": "券商确认执行",
}

_DEBUG_SOURCE_ZH = {
    "pending": "待成交",
    "synthetic_open": "模拟开盘成交",
    "manual_confirmation": "人工确认成交",
    "broker_import": "券商导入成交",
}

# manifest/快照门控拦截码 (service 层 _snapshot_eligible_candidates /
# _manifest_eligible_candidates 产出). fingerprint_mismatch:* 等内嵌动态值的
# 码不在此表 — 回退原文, 附录本就保留完整内容.
_DEBUG_GATE_REASON_ZH = {
    "candidate_date_mismatch": "候选信号日与快照不一致",
    "candidate_snapshot_mismatch": "候选快照身份不匹配",
    "candidate_setup_mismatch": "候选 setup 与快照不一致",
    "candidate_not_plan_eligible": "候选不具备计划资格",
    "candidate_consumed_fingerprint_mismatch": "候选输入指纹与快照不匹配",
    "snapshot_date_mismatch": "快照日期与信号日不一致",
    "snapshot_identity_missing": "快照身份缺失",
    "healthy_manifest_missing": "健康就绪清单缺失",
    "manifest_identity_mismatch": "就绪清单身份不匹配",
    "manifest_invalid": "就绪清单无效",
    "manifest_ticker_absent": "就绪清单缺该票",
    "manifest_ticker_identity_mismatch": "清单内票据身份不匹配",
    "manifest_ticker_date_mismatch": "清单内票据日期不匹配",
    "readiness_not_trade_ready": "就绪状态不可交易",
    "manifest_fingerprint_missing": "清单指纹缺失",
    "current_fingerprint_missing": "当前缓存指纹缺失",
}


def _run_block_reason_zh(code: str) -> str:
    """运行级阻断码 → 中文: 先查渲染层阻断表, 再查门控表, 都没有回退原文."""
    return _BLOCK_REASON_ZH.get(code) or _DEBUG_GATE_REASON_ZH.get(code) or code


def _format_strength_breakdown(metadata: dict) -> str:
    """强度不足候选的分量下钻行: 5 个等权分量 (满分各 0.20) + 短板定位.

    回答"哪些因素导致强度不足" — 短板 = 得分最低的分量 (同分并列全列).
    metadata 缺分量时返回空串 (调用方整行省略, 不编造).
    """
    md = metadata or {}
    components = [
        (label, score)
        for key, label in _STRENGTH_COMPONENT_LABELS
        if (score := _finite_float(md.get(key))) is not None
    ]
    if not components:
        return ""
    text = "  强度分量：" + " · ".join(f"{label} {score:.2f}" for label, score in components)
    energy_bonus = _finite_float(md.get("energy_bonus"))
    if energy_bonus:
        text += f" + 能量耦合 {energy_bonus:.2f}"
    floor = min(score for _label, score in components)
    laggards = [f"{label} {score:.2f}" for label, score in components if score == floor]
    return f"{text} — 短板：{'、'.join(laggards)}"


def _settle_date_zh(target: Any) -> str:
    """强制结算日子句: 具体日期替换抽象的「强制退出日」.

    fail-open 家族纪律: 非 date (含 datetime 子类) → 空串, 渲染退回
    原表措辞, 绝不为披露猜测日期.
    """
    if not isinstance(target, date) or isinstance(target, datetime):
        return ""
    return f"{target.month}/{target.day}（周{_weekday_zh(target)}）"


def _pnl_holding_clause(entry_date: Any, unrealized_pct: Any, as_of: date) -> str:
    """持仓状态子句「浮 X%（持有 N 天）」— 回答"我拿了这么多天, 什么状况".

    浮盈亏与持有天数独立 fail-open: 任一缺失/非有限/不构成有效区间 → 对应
    部分省略; 持有天数以日历日计 (_maturity_clause「剩N天」同口径), 入场
    当日 (N=0) 不显示天数.
    """
    pnl = ""
    if isinstance(unrealized_pct, Real) and not isinstance(unrealized_pct, bool):
        if math.isfinite(unrealized_pct):
            pnl = f"浮 {unrealized_pct:+.1%}"
    days_text = ""
    if isinstance(entry_date, date) and not isinstance(entry_date, datetime):
        try:
            days = (as_of - entry_date).days
        except TypeError:
            days = 0
        if days > 0:
            days_text = f"持有 {days} 天"
    if pnl and days_text:
        return f"{pnl}（{days_text}）"
    return pnl or days_text


def _state_zh(execution_zh: str, source_zh: str) -> str:
    """执行状态短语: 同义只显示一次; 共享前缀 (模拟/券商) 也只保留一次.

    「模拟执行 · 模拟开盘成交」的双「模拟」堆砌降噪为「模拟执行 · 开盘成交」;
    前缀不足 2 字或后缀为空时回退原文拼接, 未知码不吞信息.
    """
    if execution_zh == source_zh:
        return execution_zh
    shared = 0
    for a, b in zip(execution_zh, source_zh):
        if a != b:
            break
        shared += 1
    if shared >= 2 and len(source_zh) > shared:
        return f"{execution_zh} · {source_zh[shared:]}"
    return f"{execution_zh} · {source_zh}"


def _shadow_line_distance_clause(trade: Any) -> str:
    """现价相对影子退出线的偏离子句 — 回答「离触发还有多远/已跌破多深」.

    隐含现价 = entry × (1 + 浮盈亏), 与退出线同一 entry 复权帧 (浮盈亏与
    退出线同源 `_evaluate_shadow_path`), 偏离口径一致; 任一输入缺失/非有限/
    非正 → 子句省略 (fail-open, 与浮盈亏同纪律), 绝不编造.
    """
    line = getattr(trade, "shadow_exit_line", None)
    entry = getattr(trade, "raw_entry_price", None)
    pnl = getattr(trade, "shadow_unrealized_pct", None)
    if line is None or entry is None or pnl is None:
        return ""
    if not (
        math.isfinite(line) and math.isfinite(entry) and math.isfinite(pnl)
    ) or line <= 0 or entry <= 0:
        return ""
    dist = entry * (1.0 + pnl) / line - 1.0
    if not math.isfinite(dist):
        return ""
    if dist < 0:
        return f"（现价低 {abs(dist):.1%}）"
    return f"（现价高 {dist:.1%}）"


def _debug_action_item_line(item: ActionItem, label: str, as_of: date) -> str:
    """诊断行: 代码+名称 + 持仓状态 (浮盈亏/持有天数) + 中文含义 + 执行状态.

    仍在持有的 item (pending_exit/maximum_holding_session/延迟退出) 携带
    浮盈亏与入场日; 结算日期可得时具体日期替换抽象「强制退出日」;
    execution/source 状态经 _state_zh 去重, 不重复堆砌.
    """
    reason_zh = _DEBUG_REASON_ZH.get(item.reason, item.reason)
    settle = _settle_date_zh(getattr(item, "target_exit_date", None))
    if item.reason == "entry_planned" and item.planned_entry_date is not None:
        d = item.planned_entry_date
        reason_zh = f"新计划已登记，等待 {d.month}/{d.day}（周{_weekday_zh(d)}）开盘成交"
    elif item.reason == "pending_exit" and settle:
        reason_zh = f"已标记退出，等待 {settle}强制结算"
    elif item.reason == "maximum_holding_session" and settle:
        reason_zh = f"持有期届满，{settle}开盘退出"
    holding = _pnl_holding_clause(
        getattr(item, "entry_date", None), getattr(item, "unrealized_pct", None), as_of
    )
    holding_prefix = f"{holding} · " if holding else ""
    execution_zh = _DEBUG_EXECUTION_ZH.get(item.execution_label, item.execution_label)
    source_zh = _DEBUG_SOURCE_ZH.get(item.source_label, item.source_label)
    return (
        f"{label}  {holding_prefix}{reason_zh}；{_state_zh(execution_zh, source_zh)}"
    )


def _debug_shadow_line(trade: Any, label: str, as_of: date) -> str:
    """影子退出诊断行: 代码+名称 + 浮盈亏/持有天数 + 退出线数值 + 现价距离
    + 中文信号含义."""
    line = (
        f"{trade.shadow_exit_line:.2f}"
        if trade.shadow_exit_line is not None
        else "—"
    )
    would_exit = bool(trade.shadow_would_exit_next_open)
    decision_zh = "次日开盘退出" if would_exit else "继续持有"
    reason_text = str(trade.shadow_reason)
    reason_zh = _DEBUG_REASON_ZH.get(reason_text, reason_text)
    distance = _shadow_line_distance_clause(trade)
    holding = _pnl_holding_clause(
        getattr(trade, "entry_date", None),
        getattr(trade, "shadow_unrealized_pct", None),
        as_of,
    )
    holding_prefix = f"{holding} · " if holding else ""
    return (
        f"{label}  {holding_prefix}影子退出线 {line}{distance} · "
        f"影子信号：{decision_zh}（{reason_zh}）"
    )


# 股票标签列的对齐宽度 (显示宽): "600487 亨通光电"=15, 4 字名极限=15, 取 16 留 1 空格余量.
_LABEL_WIDTH = 16


def render_no_signal(filled_count: int = 0) -> str:
    """无新信号结论; 若当日已执行昨日计划 (填仓), 如实披露避免误导."""
    from colorama import Fore, Style

    if filled_count:
        head = f"结论：ℹ️ 系统健康，今日无新信号（已执行 {filled_count} 笔昨日计划）"
    else:
        head = "结论：ℹ️ 系统健康，今日无信号"
    return (
        f"{Fore.GREEN}{head}{Style.RESET_ALL}\n"
        "影响：无新的次日买入计划；已有持仓生命周期仍正常处理"
    )


def render_degraded_only(count: int | None = None) -> str:
    """有候选被拦截但无一可计划的结论.

    措辞覆盖全部拦截原因 (强度门禁/regime 闸/数据过期/残缺降级) — 此前统称
    "残缺 setup", 把强度不足被挡的正常候选误标为数据残缺 (处置路径完全不同).
    """
    from colorama import Fore, Style

    suffix = f"（{count} 只）" if count is not None else ""
    return (
        f"{Fore.YELLOW}结论：ℹ️ 今日有候选被拦截{suffix}，未生成可交易计划{Style.RESET_ALL}\n"
        "影响：被拦截候选不进入 BUY 计划；拦截原因见下方「不可计划候选」区"
    )


def render_run_block(reasons: tuple[str, ...]) -> str:
    """运行级护栏阻断结论 (service 层: 回撤熔断/日历不可用等).

    与 render_readiness_block 区分: 这类阻断与就绪清单无关, 不给"重跑 --auto"
    的误导性建议; 影响句对日历类阻断同样成立 (不承诺退出已正常结算).
    """
    from colorama import Fore, Style

    reasons_text = "；".join(_block_reason_zh(code) for code in reasons) or "未知数据护栏"
    return "\n".join(
        [
            f"{Fore.RED}结论：⛔ 运行护栏阻断新计划{Style.RESET_ALL}",
            f"原因：{reasons_text}",
            "影响：今日无新计划；持仓/成交/估值明细见下方分区",
        ]
    )


def render_readiness_block(
    reason: str | None = None,
    *,
    verbose: bool = False,
    attempt_reasons: tuple[str, ...] = (),
) -> str:
    from colorama import Fore, Style

    detail = _block_reason_zh(reason, verbose=verbose)
    lines = [
        f"{Fore.RED}结论：⛔ 数据护栏阻断新计划{Style.RESET_ALL}",
        f"原因：{detail}",
        "影响：新候选无法进入计划，但已有持仓的估值和退出仍正常执行",
    ]
    if attempt_reasons:
        # 就绪清单缺失时, 上一次 --auto 留下的 attempt 记录了发布失败的真实原因.
        # 仅提示"重跑 --auto"在系统性失败时无解, 必须让 operator 看到根因.
        lines.append(
            f"诊断：最近一次 --auto 发布就绪清单失败（{'; '.join(attempt_reasons)}），请先排查该原因再重跑"
        )
    lines.append(
        "建议：收盘后运行 uv run python src/main.py --auto 刷新缓存和就绪清单，再运行 --daily-action 获取次日信号"
    )
    return "\n".join(lines)


class _ScannerCompatibilityState:
    """In-memory seam for reusing legacy detection without legacy state I/O."""

    def __init__(self) -> None:
        self.last_action_stale_reason = ""
        self.last_action_trade_date = ""
        self.last_action_regime = "normal"
        self.last_blocked_candidates: list[DailyAction] = []
        self.last_scanner_blocks: list[BlockedCandidate] = []
        self.last_portfolio_exposure = 0.0
        self.state = type("ScannerPortfolio", (), {"open_exposure": 0.0})()

    def close_matured(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    def drawdown_action(self) -> str:
        return "normal"

    def open_positions_detail(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    def record_skip(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def record_open_gap_shadow(self, *_args: Any, **_kwargs: Any) -> dict[str, int]:
        # 生产扫描路径是 v2: 计划台账在 paper_trading_v2 (本 stub 无 legacy
        # 状态 I/O), 影子记录由夜刷 shadow_record 步从 v2 台账回填 (R199) —
        # no-op 让 R196 advisory 在本路径诚实静默, legacy-persistence 路径
        # (真实 PaperTracker) 保持活跃。
        return {}


def _price_frame_is_fresh(prices: pd.DataFrame, signal_date: str) -> bool:
    """Require an exact terminal bar for the authoritative signal session."""
    return bool(
        len(prices)
        and _compact_trade_date(prices.iloc[-1].get("date", "")) == signal_date
    )


def run_daily_action_v2(
    service: Any,
    scan: DailyActionScan,
    manifest: Any = None,
    *,
    verified_snapshot: VerifiedDailyActionSnapshot | None = None,
) -> DailyActionV2Run:
    """Route pure scanner output through the auditable v2 lifecycle service."""
    context = service.advance_lifecycle(scan.signal_date)
    return complete_daily_action_v2(
        service,
        context,
        scan,
        manifest=manifest,
        verified_snapshot=verified_snapshot,
    )


def _build_plan_details(
    service: Any,
    scan: DailyActionScan,
    plans: tuple[ActionItem, ...],
) -> tuple[PlanDetail, ...]:
    """把展示用 PlanDetail 接到已持久化的计划上 (按 ticker join scan.candidates).

    退出日用 service.calendar 的 nth_holding_session 计算 — 与 _evaluate_open_positions
    的真实退出结算同一口径 (entry = 第 1 个持有交易日, 第 N 个持有交易日到期).
    日历覆盖不足时 expected_exit_date=None, 渲染降级为"第 N 个持有交易日到期".
    """
    candidates_by_ticker = {candidate.ticker: candidate for candidate in scan.candidates}
    details: list[PlanDetail] = []
    for plan in plans:
        candidate = candidates_by_ticker.get(plan.ticker)
        if candidate is None:
            continue
        horizon = SETUP_HOLDING_SESSIONS.get(candidate.setup)
        if horizon is None:
            continue  # 无持有期契约的 setup 不给详情 (不臆造退出日)
        exit_date: date | None = None
        if plan.planned_entry_date is not None:
            try:
                exit_date = service.calendar.nth_holding_session(
                    plan.planned_entry_date, horizon
                )
            except (TypeError, ValueError):
                exit_date = None
        details.append(
            PlanDetail(
                ticker=plan.ticker,
                setup=candidate.setup,
                horizon=horizon,
                trigger_strength=float(candidate.trigger_strength),
                expected_exit_date=exit_date,
                distribution=get_known_distribution(candidate.setup, horizon),
                metadata=dict(candidate.metadata or {}),
            )
        )
    return tuple(details)


def complete_daily_action_v2(
    service: Any,
    context: Any,
    scan: DailyActionScan,
    manifest: Any = None,
    *,
    verified_snapshot: VerifiedDailyActionSnapshot | None = None,
    new_entry_block: str | None = None,
    shadow_prices: Any | None = None,
    gap_shadow_journal_dir: Path | str | None = None,
    gap_shadow_pack_dir: Path | str | None = None,
    signal_coverage: Any | None = None,
) -> DailyActionV2Run:
    """Build the v2 display view after lifecycle has already advanced."""
    if not all(isinstance(candidate, PlanCandidate) for candidate in scan.candidates):
        raise TypeError("DailyActionScan candidates must be PlanCandidate instances")
    service_run = service.complete_run(
        context,
        snapshot=verified_snapshot,
        candidates=scan.candidates,
        new_entry_block=new_entry_block,
        manifest=manifest,
        shadow_prices=shadow_prices,
    )
    # Idempotent reruns still display the one persisted plan for this signal date.
    displayed_tickers = {candidate.ticker for candidate in scan.candidates}
    session_plans = [
        plan
        for plan in service.repository.planned_trades()
        if plan.signal_date == scan.signal_date
    ]
    persisted = tuple(
        ActionItem(
            plan.trade_id,
            plan.ticker,
            "entry_planned",
            "pending",
            "pending",
            planned_entry_date=plan.planned_entry_date,
            planned_weight=plan.planned_weight,
        )
        for plan in session_plans
        if plan.ticker in displayed_tickers
    )
    # 渲染对账 join 第四态 (2026-08-20 事件): 本信号日台账已有、本次扫描未再
    # 检出的计划 — 此前被 displayed_tickers 过滤静默吞掉, 操作员视图与台账
    # 各说各话. 真相只陈述, 不因某次运行"没看见"而消失.
    undetected = tuple(
        PendingPlanRef(
            ticker=plan.ticker,
            planned_entry_date=plan.planned_entry_date,
            planned_weight=plan.planned_weight,
            created_at=service.repository.event_occurred_at(
                plan.trade_id, "PLAN_CREATED"
            ),
        )
        for plan in session_plans
        if plan.ticker not in displayed_tickers
    )
    # gap 影子日度可见性装配 (R200 Op1; R199 留后续收口): R198 行只接在 v1
    # 渲染器上, 生产 --daily-action 走 v2 渲染, 操作员视图影子事实不可见。
    # canonical sidecar 位置 = legacy journal 目录 (双源记录唯一落点, 与
    # gap_shadow_record/pack CLI 缺省同源); v2 无进程内记录 (夜刷 record 步
    # 回填) → 无「本轮新增」子句。fail-open: 缺失/损坏 → None, 绝不阻断装配。
    journal_dir = gap_shadow_journal_dir
    if journal_dir is None:
        from src.screening.offensive.paper_tracker import _DEFAULT_JOURNAL_DIR

        journal_dir = _DEFAULT_JOURNAL_DIR
    # R208: pack 目录缺省即 canonical (生产零接线缝), 测试经 _patch_pack_dir
    # 隔离 (R201 Op2 渲染测试禁读宿主真实报告家族纪律)。
    pack_dir = (
        _GAP_SHADOW_PACK_REPORTS_DIR if gap_shadow_pack_dir is None else gap_shadow_pack_dir
    )
    return DailyActionV2Run(
        service_run,
        persisted,
        service_run.open_positions,
        scan.blocked_candidates,
        scan.reference_prices,
        plan_details=_build_plan_details(service, scan, persisted),
        funnel=scan.funnel,
        capacity_skipped=getattr(service_run, "capacity_skipped", ()),
        regime=scan.regime,
        undetected_pending_plans=undetected,
        gap_shadow_line=_gap_shadow_line_parts(journal_dir, pack_dir=pack_dir),
        pending_exit_releases=getattr(
            service_run, "pending_exit_releases", ()
        ),
        signal_coverage=signal_coverage,
    )


# 先验漂移披露阈值 (R109 Op1): |ΔE| < 0.25pp 且 |Δ胜率| < 1.0pp 视为噪声级
# (n_boot 种子抖动量级, recheck ±1pp 哨点带的 1/4), 不出行避免常驻噪声;
# 任一超阈值才披露。数值本身不进任何决策路径。
_PRIOR_DRIFT_MIN_ER_PP = 0.25
_PRIOR_DRIFT_MIN_WR_PP = 1.0
_PRIOR_DRIFT_REPORTS_DIR = Path("data/reports")
# 夜刷 exit_anatomy 报告目录默认值 (R181 Op1): 止损当期方向读数的读取面。
# 测试经 monkeypatch 隔离 (R120b 家族: 渲染测试不得读宿主真实报告)。
_EXIT_ANATOMY_REPORTS_DIR = Path("data/reports")
_RUN_CONDITIONING_REPORTS_DIR = Path("data/reports")
# 夜刷 cross-era 时代外验报告目录默认值 (R184 Op1): 重入锚时代外验读数的
# 读取面。测试经 monkeypatch 隔离 (R120b 家族: 渲染测试不得读宿主真实报告)。
_CROSS_ERA_REPORTS_DIR = Path("data/reports")

# 证据新鲜度告警阈值 (R115 Op2): 正常节律 = 分解报告每晚刷新覆盖前一交易日,
# --daily-action (~15:05, 夜刷之前) 距最新报告 ≤1 个交易日; ≥2 = 至少一夜
# 未刷新。自然日兜底 4 天 = 周末 + 1 假日冗余 (交易日历不可用时保守降级)。
_FRESHNESS_STALE_SESSIONS = 2
_FRESHNESS_STALE_DAYS_FALLBACK = 4
_COURT_REFRESH_STATUS_PATH = Path("data/reports/court_refresh_status.json")
# 宇宙对齐 canonical summary (R118 Op1): 夜刷链 build 成功后单写者落盘,
# 本模块 _render_universe_alignment_line 消费 (形状守卫 fail-open)。
_ALIGNMENT_SUMMARY_PATH = Path("data/reports/realized_vs_court_alignment.json")
# court 表构建 manifest (R207 Op1): 生产者 = btst_court_build.py (built_at
# 字段, 实测落 'YYYY-MM-DD' 横线形态) — 对账行新鲜度交叉核对的数据源。
_COURT_TABLE_MANIFEST_PATH = Path(
    "data/research/btst_court/event_tables/manifest_v1.json"
)
_DATE_8_RE = re.compile(r"[0-9]{8}")
# gap 影子配对读数报告目录 (R201 Op1): 夜刷 shadow_pack 单写者落盘
# (gap_shadow_pack_YYYYMMDD.json), 本模块 _gap_shadow_reading_line 消费。
# 测试经 monkeypatch 隔离 (R120b 家族: 渲染测试不得读宿主真实报告)。
_GAP_SHADOW_PACK_REPORTS_DIR = Path("data/reports")


def _latest_gap_shadow_pack(
    reports_dir: str | Path | None = None,
) -> tuple[Path, dict[str, Any]] | None:
    """最新 gap_shadow_pack 报告冷读 (R201 Op1; fail-open 家族纪律).

    文件名日期段 (8 位) 为新鲜度序, 非 dated 同形文件忽略 (R151 先例);
    无可用报告/读取或解析失败 → None, 绝不猜测。
    """
    base = (
        Path(reports_dir) if reports_dir is not None else _GAP_SHADOW_PACK_REPORTS_DIR
    )
    try:
        candidates: list[tuple[str, Path]] = []
        for path in base.glob("gap_shadow_pack_*.json"):
            match = re.fullmatch(r"gap_shadow_pack_([0-9]{8})\.json", path.name)
            if match is None:
                continue  # 非 dated 同形文件 (草稿/手工产物) 不当最新
            candidates.append((match.group(1), path))
        if not candidates:
            return None
        _date_str, path = max(candidates, key=lambda item: item[0])
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # 读取/解码/解析失败按无报告处理 (fail-open)
        return None
    if not isinstance(payload, dict):
        return None
    return path, payload


def _gap_shadow_reading_line(
    reports_dir: str | Path | None = None,
) -> str | None:
    """影子配对读数行 (R201 Op1; 纯披露 宪法 #2, fail-open 家族纪律).

    夜刷 gap_shadow_pack 报告是装配单一事实源 — 本行只转发读数 (罚分/skip/
    keep 的 n·E 与判定纪律), 绝不重算第二套。数值子句逐字段形状守卫: 非有限/
    缺失 → 对应子句省略不虚构 (R119 守卫家族); 报告缺失/损坏 → None 整行
    省略, 绝不让披露行阻断渲染。
    """
    found = _latest_gap_shadow_pack(reports_dir)
    if found is None:
        return None
    _path, payload = found
    parts: list[str] = []
    penalty = payload.get("penalty_keep_minus_skip")
    if _is_finite_number(penalty):
        parts.append(f"罚分 {penalty:+.2%}")
    for label in ("skip", "keep"):
        bucket = payload.get(label)
        if not isinstance(bucket, dict):
            continue
        n = bucket.get("n")
        n_text = f"n={n}" if isinstance(n, int) and not isinstance(n, bool) else "n=—"
        mean = bucket.get("mean")
        mean_text = f"E {mean:+.2%}" if _is_finite_number(mean) else ""
        parts.append(f"{label} {n_text}" + (f" {mean_text}" if mean_text else ""))
    if not parts:
        return None  # 无任何可用数值读数, 空壳行不冒充披露
    window = payload.get("window")
    if isinstance(window, dict):
        start, end = window.get("start"), window.get("end")
        if (
            isinstance(start, str)
            and _DATE_8_RE.fullmatch(start) is not None
            and isinstance(end, str)
            and _DATE_8_RE.fullmatch(end) is not None
        ):
            parts.append(f"窗 {start}→{end}")
    verdict = payload.get("verdict_hint")
    if isinstance(verdict, str) and verdict.strip():
        parts.append(verdict)
    return "gap 影子读数: " + " · ".join(parts)


def _render_prior_drift_line(
    reports_dir: str | Path | None = None,
    today: date | None = None,
) -> str | None:
    """先验漂移披露行 (R109 Op1): 冻结先验 vs 最新 court 证据的日度可见性。

    R98 漂移包定性先验 vs court 重建「相对高估 ~37x」(er_delta 0.55pp), 但
    recheck 哨点 ±1pp 绝对带对该量级结构性静默 — 漂移此前只能靠手工跑决策
    包发现。本行把最新 winrate_payoff_decomposition 报告 (R84 钩子随 court
    build 每夜刷新) 的 production_aligned/t10/ALL 行与 BTST_BREAKOUT_T10
    冻结先验并置披露, 先验是什么与证据现在说什么同屏。

    fail-open 家族纪律 (镜像 R85 触发器行/R87 翻转行/R92 gap 行): 报告缺失/
    损坏/结构不符 → 整行省略 (只取**最新**一份, 不回退旧报告 — 损坏时以
    行缺席示警, 不以陈旧数字冒充当前证据); 未达材料阈值 → 省略 (无噪声)。
    报告读取走 gap_disclosure.latest_decomposition_report 单一实现
    (R109 Op2: 文件名日期段形状守卫, 同前缀杂文件不可劫持)。
    本行是披露不是行为改变 — 先验不进仓位链 (known_distributions 头注),
    本行不进入任何计划/评分/仓位/退出决策路径。
    """
    try:
        base = Path(reports_dir) if reports_dir is not None else _PRIOR_DRIFT_REPORTS_DIR
        from src.screening.offensive.gap_disclosure import latest_decomposition_report

        found = latest_decomposition_report(base)
        if found is None:
            # R140 Op3 (R137 开放项②): 未来日期毒文件占据目录时 typed 告警
            # 显形 (哪一行证据被谁挡住必须可见); 其余 None 形态 (目录缺失/
            # 纯损坏) 维持行缺席逐字节不变。
            return _poisoned_line("先验漂移披露", base, today)
        report_path, payload = found
        rows = payload["universes"]["production_aligned"]["horizons"]["t10"]
        row = next(item for item in rows if item.get("group") == "ALL")
        dist = get_known_distribution("btst_breakout", 10)
        if dist is None:
            return None
        evidence_er_pp = float(row["expectancy"]) * 100
        evidence_wr_pp = float(row["winrate"]) * 100
        er_delta_pp = abs(dist.expected_return * 100 - evidence_er_pp)
        wr_delta_pp = abs(dist.winrate * 100 - evidence_wr_pp)
        if er_delta_pp < _PRIOR_DRIFT_MIN_ER_PP and wr_delta_pp < _PRIOR_DRIFT_MIN_WR_PP:
            return None
        report_date = report_path.stem.rsplit("_", 1)[-1]
        # R141 Op3: 构建日与覆盖末端分开披露 — payload.court_window 缺失
        # (旧报告) 回退现行格式, 不虚构覆盖。
        court_window = (
            payload.get("court_window")
            if isinstance(payload.get("court_window"), dict)
            else None
        )
        window_end = court_window.get("end") if court_window else None
        evidence_span = (
            f"{report_date} 构建 · 覆盖至 {window_end}"
            if isinstance(window_end, str) and window_end
            else report_date
        )
        ci_low = row.get("cluster_ci_low_90")
        ci_text = (
            f"（CI90 下界 {ci_low:+.1%}）"
            if isinstance(ci_low, (int, float)) and math.isfinite(float(ci_low))
            else ""
        )
        return (
            f"先验漂移披露：BTST T+10 先验 期望 {dist.expected_return:+.2%}/"
            f"胜率 {dist.winrate:.1%} vs 最新 court 生产对齐（{evidence_span}，"
            f"n={row.get('n')}）期望 {evidence_er_pp / 100:+.2%}/"
            f"胜率 {evidence_wr_pp:.1f}%{ci_text} · 偏离 E {er_delta_pp:.2f}pp/"
            f"胜率 {wr_delta_pp:.1f}pp — 重校准属 owner 决策（R98 决策包），"
            f"本行仅披露不改变决策"
        )
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def _render_trailing_window_line(
    reports_dir: str | Path | None = None,
) -> str | None:
    """近期窗条件化披露行 (R149 Op3): 尾 N 信号日三读数的日度可见性。

    R149 Op1 实证全窗聚合可方向性误导 (全期 E≈0 完全由旧窗拖累, 尾 20 信号日
    可为全样本最强窗) — 先验漂移行 (全窗 vs 先验) 会把「证据低于先验」读进
    日报, 而近期窗恰在先验之上。本行消费最新分解报告同一载荷的 trailing_window
    (R149 Op1 additive 键, scripts 侧 trailing_window 纯函数单一实现的产物;
    本行零重算 — 报告与日报两面数字漂移在构造上不可能), 以 R149 Op2 方向中性
    措辞把池化/强度梯度/半窗并置 (单一读数不冒充方向结论, 判读 = 多视图合取
    属 owner)。

    fail-open 家族纪律 (镜像先验漂移行 R109/对齐行 R118): 报告缺失/损坏/
    trailing_window 键缺失/非 dict/available 非 True → 整行省略 (目录被未来
    日期毒文件占据时, 先验漂移行同款 _poisoned_line 已显形告警, 本行不重复);
    池化 E/胜率非有限 → 整行省略 (行主体缺失不以残行冒充); 其余子句 (CI90/
    delta/梯度/半窗) 非有限或缺失 → 对应子句省略不虚构 (R119 数值守卫家族)。
    R151 Op1: 全窗对照子句为双数形态「全窗 E → 近期差 (方向词)」镜像报告面,
    全窗 E 缺失/非有限时降级为「较全窗差」仅差值形态 (无全窗数值不虚构)。
    本行是披露不是行为改变 — 不进入任何计划/评分/仓位/退出决策路径。
    """
    try:
        base = Path(reports_dir) if reports_dir is not None else _PRIOR_DRIFT_REPORTS_DIR
        from src.screening.offensive.gap_disclosure import latest_decomposition_report

        found = latest_decomposition_report(base)
        if found is None:
            return None
        _report_path, payload = found
        universes = payload.get("universes")
        aligned = (
            universes.get("production_aligned")
            if isinstance(universes, dict)
            else None
        )
        tw = aligned.get("trailing_window") if isinstance(aligned, dict) else None
        if not isinstance(tw, dict) or tw.get("available") is not True:
            return None
        pooled = tw.get("pooled")
        pooled = pooled if isinstance(pooled, dict) else {}
        expectancy = pooled.get("expectancy")
        winrate = pooled.get("winrate")
        if not _is_finite_number(expectancy) or not _is_finite_number(winrate):
            return None
        n = pooled.get("n")
        n_text = f"n={n}" if isinstance(n, int) and not isinstance(n, bool) else "n=—"
        days = tw.get("observed_days")
        days_text = (
            f"尾 {days} 信号日"
            if isinstance(days, int) and not isinstance(days, bool)
            else "近期窗"
        )
        # R151 Op2: span 形状守卫 — first_day/last_day 与本行其余单元格 (n/days/
        # CI/E/半窗) 同防线, 8 位数字串 (同模块 _DATE_8_RE 单一实现) 才渲染;
        # 畸形 → span 省略不虚构 (修复前 int 123/dict 裸 f-string 垃圾渲染直达
        # 操作员日报, R119 P1 家族)。
        first_day = tw.get("first_day")
        last_day = tw.get("last_day")
        span_ok = (
            isinstance(first_day, str)
            and _DATE_8_RE.fullmatch(first_day) is not None
            and isinstance(last_day, str)
            and _DATE_8_RE.fullmatch(last_day) is not None
        )
        span_text = f"{first_day}..{last_day}，" if span_ok else ""
        ci_low = pooled.get("cluster_ci_low_90")
        ci_text = f"（CI90 下界 {ci_low:+.2%}）" if _is_finite_number(ci_low) else ""
        parts = [
            f"近期窗判读：{days_text}（{span_text}{n_text}）"
            f"期望 {expectancy:+.2%}/胜率 {winrate:.1%}{ci_text}"
        ]
        # R151 Op1: 全窗对照双数形态 (镜像报告面 render_md 同节) — 修复前 delta
        # (近期−全窗差值) 被渲染在「全窗对照」标签下, 读者把差值误读为全窗期望,
        # 与紧邻先验漂移行同报自相矛盾 (20260908 日报实锤)。全窗 E 直取 payload
        # full_window_expectancy (零重算), 缺失/非有限时降级为仅差值形态不虚构
        # (R119 数值守卫家族); delta 非有限则整个子句省略。
        full_e = tw.get("full_window_expectancy")
        delta = tw.get("delta_vs_full")
        if _is_finite_number(delta):
            direction = (
                "近期更强" if delta > 0 else ("近期更弱" if delta < 0 else "持平")
            )
            if _is_finite_number(full_e):
                parts.append(
                    f"全窗 E {full_e:+.2%} → 近期差 {delta:+.2%}（{direction}）"
                )
            else:
                parts.append(f"较全窗差 {delta:+.2%}（{direction}）")
        gradient = tw.get("gradient_monotone_up")
        if isinstance(gradient, bool):
            parts.append(f"强度梯度单调非降: {'是' if gradient else '否'}")
        halves = tw.get("split_half")
        if isinstance(halves, dict):
            sign = halves.get("sign_consistent")
            if isinstance(sign, bool):
                early = halves.get("early")
                late = halves.get("late")
                e_early = early.get("expectancy") if isinstance(early, dict) else None
                e_late = late.get("expectancy") if isinstance(late, dict) else None
                halves_e = (
                    f"早 {e_early:+.2%}/晚 {e_late:+.2%} "
                    if _is_finite_number(e_early) and _is_finite_number(e_late)
                    else ""
                )
                parts.append(f"半窗: {halves_e}{'符号一致' if sign else '符号翻转'}")
        return (
            " · ".join(parts)
            + " — 判读属 owner 多视图合取，仅披露不改变决策（宪法 #2）"
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _is_finite_number(value: object) -> bool:
    """有限数值 (bool 是 int 子类显式排除; NaN/inf 是 float 合法值同样排除)。

    R119 Op1: 对齐行数值子句的单一守卫 — 修复前字符串 expectancy_pct 经
    ``f"{e:+.2f}"`` ValueError 裸逃逸炸掉整个 --daily-action 渲染 (PoC 实锤,
    R115 Op1 P1 fail-open 家族纪律的同族违例)。
    """
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


# ---------- 项 5 止损启用条件读数行 (R157 Op1) ----------

# 项 5 参考线 (2026-08-22 8 项清单登记): 组合回撤近 -15% 是止损启用判定的
# 两个输入之一 — 与 risk_framework.drawdown_action 的 -15% 降仓线同源
# (paper_tracker.drawdown_action: <=-0.15 decrease / <=-0.20 liquidate)。
_STOP_READINESS_DRAWDOWN_REF = -0.15
_STOP_READINESS_ANCHOR_STALE_DAYS = 5  # regime 锚点滞后阈值 (自然日; 覆盖一个周末+假日)


def _crisis_streak(
    regimes_by_date: Mapping[str, str], as_of: date
) -> tuple[int, date | None]:
    """连续 crisis 天数: 从 <= as_of 的最新有标签日向前回溯, 首个非 crisis
    标签即停。键非 YYYYMMDD 或解析失败的行跳过 (毒化键不参与计数, R150
    教训); 无可用标签返回 (0, None)。

    语义边界 (R157 Op2 成文): 连续 = 标签序列内连续 — regime 史缺日 (管道
    漏写/源数据洞) 与节假日不可区分, 跨洞连续性不可本地检测, 缺口风险由
    regime 管道面覆盖; 触发器账本的『未知不延长连亮』依赖逐刷新快照记录,
    本读数无逐日快照不可比照, 不声称同语义。只计 crisis 是项 5 注册原文
    (crisis-specific) 的忠实实现: risk_off 不计入是登记语义不扩面, 非遗漏。
    """
    labeled: list[tuple[date, str]] = []
    for key, label in regimes_by_date.items():
        try:
            day = datetime.strptime(str(key), "%Y%m%d").date()
        except (TypeError, ValueError):
            continue
        if day <= as_of:
            labeled.append((day, str(label)))
    if not labeled:
        return 0, None
    labeled.sort()
    streak = 0
    for _day, label in reversed(labeled):
        if label != "crisis":
            break
        streak += 1
    return streak, labeled[-1][0]


_REENTRY_EVIDENCE_AS_OF = "2026-09-10"


def _render_reentry_proximity_line(
    run: Any,
    regimes_by_date: Mapping[str, str] | None = None,
    run_conditioning_reports_dir: str | Path | None = None,
    cross_era_reports_dir: str | Path | None = None,
) -> str | None:
    """重入邻近度披露行 (R176 Op1): d1 信号日的 blip/run 形态区分。

    R168 决定性对比 (d1_blip +1.77%/胜率 53.7% vs d1_run −5.74%/30.8%,
    配对聚类差 CI90 [+2.49%,+11.94%] 清晰越零) 与 R166 邻近度轴 (d1
    E=−1.43%, 占生产对齐池 49%) 此前只存在于夜刷诊断报告 — regime gate
    只拦阻断日自身, 危机后首个 normal 信号日的 BUY 视图与平常逐字节相同,
    而 crisis↔normal 翻转期 (2026-09) 重入决策迫近。会话算术 =
    regime_session_geometry.run_geometry 单一实现 (与邻近度/连跑诊断工具
    同源 — 操作员看到的形态即证据轴的形态)。

    形态边界预注册 2026-09-11: 只披露 dist==1 (决定性对比所在轴); d2+ 不
    披露 (R168: d2_run 已恢复 +1.87%, 无决定性结构)。

    R182 Op1 当期读数子句: R176 原设计行内只渲染注册证据静态值 + 夜刷
    报告指针, 与 R181 项 5 止损方向当期化建立的原则不对称 (判定时刻判定
    输入应行内可见) — 现夜刷报告在场且形状合法时行内渲染当期读数
    (t10 净口径, 报告日期自暴露), 注册证据压缩为锚 (轴边界预注册日期);
    报告缺失/损坏/未来日期/形状不符 → 回退注册证据静态行 (注册对比仍是
    有效证据, 只是 dated — 不以读数缺席抹掉已注册发现)。

    R184 Op1 时代外验子句: R183 Op1 把 regime_run_cross_era_validation
    接入夜刷链后, R168 d1 边界的时代外验证据 (R178 跨时代装配) 当前侧
    每夜保鲜, 但 verdict/点罚分仍只活在磁盘报告 — 现夜刷报告在场且形状
    合法时行尾追加时代外验子句 (verdict 机械陈述原样透传 + 当前/早期点
    罚分, 判定输入当期化第三 armed 决策点); 报告缺席/损坏/形状不符 →
    子句静默省略, 行其余部分逐字节不变 (fail-open 接线家族纪律)。四分支
    (live×2/静态×2) 统一追加 — 时代外验是同一决策点的独立证据面, 不随
    当期读数子句在缺而缺席。

    纯披露 (宪法 #2): 本行不进入任何计划/评分/仓位/退出决策路径; 任何
    重入条件收紧 = 策略行为变化 = owner 决策 + 新证据世代。fail-open
    家族纪律 (R85/R109/R115/R149/R157 同族): regime 史缺失/为空/trade_date
    非 date 形态 → 整行省略; 非 d1 形态 (blocked/d2+/no_prior/unknown) →
    整行省略; 任意输入畸形 → typed-exception → 整行省略。测试可注入
    regimes_by_date 与 run_conditioning_reports_dir (R10: slot 内无 data/
    工件, 注入保证自足); None 时生产路径经 _load_regime_history()/
    _RUN_CONDITIONING_REPORTS_DIR 读取。
    """
    try:
        # 门权威抑制 (R177 Op2, P-j 设计缺口收口): gate 视角说今日阻断 (crisis/
        # risk_off) 时, 报告已有 Regime ⚠行 — 历史分类与快照 regime 分歧 (史缺失/
        # 陈旧) 下重入建议是矛盾噪声, 整行省略。只作用披露行 (宪法 #2)。
        if getattr(run, "regime", None) in _REGIME_GATE_BLOCK_REGIMES:
            return None
        from src.screening.offensive.regime_session_geometry import run_geometry

        history = (
            _load_regime_history() if regimes_by_date is None else regimes_by_date
        )
        as_of = getattr(getattr(run, "service_run", None), "trade_date", None)
        if (
            not isinstance(history, Mapping)
            or not history
            or not isinstance(as_of, date)
        ):
            return None
        labels = {str(key): str(value) for key, value in history.items()}
        form, dist, run_len, run_labels = run_geometry(
            as_of.strftime("%Y%m%d"), sorted(labels), labels
        )
        if form != "normal" or dist != 1:
            return None
        from src.screening.offensive.gap_disclosure import (
            cross_era_verdict_clause,
            latest_cross_era_report,
            latest_run_conditioning_report,
            reentry_readings_clause,
            report_filename_date,
        )

        live_clause: str | None = None
        found = latest_run_conditioning_report(
            Path(run_conditioning_reports_dir)
            if run_conditioning_reports_dir is not None
            else _RUN_CONDITIONING_REPORTS_DIR
        )
        if found is not None:
            report_path, payload = found
            live_clause = reentry_readings_clause(
                payload, report_filename_date(report_path) or ""
            )
        cross_clause: str | None = None
        cross_found = latest_cross_era_report(
            Path(cross_era_reports_dir)
            if cross_era_reports_dir is not None
            else _CROSS_ERA_REPORTS_DIR
        )
        if cross_found is not None:
            cross_path, cross_payload = cross_found
            cross_clause = cross_era_verdict_clause(
                cross_payload, report_filename_date(cross_path) or ""
            )
        cross_suffix = f" — {cross_clause}" if cross_clause else ""
        if live_clause is not None:
            registered = "注册证据 R168（轴边界预注册 2026-09-10）："
            if run_len >= 2:
                parts: list[str] = []
                ordered = list(run_labels)
                i = 0
                while i < len(ordered):
                    j = i
                    while j < len(ordered) and ordered[j] == ordered[i]:
                        j += 1
                    n = j - i
                    parts.append(ordered[i] if n == 1 else f"{ordered[i]}×{n}")
                    i = j
                stretch = "/".join(parts)
                return (
                    f"重入邻近度：d1_run 形态（距上一阻断日 1 个会话；前导连跑 "
                    f"{run_len} 日：{stretch}）— {live_clause} — {registered}"
                    f"同对比当时已决定性{cross_suffix}。纯披露不判定（宪法 #2）"
                )
            return (
                f"重入邻近度：d1_blip 形态（距上一阻断日 1 个会话；前导阻断 1 日）"
                f"— {live_clause} — {registered}d1_run 同对比中反为深负"
                f"{cross_suffix}。纯披露不判定（宪法 #2）"
            )
        evidence = (
            f"注册证据（R168，截至 {_REENTRY_EVIDENCE_AS_OF}）；当期数字见夜刷 "
            "regime_blocked_run_conditioning 报告"
        )
        if run_len >= 2:
            parts: list[str] = []
            ordered = list(run_labels)
            i = 0
            while i < len(ordered):
                j = i
                while j < len(ordered) and ordered[j] == ordered[i]:
                    j += 1
                n = j - i
                parts.append(ordered[i] if n == 1 else f"{ordered[i]}×{n}")
                i = j
            stretch = "/".join(parts)
            return (
                f"重入邻近度：d1_run 形态（距上一阻断日 1 个会话；前导连跑 "
                f"{run_len} 日：{stretch}）— {evidence}：该形态历史深负"
                f"（E=-5.74%，胜率 30.8%），单日闪断后 d1_blip 反为正"
                f"（E=+1.77%，胜率 53.7%），配对差 CI90 [+2.49%,+11.94%] 越零"
                f"{cross_suffix}。纯披露不判定（宪法 #2）"
            )
        return (
            f"重入邻近度：d1_blip 形态（距上一阻断日 1 个会话；前导阻断 1 日）"
            f"— {evidence}：该形态历史为正（E=+1.77%，胜率 53.7%），与连跑后 "
            f"d1_run（-5.74%/30.8%）相反{cross_suffix}。纯披露不判定（宪法 #2）"
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _render_stop_loss_readiness_line(
    run: Any,
    regimes_by_date: Mapping[str, str] | None = None,
    exit_anatomy_reports_dir: str | Path | None = None,
) -> str | None:
    """止损启用条件读数行 (清单项 5): 两个启用判读输入的日度合取显形。

    项 5 (2026-08-22 登记): 止损维持不启用; 启用条件 = regime 连续 crisis
    或组合回撤近 -15% 时, owner 判断 + 先跑 backtest_exit_strategies.py
    确认当期方向再设 DAILY_ACTION_EXECUTION_STOP。此前两个输入分居 Regime 行
    (单日标签, 无连续天数) 与台账行 (回撤, 无参考对照), 合取判定输入不可
    日度可见 — 0902-0903 曾连续 2 日 crisis, 0909 再入 crisis, 逐日拼读
    才能发现启用条件逼近。

    R181 Op1 当期方向子句: 指针原措辞让 owner 跑 backtest_exit_strategies.py
    「确认当期方向」, 但该工具输入冻结在 journal 恢复样本 (2026-01-15→07-06),
    按构造回答不了「当期」; 当期方向证据是夜刷 btst_exit_anatomy 的
    production×regime 止损反事实网格 (诚实成交语义), 现以 as_of 当日 regime
    标签匹配读取 (exit_anatomy 20260910 · 生产表/<label>/全候选), as-of 日期
    自暴露, 陈旧可见。提取装配经 gap_disclosure.stop_direction_clause 单一
    实现 (fail-closed 形状守卫在读取家)。

    纯披露 (宪法 #2): 本行不进入任何计划/评分/仓位/退出决策路径。fail-open
    家族纪律 (R85/R109/R115/R119/R149 同族): regime 史缺失/无可用标签 →
    streak 子句省略; 回撤不可得/非有限 → 回撤子句省略; 夜刷报告缺失/损坏/
    标签不匹配 → 当期方向子句省略; 全部子句都不可得 → 整行省略; 任意输入畸形
    → typed-exception → 整行省略 (镜像
    _render_trailing_window_line/_render_universe_alignment_line 同款兜底 —
    披露面永不阻断主视图; R157 Op2: trade_date=datetime 形态 PoC 实锤
    date<=datetime TypeError 裸逃逸后收口)。测试可注入 regimes_by_date 与
    exit_anatomy_reports_dir (R10: slot 内无 data/ 工件, 注入保证自足);
    None 时生产路径经 _load_regime_history()/_EXIT_ANATOMY_REPORTS_DIR 读取。
    """
    try:
        clauses: list[str] = []

        history = (
            _load_regime_history() if regimes_by_date is None else regimes_by_date
        )
        as_of = getattr(getattr(run, "service_run", None), "trade_date", None)
        if isinstance(history, Mapping) and history and isinstance(as_of, date):
            streak, anchor = _crisis_streak(history, as_of)
            if anchor is not None:
                anchor_note = (
                    f"（截至 {anchor.month:02d}{anchor.day:02d}）"
                    if anchor < as_of
                    else ""
                )
                # R312 C7: 日期自暴露 != 读者会读日期 — 锚点落后达 STALE 阈值时
                # 明写「证据滞后 N 个交易日」(R207 对账行同款)。
                lag_days = (as_of - anchor).days if anchor < as_of else 0
                lag_note = (
                    f" ⚠ 证据滞后 {lag_days} 个自然日"
                    if lag_days >= _STOP_READINESS_ANCHOR_STALE_DAYS
                    else ""
                )
                clauses.append(f"连续 crisis {streak} 日{anchor_note}{lag_note}")

        valuation = getattr(getattr(run, "service_run", None), "valuation", None)
        drawdown = getattr(valuation, "drawdown", None)
        if _is_finite_number(drawdown):
            margin_pp = (drawdown - _STOP_READINESS_DRAWDOWN_REF) * 100
            ref_pct = f"{_STOP_READINESS_DRAWDOWN_REF:.0%}"
            margin_text = f"{margin_pp:+.1f}pp"
            if margin_pp <= 0:
                clauses.append(
                    f"回撤 {_format_drawdown(drawdown)}"
                    f"（已触及 {ref_pct} 降仓参考线，余量 {margin_text}）"
                )
            else:
                clauses.append(
                    f"回撤 {_format_drawdown(drawdown)}"
                    f"（距 {ref_pct} 降仓参考线余量 {margin_text}）"
                )

        label = (
            history.get(as_of.strftime("%Y%m%d"))
            if isinstance(history, Mapping) and history and isinstance(as_of, date)
            else None
        )
        if label is not None:
            from src.screening.offensive.gap_disclosure import (
                latest_exit_anatomy_report,
                report_filename_date,
                stop_direction_clause,
            )

            found = latest_exit_anatomy_report(
                Path(exit_anatomy_reports_dir)
                if exit_anatomy_reports_dir is not None
                else _EXIT_ANATOMY_REPORTS_DIR
            )
            if found is not None:
                report_path, payload = found
                clause = stop_direction_clause(
                    payload,
                    label,
                    report_filename_date(report_path) or "",
                )
                if clause:
                    clauses.append(clause)

        if not clauses:
            return None
        from src.screening.offensive.paper_tracker import _execution_stop_mode
        from src.screening.offensive.stop_loss_toggle_rule import stop_mode_note

        mode = _execution_stop_mode()
        # R203 Op1: mode 子句经 stop_mode_note 单一实现 — 作用域真相 (该变量
        # 仅作用 legacy journal 研究口径, 生产 v2 台账无止损执行面) 取代旧的
        # 无限定「已启用」虚假宣称; 毒化 mode → 裸值显示 (省略注记)。
        note = stop_mode_note(mode)
        mode_note = (
            f"止损执行模式 {mode}（{note}）"
            if note is not None
            else f"止损执行模式 {mode}"
        )
        return (
            f"止损启用条件（清单项 5）：{' · '.join(clauses)} · {mode_note} · "
            "启用判定属 owner（项 5）— backtest_exit_strategies.py 回答"
            "样本期方向（journal 恢复样本，非当期），当期方向见夜刷 exit_anatomy "
            "止损反事实（上列读数缺失即证据未就绪，不猜测）；两面齐备再设 "
            "DAILY_ACTION_EXECUTION_STOP"
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _court_table_build_day(
    manifest_path: str | Path | None = None,
) -> str | None:
    """court 表构建日 (YYYYMMDD 8 位串) — R207 Op1 对账新鲜度交叉核对源.

    夜刷链是 summary 单写者 (R118), 其设计前提『build skip ⇒ 表未变』被
    out-of-band 重建打破 (R195 期证据会话实证): 表已前进而 summary 停在
    旧世代。本读取器只认形状: dict + built_at 串横线剥离后恰 8 位数字
    ('YYYY-MM-DD' 或 'YYYYMMDD'); 文件缺失/损坏/非 dict/毒化 → None
    (fail-open 家族纪律 R119 — 子句省略, 绝不渲染垃圾)。
    """
    path = (
        Path(manifest_path) if manifest_path is not None
        else _COURT_TABLE_MANIFEST_PATH
    )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    built_at = data.get("built_at")
    if not isinstance(built_at, str):
        return None
    digits = built_at.replace("-", "")
    return digits if _DATE_8_RE.fullmatch(digits) is not None else None


def _render_universe_alignment_line(
    summary_path: str | Path | None = None,
    as_of=None,
    manifest_path: str | Path | None = None,
) -> str | None:
    """宇宙对齐行 (R118 Op1): 证据宇宙 vs 生产宇宙的对账状态 + realized 兑现。

    全部胜率/赔率证据建在 court 事件表上, 生产 BUY 流 = legacy journal
    (v2 前信号纪元) + v2 生产台账 (paper_trading_v2, 2026-08-14 起唯一
    计划创建路径; R121b 取证: 两 store 零重叠, 单独 journal 不是完整生产
    宇宙) — 两个宇宙若分裂, 一切度量都在错靶上。对账由夜刷链在 court
    build 成功后经 ``btst_realized_vs_court --summary-json`` 单写者刷新
    (undated 原子落盘), 本行消费该工件并显式披露: 分裂笔数与最晚分裂
    信号日 (时代归因的锚) + 分 store 计数 (R121b) + realized 已平仓
    胜率/期望 (合并已平仓口径, 含分裂信号日交易, 与 court 期望锚点本异
    只作兑现参考)。

    fail-open 家族纪律 (R85/R87/R92/R109/R115/R119 同族): summary 缺失/
    损坏/形状不符 → 整行省略, 不假装有对账; stores 块缺失/畸形 → 分
    store 子句省略 (旧 summary 逐字节回退旧行); 子句数据缺失 (realized
    未平仓/窗口缺失) → 对应子句省略。R187 Op1: 窗口子句数据内容真相优先
    (data_window = 事件表 signal_date min/max), 请求态 court_window 仅旧
    summary 回退 — 此前渲染 manifest 请求窗冒充数据覆盖, 与同屏先验漂移
    行/执行面缺口行『覆盖至=数据窗口末端』相差 1-2 会话 (R186 家族残余面)。
    R192 Op1: 回退分支改标『court 请求窗』, 与数据真相『court 窗口』分词
    (R190 成文『请求态恒带请求窗标签』最后一米)。
    本行是披露不是行为改变 — 不进入任何计划/评分/仓位/退出决策路径。
    """
    path = Path(summary_path) if summary_path is not None else _ALIGNMENT_SUMMARY_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    total = data.get("total_buys")
    counts = data.get("class_counts")
    report_date = data.get("date")
    if (
        not isinstance(total, int) or isinstance(total, bool)
        or not isinstance(counts, dict)
        or not isinstance(report_date, str) or not _DATE_8_RE.fullmatch(report_date)
    ):
        return None
    matched = counts.get("matched")
    if not isinstance(matched, int) or isinstance(matched, bool):
        return None
    split = sum(
        value
        for key, value in counts.items()
        if key != "matched" and isinstance(value, int) and not isinstance(value, bool)
    )
    if matched > total or matched + split != total:
        # R119 Op1 P3: 计数内部矛盾 (matched>total / 分类和≠总数) = 工件损坏,
        # 整行省略不假装 — 渲染矛盾读数比不渲染更有害 (PoC: matched 27>total 18 照常出行)。
        return None
    today_str = (date.today() if as_of is None else as_of).strftime("%Y%m%d")
    future = report_date > today_str
    head = (
        f"宇宙对齐（⚠ 对账日期 {report_date} 在今日之后（工件异常）"
        if future
        else f"宇宙对齐（对账 {report_date}"
    )
    # R187 Op1: 窗口子句 = 数据内容真相优先 — summary 的 data_window (对账链
    # R187 Op1 起增发, 事件表 signal_date min/max, R141 Op3 成文『覆盖至=数据
    # 窗口末端』同族) 优先; 请求态 court_window (manifest 请求窗, R130 Op1 成文
    # 非数据内容) 仅旧 summary 回退 (fail-open 接线家族纪律, R186
    # _court_coverage_end 同族)。data_window 形状非法 (非 dict/start 或 end 非
    # 8 位数字串 — 含 bool/int 毒化) → 弃用并落回退; 两者均缺 → 子句省略。
    # R192 Op1: 回退分支改标『court 请求窗』与数据真相分支『court 窗口』分词
    # (R190 Op1 成文『请求态恒带请求窗标签』在本渲染面的最后一米 — 请求窗可
    # 领先 signal_date max 数会话, 数据停摆期旧 summary 不再冒充覆盖, 同屏
    # 缺口行/先验行『覆盖至』数据真相不再两说)。
    data_truth = data.get("data_window")
    window = (
        data_truth
        if isinstance(data_truth, dict)
        and isinstance(data_truth.get("start"), str)
        and _DATE_8_RE.fullmatch(data_truth["start"]) is not None
        and isinstance(data_truth.get("end"), str)
        and _DATE_8_RE.fullmatch(data_truth["end"]) is not None
        else None
    )
    if window is not None:
        head += f" · court 窗口 {window['start']}..{window['end']}"
    else:
        window = data.get("court_window")
        if (
            isinstance(window, dict)
            and isinstance(window.get("start"), str) and window.get("start")
            and isinstance(window.get("end"), str) and window.get("end")
        ):
            head += f" · court 请求窗 {window['start']}..{window['end']}"
    # R207 Op1: 对账新鲜度交叉核对 — summary 对账日 < court 表构建日 → 显形
    # (恰在窗口子句后 = 误读发生点: 陈旧请求窗冒充覆盖)。同日/早于/manifest
    # 缺失/损坏/built_at 毒化 → 安静省略 (R109 零噪声 + fail-open 家族)。
    build_day = _court_table_build_day(manifest_path)
    if build_day is not None and build_day > report_date:
        head += f" · ⚠ 对账落后于 court 表构建（{report_date} < {build_day}）"
    head += f"）：生产 BUY {total} · matched {matched} · 分裂 {split}"
    latest_split = data.get("latest_split_signal_date")
    if isinstance(latest_split, str) and latest_split:
        head += f"（最晚分裂 {latest_split}）"
    # R121b: 时代归属子句 — 生产 BUY 流 = legacy journal (v2 前信号) + v2 台账
    # 两个纪元, 单独 journal 不是完整生产宇宙 (R121b 取证: 台账 15 笔与 journal
    # 零重叠且此前零披露)。stores 块缺失/畸形 → 子句省略 (fail-open, 旧 summary
    # 逐字节回退旧行); 任一 store 的 buys 非正整数 → 该项省略不渲染垃圾。
    stores = data.get("stores")
    has_store_clause = False
    has_ledger = False
    if isinstance(stores, dict):
        store_parts: list[str] = []
        for key, label in (
            ("legacy_journal", "legacy journal"),
            ("ledger_v2", "v2 台账"),
        ):
            block = stores.get(key)
            if not isinstance(block, dict):
                continue
            buys = block.get("buys")
            if isinstance(buys, int) and not isinstance(buys, bool) and buys > 0:
                store_parts.append(f"{label} {buys}")
                if key == "ledger_v2":
                    has_ledger = True
        if store_parts:
            head += "（" + " · ".join(store_parts) + "）"
            has_store_clause = True
        # R121c F2: journal 尾部结构异常显形 — journal BUY signal_date ≥ 台账首
        # 信号日 = 时代重叠, 而 v2 启用后 journal 无生产写入者 (R121a 取证:
        # 重叠笔即测试产物)。R208 锐化: 「结构异常」单独成词不回答「它是不是
        # 我的持仓」— 明示非台账持仓 (v2 台账是唯一持仓真相), 防止 total_buys
        # 被读成全部为实仓。计数缺失/非正整数 → 子句省略不渲染垃圾。
        journal_block = stores.get("legacy_journal")
        if isinstance(journal_block, dict):
            post = journal_block.get("post_ledger_start_buys")
            if isinstance(post, int) and not isinstance(post, bool) and post > 0:
                head += f"，其中台账启用后 journal 尾部 {post} 笔（结构异常·非台账持仓）"
    if split == 0:
        head += " — 全部生产信号在 court 宇宙内"
    body = head
    realized = data.get("realized_only")
    if isinstance(realized, dict):
        n = realized.get("n")
        wr = realized.get("win_rate_pct")
        e = realized.get("expectancy_pct")
        # R119 Op1 P1: 数值子句全守卫 — 任一值非有限数值 (str/dict/NaN/inf/bool)
        # → realized 子句整体省略, 绝不渲染部分垃圾 (PoC: 『胜率 {}%』/『期望 +nan%』)。
        if (
            isinstance(n, int) and not isinstance(n, bool) and n > 0
            and _is_finite_number(wr) and _is_finite_number(e)
        ):
            body += f" · 已平仓 {n} 胜率 {wr}% 期望 {e:+.2f}%"
    if has_ledger and isinstance(stores, dict):
        ledger_block = stores.get("ledger_v2")
        if isinstance(ledger_block, dict):
            ledger_realized = ledger_block.get("realized_only")
            if isinstance(ledger_realized, dict):
                ln = ledger_realized.get("n")
                lwr = ledger_realized.get("win_rate_pct")
                le = ledger_realized.get("expectancy_pct")
                # 台账已平仓子句同守卫纪律 (R119 P1 镜像) — 活生产台账的
                # realized 是决策相关性最强的兑现读数, 单列不与 journal 混算。
                if (
                    isinstance(ln, int) and not isinstance(ln, bool) and ln > 0
                    and _is_finite_number(lwr) and _is_finite_number(le)
                ):
                    body += f" · 台账已平仓 {ln} 胜率 {lwr}% 期望 {le:+.2f}%"
    # R122 Op1: 实现归因子句 — matched 已平仓两端点齐备子集的恒等分解
    # (court 同票假想期望 = selection 侧证据; 逐笔实现差 = 执行+锚点差)。
    # realized vs court 期望的缺口自此有归因: 缺口主体判读看两项量级对比,
    # 本行只披露数字不做解释性判定。缺键 (旧 summary)/畸形/None → 整子句
    # 省略 (R119 P1 家族 fail-open, 旧 summary 逐字节回退旧行)。
    # R122b 对抗收口: gn > matched = 工件损坏 (reconcile 全局 (date,ticker)
    # 去重保证块 n 结构性 ≤ matched) → 整子句省略, 绝不渲染矛盾读数
    # (R119 P3 家族: 渲染矛盾读数比不渲染更有害; PoC 999>24 实锤)。
    gap_block = data.get("realization_gap")
    if isinstance(gap_block, dict):
        gn = gap_block.get("n")
        gc = gap_block.get("court_conditional_expectancy_pct")
        gp = gap_block.get("realization_gap_pp")
        if (
            isinstance(gn, int) and not isinstance(gn, bool) and 0 < gn <= matched
            and _is_finite_number(gc) and _is_finite_number(gp)
        ):
            body += (
                f" · 实现归因（matched 已平仓 {gn}）: court 同票假想期望 {gc:+.2f}%"
                f" · 逐笔实现差 {gp:+.2f}pp（含锚点差）"
            )
            # R122c: 可信度读数 — 方向一致/相反计数 (锚点差未翻转符号 = 归因
            # strongest 的佐证; court 缺向笔可由 gn−agree−disagree 推断, 不单列)。
            # 计数畸形 (负值/bool/str/和>n) → 仅方向子句省略, 数值归因保留。
            ga = gap_block.get("direction_agree_n")
            gd = gap_block.get("direction_disagree_n")
            if (
                isinstance(ga, int) and not isinstance(ga, bool) and ga >= 0
                and isinstance(gd, int) and not isinstance(gd, bool) and gd >= 0
                and ga + gd <= gn
            ):
                body += f" · 方向一致 {ga} · 相反 {gd}"
            # 样本充分性显形 — n<30 只披露不判定 (分解工具 MIN_CELL_N 同款判定
            # 纪律; 单一实现取自对齐块生产者, 防 src/scripts 双常量漂移)。
            from scripts.btst_realized_vs_court import REALIZATION_GAP_MIN_CELL_N

            if gn < REALIZATION_GAP_MIN_CELL_N:
                body += (
                    f"（样本不足 n={gn} < {REALIZATION_GAP_MIN_CELL_N}，"
                    "只披露不判定）"
                )
    if has_ledger:
        body += (
            " — realized 为 legacy journal+v2 台账合并已平仓口径（含分裂信号日"
            "交易，锚点本异），仅披露参考，不改变计划与执行决策"
        )
    else:
        body += (
            " — realized 为 paper journal 已平仓口径（含分裂信号日交易），"
            "仅披露参考，不改变计划与执行决策"
        )
    return body


def _render_gap_reference_line(
    reports_dir: str | Path | None = None,
    today: date | None = None,
) -> str | None:
    """执行面缺口参考行 (R92 Op3): gap 判别证据到操作员执行视图的通路。

    R92 Op1/Op2 在诊断报告里机制化了 T+1 开盘缺口的判别证据 (高开 >5%
    子集期望显著为负; 罚分跨半稳定性 R15 判据镜像), 但报告与操作员执行
    视图之间没有通路 — 而缺口在 9:25 竞价即可观测, 恰是证据发挥作用的
    时点。聚合读取走 src.screening.offensive.gap_disclosure 单一实现;
    证据缺失/损坏 → 整行省略 (fail-open, 镜像 R85 触发器状态行)。
    本行是披露不是行为改变 — 不改变任何计划创建/评分/仓位/退出决策。
    """
    from src.screening.offensive.gap_disclosure import (
        gap_execution_reference,
        pooled_penalty_clause,
    )

    base = reports_dir if reports_dir is not None else Path("data/reports")
    reference = gap_execution_reference(base)
    if reference is None:
        # R140 Op3: 毒化形态 typed 显形, 其余 None 形态维持行缺席不变。
        return _poisoned_line("执行面缺口参考", base, today)
    # R205 Op1: split_note 是分桶层 verdict (split_stable = 各桶方向跨半一致,
    # R15 镜像), 措辞作用域显形 — 裸『罚分跨半不一致』与紧随的聚合层子句
    # (『聚合罚分两半…同号』, R188) 并排读即同字两量纲自相矛盾。
    if reference["split_stable"] is True:
        split_note = "分桶罚分跨半方向稳定"
    elif reference["split_stable"] is False:
        split_note = "分桶罚分跨半不一致（R15 判据: 条件化证据不足）"
    else:
        split_note = "分桶跨半稳定性未判定"
    # R188 Op1: 聚合罚分子句 — split_note 是分桶合取 verdict (R15 镜像, 增量
    # 判别层), 本子句是聚合层 (行文自身的『高开>5% 子集期望』问题) 的直答
    # 读数; pooled 缺席 (旧报告)/畸形 → 空串, 行与修复前逐字节一致。
    pooled_clause = pooled_penalty_clause(reference.get("pooled"))
    total = (
        f"，生产对齐 n={reference['total_n']}" if reference["total_n"] else ""
    )
    # R141 Op3: 构建日与覆盖末端是两个事实 — 『证据截至 <构建日>』会被
    # 误读为数据覆盖 (同屏 freshness 行『court 覆盖至 <窗口末端>』相差一
    # 个周末即矛盾); 旧报告缺 court_window 回退构建日语义, 不虚构覆盖。
    window_end = reference.get("window_end")
    evidence_span = (
        f"court 证据构建 {reference['evidence_date']} · 覆盖至 {window_end}"
        if window_end
        else f"court 证据构建 {reference['evidence_date']}"
    )
    return (
        f"执行面缺口参考（{evidence_span}{total}）："
        f"T+1 开盘高开>5% 子集历史期望 {reference['e_hi']:+.2%}"
        f"（n={reference['n_hi']}） vs ≤5% {reference['e_lo']:+.2%}"
        f"（n={reference['n_lo']}）· {split_note}{pooled_clause} — 竞价后高开>5% 时可对照"
        f"该历史子集期望；仅披露参考，不改变计划与执行决策"
    )


def _render_picks_quality_line(
    plan_details,
    reports_dir: str | Path | None = None,
    today: date | None = None,
) -> str | None:
    """今日入选质量构成行 (R114 Op3): 当日输出与 court 证据的最后一段通路。

    证据 (分解报告) → 触发器 (K 资格) 都已有日度可见性, 但「今天选出的票
    处于哪个历史期望区间」此前不可见 — 全体 E 与 ≥0.70 桶 E 差距 1.7pp
    (20260904), 同日入选构成直接决定实际实现的期望。本行把 plan_details
    按 court 同口径强度桶 (strength_bucket 单一实现, 左闭右开) 分桶, 与
    最新分解报告 production_aligned/t10 各桶实测净期望并置。

    fail-open 家族纪律 (R85/R87/R92/R109 同族): 无 picks/报告缺失/损坏/
    结构不符 → 整行省略 (只取最新一份不回退, 走 latest_decomposition_report
    单一读取家); 个别桶行缺失 → 该桶只计数不出 E。本行是披露不是行为改变
    — 不进入任何计划/评分/仓位/退出决策路径。
    """
    if not plan_details:
        return None
    try:
        from src.screening.offensive.gap_disclosure import (
            latest_decomposition_report,
        )
        from src.screening.offensive.threshold_trigger import strength_bucket

        base = (
            Path(reports_dir) if reports_dir is not None
            else _PRIOR_DRIFT_REPORTS_DIR
        )
        found = latest_decomposition_report(base)
        if found is None:
            return _poisoned_line("入选质量构成", base, today)  # R140 Op3
        report_path, payload = found
        rows = payload["universes"]["production_aligned"]["horizons"]["t10"]
        bucket_rows: dict[str, dict] = {}
        all_n = None
        for row in rows:
            group = row.get("group")
            if not isinstance(group, str):
                continue
            if group == "ALL":
                n = row.get("n")
                if isinstance(n, int):
                    all_n = n
            elif group.startswith("strength="):
                bucket_rows[group[len("strength="):]] = row
        if not bucket_rows:
            return None
        counts: dict[str, int] = {}
        for detail in plan_details:
            bucket = strength_bucket(float(detail.trigger_strength))
            counts[bucket] = counts.get(bucket, 0) + 1
        parts = []
        for bucket in ("≥0.70", "0.60-0.70", "0.50-0.60", "<0.50", "unknown"):
            count = counts.get(bucket, 0)
            if bucket == "unknown" and count == 0:
                continue
            row = bucket_rows.get(bucket)
            e = row.get("expectancy") if isinstance(row, dict) else None
            if isinstance(e, (int, float)) and math.isfinite(float(e)):
                parts.append(f"{bucket} × {count}（历史期望 {e:+.2%}）")
            else:
                parts.append(f"{bucket} × {count}")
        report_date = report_path.stem.rsplit("_", 1)[-1]
        head_n = f" · 全体 n={all_n}" if all_n is not None else ""
        return (
            f"入选质量构成（court 生产对齐 T+10 净口径 · {report_date}{head_n}）："
            f"{' · '.join(parts)} — 当日入选的历史期望参考，不改变计划与执行"
        )
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def _render_day_cohort_line(
    plan_details,
    reports_dir: str | Path | None = None,
    today: date | None = None,
) -> str | None:
    """今日信号日 cohort 语境行 (R125 Op3): 日层共振证据的操作员面。

    R123 信号日 cohort 分解实证 between-day 方差占比 35.7% — 同日入场共享
    同一 T+1..T+10 市场路径, 今日计划的 cohort 规模所处历史同规模桶的战绩
    是入选质量行 (强度维度) 之外的另一决策语境维度。本行读最新
    signal_day_cohort 报告 (latest_signal_day_cohort_report 单一读取家),
    规模→桶映射经 cohort_size_bucket 单一实现 (与分解脚本同口径)。

    fail-open 家族纪律 (R85/R87/R92/R109/R114 同族): 无 picks/报告缺失/
    损坏/结构不符 → 整行省略 (最新报告损坏不回退旧报告); 桶行缺失 → 只报
    只数不出历史战绩; CI 缺失 (小样本桶) 显式尾注。本行是披露不是行为改变
    — 不进入任何计划/评分/仓位/退出决策路径。
    """
    if not plan_details:
        return None
    try:
        from src.screening.offensive.gap_disclosure import (
            COHORT_REPORT_GLOB,
            cohort_size_bucket,
            latest_signal_day_cohort_report,
        )

        base = (
            Path(reports_dir) if reports_dir is not None
            else _PRIOR_DRIFT_REPORTS_DIR
        )
        found = latest_signal_day_cohort_report(base)
        if found is None:
            # R140 Op3: cohort 报告族毒化 typed 显形 (glob 参数族覆盖);
            # 探测 glob = COHORT_REPORT_GLOB 公开单一常量 (读取体同源)。
            # 其余 None 形态维持行缺席不变。
            return _poisoned_line(
                "信号日 cohort 语境", base, today, label="cohort 报告",
                glob_pattern=COHORT_REPORT_GLOB,
            )
        report_path, payload = found
        bucket_rows = payload.get("cohort_buckets")
        if not isinstance(bucket_rows, list) or not bucket_rows:
            return None
        size = len({detail.ticker for detail in plan_details})
        label = cohort_size_bucket(size)
        row = next(
            (
                r for r in bucket_rows
                if isinstance(r, dict) and r.get("bucket") == label
            ),
            None,
        )
        report_date = report_path.stem.rsplit("_", 1)[-1]
        if row is None:
            return (
                f"今日同振语境（信号日 cohort · {report_date}）："
                f"今日计划 {size} 只 → 历史同规模「{label}」桶无样本 — "
                f"日层共振参考，不改变计划与执行"
            )
        stats = row.get("event_stats")
        if not isinstance(stats, dict):
            return None
        expectancy = stats.get("expectancy")
        winrate = stats.get("winrate")
        ci = stats.get("cluster_ci_low_90")
        if not (
            isinstance(expectancy, (int, float))
            and math.isfinite(float(expectancy))
            and isinstance(winrate, (int, float))
            and math.isfinite(float(winrate))
        ):
            return None
        days = row.get("days")
        days_txt = f"{days} 日 · " if isinstance(days, int) else ""
        ci_txt = (
            f"CI90 下界 {ci:+.2%}"
            if isinstance(ci, (int, float)) and math.isfinite(float(ci))
            else "CI 不产出（小样本只披露）"
        )
        return (
            f"今日同振语境（信号日 cohort · {report_date}）："
            f"今日计划 {size} 只 → 历史同规模「{label}」桶"
            f"（{days_txt}事件 E {expectancy:+.2%} · 胜率 {winrate:.1%} · "
            f"{ci_txt}） — 日层共振参考，不改变计划与执行"
        )
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def _court_coverage_reading(court: Any) -> tuple[str, str] | None:
    """触发器/告警行 court 端点读数单一实现 (R186 Op1 建, R190 Op1 真值化)。

    返回 (端点, 来源): 来源 ``"data"`` = ``data_window.end`` (R186 Op1 起
    随账本快照落盘, 事件表 signal_date max — R141 Op3 成文『覆盖至=数据
    窗口末端』语义); 来源 ``"request"`` = 旧账本记录回退 ``window_end``
    (manifest 请求窗, R130 Op1 成文非数据内容)。data_window 形状非法
    (非 dict/end 非 8 位数字串 — 含 bool/int 毒化) → 弃用并落回退; 两者
    均缺 → None (子句省略, 不虚构)。R190 Op1: 回退分支不再把请求窗冒充
    数据覆盖 — 消费面按来源分标签渲染 (data→『court 覆盖至 X』/request→
    『court 请求窗至 X』), 同屏与数据真相表面 (缺口行/先验行) 不再两说
    (宿主 20260912 实录: 旧形态触发器行『覆盖至 20260911』vs 缺口行数据
    真相 20260909, 数据不前进期持续显形); freshness 停滞距离仅由 data
    来源驱动 (请求态计算停滞 = R139 Op3 注释成文『虚增新鲜度』同族残余),
    报告陈旧判定照常兜底冻结检测。三个消费面 (强度阈值行/日层 cohort 行/
    freshness 告警行) 共用本实现, 同屏覆盖陈述恒同源。
    """
    if not isinstance(court, dict):
        return None
    data_window = court.get("data_window")
    if isinstance(data_window, dict):
        value = data_window.get("end")
        if isinstance(value, str) and _DATE_8_RE.fullmatch(value) is not None:
            return value, "data"
    value = court.get("window_end")
    if isinstance(value, str) and value:
        return value, "request"
    return None


def _render_trigger_state_line() -> str | None:
    """预注册强度阈值触发器的操作员状态行 (R85 Op1)。

    R79-R84 建齐判定/账本/机械化积累, 但状态只活在手动脚本报告里 — 与
    regime 行 (2026-08-18 审查项 4) 同构的可见性缺口。账本读取/连亮计数
    是 src.screening.offensive.threshold_trigger 单一实现, 本函数只拼装
    披露文本: 账本缺失/空 → 整行省略 (fail-open, 不假装有判定);
    本行是披露不是行为改变 — 武装与否不改变任何当日决策路径 (配置不是
    权限, 阈值评估是 owner 预注册动作)。R112 Op1 起 K 子句经
    k_qualification_disclosure 单一事实源: owner 预注册 K 后披露资格连亮
    与达标态, 未注册/损坏形态分别保持默认句/明语披露。

    R185 Op1 当前读数子句: judged 条件行内渲染最新账本行 stat/n (CI90 下界 /
    E, 语义标签逐条件标注) — lit 布尔把刀刃态与稳健态折叠成同一「已亮」,
    owner 的 K 注册时机决策取决于该裕度 (判定输入当期化第四 armed 决策点);
    stat/n 缺失或形状非法 → 该子句省略, 判定文本与 R184 交付逐字节一致
    (fail-open 接线家族纪律)。
    """
    try:
        from src.screening.offensive import threshold_trigger as _tt

        records = _tt.load_trigger_ledger()
        if not records:
            return None
        latest = records[-1]
        stab = _tt.trigger_stability(records)

        # R128 Op1: 条件值经 condition_dict 单一守卫读取 — truthy 非 dict 形态
        # (手编账本/损坏写入) 不再裸 AttributeError 炸本行 (R115 fail-open 家族;
        # None/空 dict 对 `or {}` 均安全收敛), 毒化格按未判定披露。
        c1_raw = _tt.condition_dict(latest, "condition_1") or {}
        c2_raw = _tt.condition_dict(latest, "condition_2") or {}
        c3_raw = _tt.condition_dict(latest, "condition_3") or {}
        c1_judged = bool(c1_raw.get("judged"))
        c2_judged = bool(c2_raw.get("judged"))

        def _reading(cond: dict, label: str) -> str:
            # R185 Op1: 当前读数子句 (stat/n, 语义标签逐条件标注) — 形状
            # 非法/缺失返回空串, 判定文本逐字节不变 (fail-open 家族)。
            reading = _tt.format_condition_reading(cond)
            return f" · {label} {reading}" if reading else ""

        c1 = (
            f"条件① ≥0.70 桶 CI>0 {'已亮' if c1_raw.get('lit') else '未亮'}"
            f"（连亮 {stab['condition_1_streak']}{_reading(c1_raw, 'CI90 下界')}）"
            if c1_judged
            else "条件① ≥0.70 桶 CI>0 样本不足未判定"
        )
        c2 = (
            f"条件② 0.50-0.60 转负 {'已亮' if c2_raw.get('lit') else '未亮'}"
            f"（连亮 {stab['condition_2_streak']}{_reading(c2_raw, 'E')}）"
            if c2_judged
            else "条件② 0.50-0.60 转负 样本不足未判定"
        )
        # 0.60 锚子句 (R100 Op1 预注册): 旧记录无 condition_3 → 未判定形态
        # (缺键 = 未知, 不点亮不计数 — 与 fail-open 整行省略同族但按格披露)。
        if not c3_raw:
            c3 = "0.60 锚条件③ 无记录（R100 前旧账本）"
        elif not c3_raw.get("judged"):
            c3 = "0.60 锚条件③ 0.60-0.70 桶 CI>0 样本不足未判定"
        else:
            c3 = (
                f"0.60 锚条件③ 0.60-0.70 桶 CI>0 {'已亮' if c3_raw.get('lit') else '未亮'}"
                f"（连亮 {stab.get('condition_3_streak', 0)}"
                f"{_reading(c3_raw, 'CI90 下界')}）"
            )
        armed = latest.get("conjunction_armed") is True
        conj = (
            "合取已武装 → 阈值上调正式评估就绪（owner 预注册动作）"
            if armed
            else "合取未武装"
        )
        armed_060 = latest.get("conjunction_060_armed") is True
        conj_060 = (
            "0.60 锚合取③∧②已武装 → 0.50→0.60 上调评估就绪（owner 预注册动作）"
            if armed_060
            else f"0.60 锚合取未武装（连亮 {stab.get('conjunction_060_streak', 0)}）"
        )
        court = latest.get("court")
        # R186 Op1 建, R190 Op1 真值化: 数据真相 (data_window.end) 优先渲染
        # 『court 覆盖至』; 旧记录请求态回退改标『court 请求窗至』不再冒充
        # 覆盖 (_court_coverage_reading 单一实现) — R141 Op3『同屏矛盾』陷阱
        # (请求窗可领先 signal_date max 数日) 渲染面收口的最后一米。
        reading = _court_coverage_reading(court)
        if reading is None:
            coverage_text = ""
        elif reading[1] == "data":
            coverage_text = f" · court 覆盖至 {reading[0]}"
        else:
            coverage_text = f" · court 请求窗至 {reading[0]}"
        anchor = latest.get("anchor") or "production_aligned/t10"
        # 历史最多合取连亮 + K 未预注册 (R109 Op1; R120 措辞加合取限定 — 与条件①连亮
        # 是不同量纲, 无限定词时『已亮（连亮 3）… 历史最多连亮 0』被操作员判读为自相矛盾): threshold_trigger 已计算
        # max_conjunction_streak/max_conjunction_060_streak 但渲染行此前只显示
        # 最新锚定连亮 — 临近生效期 (①已亮) 时操作员缺「历史最多」半边读数;
        # 「连亮达标数」本身是 owner 预注册动作, 该事实不可见同样是观测缺口.
        max_streak = int(stab.get("max_conjunction_streak") or 0)
        max_streak_060 = int(stab.get("max_conjunction_060_streak") or 0)
        # K 预注册消费面 (R112 Op1): 未注册保持默认句, 损坏明语披露, 注册后披露
        # K/起算日/资格连亮/达标与否 — 文本全部来自 k_qualification_disclosure
        # 单一事实源 (与分解报告 MD 同源, 不各自措辞). 资格达成只是披露:
        # 正式评估仍是 owner 门, 本行不进入任何计划/评分/仓位/退出决策路径.
        k_disc = _tt.k_qualification_disclosure(records)
        k_note = str(k_disc["line_070"])
        if k_disc.get("line_060"):
            k_note += f"；0.60 锚 {k_disc['line_060']}"
        # R130 Op2: 折叠可审计 — 同数据重复观测被折叠时显式披露条数
        # (真相消失必有名); 干净账本零新增文案 (零噪声纪律)。
        folded = int(stab.get("folded_duplicates") or 0)
        fold_note = f" · 折叠同数据重复观测 {folded} 条" if folded > 0 else ""
        return (
            f"强度阈值触发器（{anchor} · 账本 {stab['records']} 条{fold_note}）：{c1} · {c2} · {conj}；"
            f"{c3} · {conj_060} · 历史最多合取连亮 {max_streak} · 历史最多 060 锚合取连亮 {max_streak_060}"
            f"{coverage_text} · {k_note}"
        )
    except (OSError, ValueError, KeyError, TypeError):
        # R129 Op3 纵深防御 (R126 Op3 日层行同构, fail-open 家族):
        # 证据面损坏不得阻断披露/生产面 — 整行省略, 不假装有判定。
        return None


def _render_day_cohort_trigger_line() -> str | None:
    """日层 cohort 触发器的操作员状态行 (R126 Op3; R85 强度触发器行同构)。

    R126 Op1+Op2 建成日层 cohort 触发器的判定/账本/夜刷机械耦合/读取面
    形状守卫, 但状态只活在 scripts 报告与 data/ 账本里 — 与强度触发器行
    (R85 Op1) 同构的可见性缺口。本行读
    ``src.screening.offensive.cohort_trigger`` 单一实现 (装载+连亮计数,
    不复制逻辑), 披露条件C1/C2 判定、连亮、合取武装态、历史最多合取连亮
    与 court 覆盖。

    R185 Op1 当前读数子句: judged 条件行内渲染 stat/n (C1 CI90 下界 /
    C2 中间桶最大 E — 落账侧 stat=两桶期望的 max, n=两桶 n 的 min), 判定
    输入当期化第四 armed 决策点; 缺失/形状非法 → 子句省略逐字节回退
    (fail-open 家族)。

    fail-open 家族纪律 (R85/R87/R92/R109/R115 同族): 账本缺失/空 → 整行
    省略 (判定面未建立是稳态); 行内条件值非 dict (Op2 守卫后的剩余形态)
    或统计缺失 → 该格按未判定披露 (不假装知道, R119 双层形状守卫);
    court 缺失 → 覆盖子句省略。本行是披露不是行为改变 — 武装与否不改变
    任何当日决策路径 (配置不是权限, 日层条件化评估是 owner 预注册动作)。
    """
    try:
        from src.screening.offensive import cohort_trigger as _ct

        records = _ct.load_cohort_trigger_ledger()
        if not records:
            return None
        latest = records[-1]
        stab = _ct.cohort_trigger_stability(records)

        def _cond_clause(
            key: str, label: str, streak_key: str, reading_label: str
        ) -> str:
            raw = latest.get(key)
            if not isinstance(raw, dict) or not raw.get("judged"):
                return f"{label} 样本不足未判定"
            lit = raw.get("lit") is True
            streak = int(stab.get(streak_key) or 0)
            # R185 Op1: 当前读数子句 (stat/n, 语义标签逐条件标注) — 形状
            # 非法/缺失该子句省略, 判定文本逐字节不变 (fail-open 家族)。
            reading = _ct.format_condition_reading(raw)
            reading_note = f" · {reading_label} {reading}" if reading else ""
            return f"{label} {'已亮' if lit else '未亮'}（连亮 {streak}{reading_note}）"

        c1 = _cond_clause(
            "strong_bucket",
            "条件C1 20+ 桶 CI>0",
            "strong_bucket_streak",
            "CI90 下界",
        )
        c2 = _cond_clause(
            "mid_buckets",
            "条件C2 中间桶(4-9/10-19)转负",
            "mid_buckets_streak",
            "中间桶最大 E",
        )
        armed = latest.get("conjunction_armed") is True
        conj = (
            "日层合取已武装 → cohort 规模条件化正式评估就绪（owner 预注册动作）"
            if armed
            else f"日层合取未武装（连亮 {int(stab.get('conjunction_streak') or 0)}）"
        )
        max_streak = int(stab.get("max_conjunction_streak") or 0)
        court = latest.get("court")
        # R186 Op1 建, R190 Op1 真值化: 数据真相 (data_window.end) 优先渲染
        # 『court 覆盖至』; 旧记录请求态回退改标『court 请求窗至』不再冒充
        # 覆盖 (_court_coverage_reading 单一实现) — R141 Op3『同屏矛盾』陷阱
        # (请求窗可领先 signal_date max 数日) 渲染面收口的最后一米。
        reading = _court_coverage_reading(court)
        if reading is None:
            coverage_text = ""
        elif reading[1] == "data":
            coverage_text = f" · court 覆盖至 {reading[0]}"
        else:
            coverage_text = f" · court 请求窗至 {reading[0]}"
        anchor = latest.get("anchor") or "production_aligned/t10/cohort_size"
        # R129 Op1: K 子句经 cohort_k_qualification_disclosure 单一事实源 —
        # 未注册态缺席句即本行旧硬编码尾句 (逐字节, 零现行为变化);
        # 注册/损坏/达标态披露 K/起算日/资格连亮 (owner 预注册动作)。
        k_note = str(_ct.cohort_k_qualification_disclosure(records)["line"])
        folded = int(stab.get("folded_duplicates") or 0)
        fold_note = f" · 折叠同数据重复观测 {folded} 条" if folded > 0 else ""
        return (
            f"日层 cohort 触发器（{anchor} · 账本 {stab['records']} 条{fold_note}）："
            f"{c1} · {c2} · {conj} · 历史最多日层合取连亮 {max_streak}{coverage_text}"
            f" · {k_note}"
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _future_dated_report_day(reports_dir, today: date | None = None) -> str | None:
    """目录内最新未来日期报告的文件名日期; 无则 None (R137 Op1 异常显形面)。

    R140 Op3 起实现升为 gap_disclosure.future_dated_report_day 公开单一
    实现 (四个证据行的毒化告警与 freshness 行异常探测共用, glob 参数覆盖
    两报告族) — 本委托保持 freshness 行调用点与签名不变。
    """
    from src.screening.offensive.gap_disclosure import future_dated_report_day

    return future_dated_report_day(reports_dir, today=today)


def _poisoned_line(
    title: str,
    reports_dir,
    today: date | None = None,
    *,
    label: str = "分解报告",
    glob_pattern: str | None = None,
) -> str | None:
    """证据行毒化告警的装配面 (R140 Op3, R137 开放项②收口)。

    未来日期毒文件占据报告目录时出行『<title>：不可用 — <typed 子句>』
    (子句措辞 = gap_disclosure.poisoned_report_clause 单一来源); 非毒化
    None 形态 (目录缺失/纯损坏) 返回 None → 调用行维持整行省略逐字节
    不变 (fail-open 家族纪律不回归)。today 注入锚透传探测器 (渲染与
    探测同钟, R137 Op2 纪律)。
    """
    from src.screening.offensive.gap_disclosure import (
        DECOMPOSITION_REPORT_GLOB,
        poisoned_report_clause,
    )

    clause = poisoned_report_clause(
        reports_dir,
        glob_pattern=glob_pattern or DECOMPOSITION_REPORT_GLOB,
        today=today,
        label=label,
    )
    if clause is None:
        return None
    return f"{title}：不可用 — {clause}"


def _diagnostic_failure_clause(status: dict | None) -> str:
    """夜刷 reconcile/diagnostics 失败子句 (R139 Op1)。

    R133 Op3 起 build 成功后的 reconcile + 诊断链 fail-open 逐脚本刷新 (R152/R155
    两度扩链, 成员全集见 court_nightly_refresh.DIAGNOSTIC_SCRIPTS 单一实现), 失败只进
    ``status["reconcile"]``/``status["diagnostics"]``, ok 语义不变 — 若某诊断脚本
    持续失败, 对应报告/账本静默冻结, 而 ok=True、报告日期照样新鲜, 既有两个触发
    条件 (报告陈旧 / ok=False) 均不触发。本子句把每夜步骤结果显形: rc≠0、error
    非空或条目形态损坏的步骤逐个列名; 措辞携带 status 自报日期 (R115b G2: 落盘
    失败/断跑残留的旧 status 不谎报为昨夜)。status 缺失/损坏或 diagnostics 键非
    dict → 空串 fail-open (不假装有归因, R115 家族纪律)。
    """
    if not isinstance(status, dict):
        return ""
    candidates: list[tuple[str, object]] = []
    if status.get("reconcile") is not None:
        candidates.append(("reconcile", status["reconcile"]))
    diagnostics = status.get("diagnostics")
    if diagnostics is not None:
        if not isinstance(diagnostics, dict):
            return ""
        candidates.extend(diagnostics.items())
    failed: list[str] = []
    for name, entry in candidates:
        if isinstance(entry, dict) and entry.get("rc") == 0 and not entry.get("error"):
            continue
        detail = (
            str(entry.get("error") or f"rc={entry.get('rc')}")
            if isinstance(entry, dict)
            else "malformed_entry"
        )
        failed.append(f"{name}: {detail}")
    if not failed:
        return ""
    status_day = status.get("date")
    day_text = (
        str(status_day)
        if isinstance(status_day, str) and status_day
        else "日期未知"
    )
    return (
        f" · 夜刷判定链 {len(failed)} 步失败（status {day_text}: "
        + " · ".join(failed)[:160]
        + "）"
    )


def _render_evidence_freshness_line(
    as_of,
    reports_dir: str | Path | None = None,
    calendar_sessions: tuple | None = None,
    status_path: str | Path | None = None,
    today: date | None = None,
) -> str | None:
    """证据新鲜度告警行 (R115 Op2): 判定面夜刷静默冻结的显式告警。

    launcher Step 6 (R93/R110) 是 fail-open — fetch/build 失败只进结构化
    status, court 表/触发器账本/分解报告静默冻结在最后覆盖日, 操作员只有
    被动读数 (court 覆盖至 X / 报告日期) 而无机制提示。本行把异常变成日度
    可见: 最新分解报告距今日 ≥2 个交易日 (trading-calendar 感知, 复用
    ``_load_authoritative_session_dates`` + ``TradingSessionCalendar`` 单一
    实现) 或昨夜 court 刷新 status ok=False (R115 Op2 落盘工件) 时出行;
    正常日零噪声 (R109 漂移行先例: 未达材料阈值 → 省略)。

    fail-open 家族纪律 (R85/R87/R92/R109 同族): 报告缺失 → 整行省略 (判定
    面未建立是稳态); 账本缺失 → 对应子句省略; 状态缺失/损坏 → 刷新子句
    省略 (advisory, 不假装有归因)。本行是披露不是行为改变 — 不进入任何
    计划/评分/仓位/退出决策路径。

    R115b Op3 对抗收口: 报告日期在今日之后 (合法 8 位未来日文件名过得了
    形状守卫 — 伪最新/时钟异常) → 异常文案出行, 不渲染『陈旧 -N』也不
    静默; 刷新失败子句携带 status 自报日期, 不推断『昨夜』。

    R127 Op1 (G1 假阳性修复): 报告晚于 readiness 快照日 (session_distance
    < 0) 是合法当晚刷新形态 — 分解报告以墙钟 ``date.today()`` 落名, 而
    as_of 取 readiness 快照日, 补班日晚刷后最新鲜证据反被 G1 判『时钟
    异常』(R126 收尾冒烟实录)。距今日 (墙钟, 可注入 ``today`` 供测试) 为
    负时区分: ``report_date <= 今日墙钟`` → 合法, 按 0 距离正常渲染
    (新鲜即零噪声); 仅 ``report_date > 今日墙钟`` (真未来日期) 维持 G1
    异常文案。

    R137 Op1 (守卫交互): 未来日期守卫下沉共享读取体后, 未来日期报告不再
    被选中 (None 不回退) — 本行经 ``_future_dated_report_day`` 独立探测
    目录内未来日期文件名, 异常文案照常出行 (异常显形职责不因守卫失效);
    其余报告缺失/纯损坏形态维持整行省略。证据消费面 (先验漂移行/强度桶
    行/gap 参考行) 由守卫 fail-closed 保护, 与本行显形面互补。

    R231 Op1 (冻结断言与陈旧性解耦): status 文件只记「最后一次夜刷运行」;
    夜刷外重建 (R229/R230 force 恢复先例) 会使报告/账本日期晚于失败
    status, 旧文案在该形态渲染「陈旧 0 个交易日」与「恢复前证据冻结在
    上述日期」同屏自相矛盾 (生产 20260916 实录)。修复后 tail 三态: 证据
    实际陈旧 (报告 dist 达阈值或覆盖停滞) → 冻结文案逐字节不变; 证据
    新鲜 + 夜刷失败 → 按 status 自报日期与报告日关系分「先于当前证据
    （报告/账本已刷新）/仍新鲜」两文案, 恒带「无冻结读数」; diag-only
    软尾不变。本行仍是纯披露 — 不进入任何计划/评分/仓位/退出决策路径。
    """
    try:
        from src.screening.offensive.gap_disclosure import latest_decomposition_report
        from src.screening.offensive import threshold_trigger as _tt

        base = (
            Path(reports_dir) if reports_dir is not None
            else _PRIOR_DRIFT_REPORTS_DIR
        )
        found = latest_decomposition_report(base)
        if found is None:
            # R137 Op1: 未来日期守卫下沉共享读取体后, 未来日期报告不再被
            # 选中 (found=None, 且不回退次新)。本行职责是异常显形而非证据
            # 消费 — 目录内存在未来日期报告文件时以该文件名日期继续走下方
            # G1 异常文案 (文件名或时钟异常), 否则守卫的 fail-closed 会把
            # R115b 告警面静默吞掉; 其余 None 形态 (目录缺失/纯损坏) 维持
            # 整行省略。
            future_day = _future_dated_report_day(base, today=today)
            if future_day is None:
                return None
            report_day = future_day
        else:
            report_path, _payload = found
            report_day = report_path.stem.rsplit("_", 1)[-1]

        ledger_last = None
        window_end = None
        window_is_data_truth = False
        records = _tt.load_trigger_ledger()
        if records:
            ledger_last = str(records[-1].get("date"))
            # R186 Op1 建, R190 Op1 真值化: 覆盖渲染 (下文) 与覆盖停滞距离
            # 计算 (下文) 同源单一实现; 请求态回退只作诚实标注 (『请求窗至』)
            # 不再冒充数据覆盖, 也不再驱动停滞距离 — 请求态计算停滞只会虚增
            # 新鲜度 (R139 Op3 注释成文的停滞判定晚触发同族残余), 报告陈旧
            # 判定照常兜底冻结检测。
            reading = _court_coverage_reading(records[-1].get("court"))
            if reading is not None:
                window_end = reading[0]
                window_is_data_truth = reading[1] == "data"

        status = None
        status_file = (
            Path(status_path) if status_path is not None
            else _COURT_REFRESH_STATUS_PATH
        )
        try:
            loaded = json.loads(status_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                status = loaded
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            status = None

        sessions = (
            tuple(calendar_sessions)
            if calendar_sessions is not None
            else tuple(_load_authoritative_session_dates())
        )
        report_date = datetime.strptime(report_day, "%Y%m%d").date()
        wall_today = today if today is not None else date.today()
        future_anomaly = report_date > wall_today
        dist_text = None
        stale = False
        window_stall_dist = None
        if sessions:
            from src.paper_trading.btst_trade_calendar import TradingSessionCalendar

            calendar = TradingSessionCalendar.from_dates(sessions)
            try:
                dist = calendar.session_distance(report_date, as_of)
            except ValueError:
                dist = None
            if dist is not None and dist < 0:
                if future_anomaly:
                    # R115b Op3 (G1): 真未来日期 — 文件名伪最新/时钟异常,
                    # 合法 8 位未来日过得了形状守卫, 比陈旧更值得显形 (渲染
                    # 荒谬『陈旧 -N』不如明语异常)。
                    stale = True
                    dist_text = "报告日期在今日之后（文件名或时钟异常）"
                else:
                    # R127 Op1: 合法当晚刷新 (报告晚于快照日但 ≤ 今日墙钟)
                    # 按最新鲜渲染, 不再误报时钟异常。
                    dist = 0
            if dist_text is None and dist is not None:
                stale = dist >= _FRESHNESS_STALE_SESSIONS
                dist_text = f"陈旧 {dist} 个交易日"
            # R139 Op3: court 窗口停滞 — fetch 成功 (数据存在性校验) + build
            # 成功 (该日 0 行窗口不延伸) + ok=True + 报告文件名每日刷新的组合
            # 下, 既有三个触发条件 (报告陈旧/ok=False/诊断步失败) 全部安静而
            # 证据宇宙冻结 (连续合法空涨停日或原料边界事故同形)。复用同一
            # 日历实例计算 window_end→as_of 交易距离, ≥ 报告陈旧同款阈值出
            # 行; 落后 1 日属合法空日零噪声; 窗口早于全部会话/as_of 不在日历
            # → 安静 fail-open (报告陈旧判定照常兜底)。R190 Op1: 仅数据真相
            # 来源驱动停滞 — 旧形态请求窗不再参与 (不冒充覆盖, 见上)。
            if window_end and window_is_data_truth:
                try:
                    window_end_date = datetime.strptime(window_end, "%Y%m%d").date()
                except ValueError:
                    window_end_date = None
                if window_end_date is not None:
                    # 真实账本 window_end 常落在非交易日 (面板日期范围端点),
                    # 非交易日覆盖 ≡ 前一收盘覆盖 (语义为真): 按日历中 ≤
                    # window_end 的最后会话折算, 不因 ValueError 永久安静。
                    covered = [d for d in sessions if d <= window_end_date]
                    if covered:
                        try:
                            wdist = calendar.session_distance(covered[-1], as_of)
                        except ValueError:
                            wdist = None
                        if wdist is not None and wdist >= _FRESHNESS_STALE_SESSIONS:
                            window_stall_dist = wdist
        if dist_text is None:
            days = (as_of - report_date).days
            if days < 0 and future_anomaly:
                stale = True
                dist_text = "报告日期在今日之后（文件名或时钟异常）"
            else:
                if days < 0:
                    days = 0
                stale = days >= _FRESHNESS_STALE_DAYS_FALLBACK
                dist_text = f"陈旧 {days} 个自然日（交易日折算不可用）"

        refresh_clause = ""
        status_day = None
        if status is not None and status.get("ok") is False:
            # R139 Op2 归因因果序: fetch.error → build.error → build.skipped —
            # fetch 失败时 build 必 skipped ('fetch_failed' 泛化标签), 旧序让
            # 泛化标签截胡 status 文件里已有的可操作原因 (宿主 20260907 演练
            # 实锤: 'daily 缺 1 天 [...]' 被降级为 'fetch_failed'); _run_step
            # 成功恒 (rc, None), fetch.error ⇒ fetch 失败, 前置无语义歧义;
            # manifest 缺失形态 fetch.error=None 自然落回 build.skipped。
            detail = None
            fetch = status.get("fetch")
            if isinstance(fetch, dict):
                detail = fetch.get("error")
            build = status.get("build")
            if not detail and isinstance(build, dict):
                detail = build.get("error") or build.get("skipped")
            # R115b Op3 (G2): 不推断『昨夜』— 落盘失败/断跑残留的陈旧失败
            # status 会被谎报; 措辞携带 status 自报日期, 缺失则明语未知。
            status_day = status.get("date")
            day_text = (
                str(status_day)
                if isinstance(status_day, str) and status_day
                else "日期未知"
            )
            inner = (
                f"status {day_text}: {detail}" if detail else f"status {day_text}"
            )
            refresh_clause = f" · court 夜刷状态 失败（{inner[:160]}）"
        diag_clause = _diagnostic_failure_clause(status)
        diag_only = (
            not stale
            and not refresh_clause
            and window_stall_dist is None
            and bool(diag_clause)
        )
        if (
            not stale
            and not refresh_clause
            and not diag_clause
            and window_stall_dist is None
        ):
            return None
        parts = [f"分解报告 {report_day}（{dist_text}）"]
        if ledger_last:
            parts.append(f"触发器账本最后判定 {ledger_last}")
        if window_stall_dist is not None:
            parts.append(
                f"court 覆盖停滞 {window_stall_dist} 个交易日（最后覆盖 {window_end}）"
            )
        elif window_end:
            # R190 Op1: data 来源 → 覆盖陈述; 请求态回退 → 诚实标注不冒充。
            parts.append(
                f"court 覆盖至 {window_end}"
                if window_is_data_truth
                else f"court 请求窗至 {window_end}"
            )
        if refresh_clause and not (stale or window_stall_dist is not None):
            # R231 Op1: 夜刷失败 × 证据新鲜 — 冻结断言必须与测得的陈旧性耦合。
            # status 文件只记「最后一次夜刷运行」的结果; 夜刷外重建 (R229/R230
            # force 恢复先例) 会把报告/账本刷到晚于失败夜, 旧文案在该形态下把
            # 「陈旧 0 个交易日」读数与「恢复前证据冻结在上述日期」断言同屏
            # 渲染 (生产 20260916 实录), 训练操作员忽略告警 (R229 护栏疲劳
            # 同构)。status 自报日期早于报告日 (双方 8 位数字串才可比) →
            # 诚实归因「先于当前证据」; 日期缺失/形状非法 → 不声称超越, 只说
            # 「仍新鲜」。证据实际陈旧 (stale/停滞) 的冻结文案逐字节不变。
            superseded = (
                isinstance(status_day, str)
                and len(status_day) == 8
                and status_day.isdigit()
                and report_day > status_day
            )
            tail = (
                " — 夜刷失败先于当前证据（报告/账本已刷新），无冻结读数；"
                "夜刷链恢复以下次成功运行为准；仅披露不改变决策"
                if superseded
                else " — 夜刷失败但报告/账本仍新鲜，无冻结读数；"
                "夜刷链恢复以下次成功运行为准；仅披露不改变决策"
            )
        else:
            tail = (
                " — 失败步骤的报告/账本停留在最后成功夜，其余判定面照常刷新；"
                "仅披露不改变决策"
                if diag_only
                else " — 判定面夜刷可能中断，恢复前证据冻结在上述日期；仅披露不改变决策"
            )
        return (
            "证据新鲜度告警：" + " · ".join(parts) + refresh_clause + diag_clause + tail
        )
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None


def _render_flip_state_line(as_of) -> str | None:
    """当日逐刷新翻转状态行 (R87 Op1) — admission 噪声的日度可见性。

    R82 落地 scan_runs 逐刷新快照与 refresh_flip_summary 纯函数, 但翻转统计
    零生产消费面。admission 实际语义是跨刷新并集 (主日志 merge 保 eligible
    行 + 计划幂等存活), court 先验按单快照测量 — 这个口径差 (2026-08-20
    300009 0.595↔<0.50 事件型) 是 owner 评估强度阈值时的第一手噪声测量。
    渲染时点在 log_scan_run 之后, 统计天然含本次刷新。

    诚实边界: 并集−末次差是 admission 噪声的**代理量** (早刷新纳入但末刷新
    缺席 ≠ 全部为噪声, 如合法的晚间数据改善), 判读属 owner 评估门。
    fail-open: 工件缺失/零翻转/异常 → 整行省略, 绝不断渲染。
    """
    try:
        from src.screening.offensive.setup_output_log import (
            load_scan_runs,
            refresh_flip_summary,
        )

        runs = load_scan_runs(as_of)
    except Exception:
        return None
    if not runs:
        return None
    summary = refresh_flip_summary(runs)
    flipped = int(summary.get("flipped_candidates") or 0)
    union_gap = list(summary.get("union_minus_last_refresh") or [])
    if flipped == 0 and not union_gap:
        return None
    parts = [f"今日 {summary.get('runs')} 次刷新 · 候选 {summary.get('candidates_seen')}"]
    if flipped:
        parts.append(f"资格翻转 {flipped} 只（近阈值波动）")
    if union_gap:
        shown = "、".join(
            f"{entry.get('ticker')} {entry.get('setup')}" for entry in union_gap[:5]
        )
        more = f" 等 {len(union_gap)} 只" if len(union_gap) > 5 else ""
        parts.append(
            f"并集−末次 {len(union_gap)} 只（{shown}{more}，早刷新纳入、末刷新不再支持）"
        )
    return (
        f"逐刷新翻转：{' · '.join(parts)}"
        "（并集−末次差是 admission 噪声代理量，含合法晚间数据改善，判读属 owner 评估）"
    )


def _maturity_clause(maturity: Any, as_of: Any) -> str:
    """T+10 到期子句 (R159 Op1) — fail-open 家族: 子句省略绝不阻断持仓行.

    maturity 非 date (含 datetime 子类, R157 F-a 同款排除) / 与 as_of 日历
    算术不兼容 → 空串。days 以日历日计 (v1「剩N天」同款口径, 以 as_of 为
    基准); 过期日 (days<0) 只披露日期不显负数。
    """
    if not isinstance(maturity, date) or isinstance(maturity, datetime):
        return ""
    try:
        days = (maturity - as_of).days
    except TypeError:
        return ""
    if days == 0:
        return " 今日到期"
    if days > 0:
        return f" 到期 {maturity.month}/{maturity.day}（剩{days}天）"
    return f" 到期 {maturity.month}/{maturity.day}"


def _release_schedule_clause(
    positions: Any,
    open_exposure: Any,
    reserved_exposure: Any,
    as_of: Any,
) -> str | None:
    """到期释放日程聚合行 (R162 Op1 恢复, R164 Op1 多期扩展) — 前瞻回答「各到期
    日各释放多少敞口 / 全部敞口何时恢复出新仓」: per-row 到期子句 (R159) 只给单仓
    日期, 同日 cohort 合计、跨日复合扣减与 cap 恢复只能 operator 对持仓区逐行心算
    (0831 cohort 五仓 9/14 + 9/15 + 9/21 三期释放形态)。

    R202 Op1: ``positions`` 是 OPEN 持仓与 EXIT_PENDING 释放投影
    (``pending_exit_releases``, forced_exit_target_date 为台账持久化事实) 的
    组合 — 后者缺席时日程恰在最大释放 cohort 释放前一日失明, 且 cap 恢复
    注记挂错日期。clause 只 duck-type ``projected_exit_date``/``mark_weight``,
    对两个来源同语义生效 (含 maturity > as_of 的 overdue 排除)。

    首段保持 v1『最近到期』聚合行逐字节同款语义: 仅统计未来到期 (days>0), 最近
    到期日 cohort 合计; 其后各到期日按升序追加『；M/D 释放 N 只 / X% 敞口 → 约
    Y%』, after 按累计释放复合扣减 (待成交计划不因释放消失, 从合计扣减才诚实),
    释放侧用 mark_weight 与 mark 口径总敞口同基准。cap 注记恰出现一次, 落在首个
    降回上限的段; 无任何段恢复时落在末段 (单 cohort 场景因此与 v1 逐字节一致)。
    fail-open 家族 (R157/R158/R159/R162 同款): as_of 非 date (含 datetime 子类) /
    无未来到期 / 任一未来 cohort 的 mark_weight 或敞口非有限实数 → None, 渲染层
    省略整行, 主视图不受影响 — 守卫覆盖全部 cohort (诚实缺位优于干净 cohort 的
    局部聚合残缺数字)。
    """
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        return None
    if not isinstance(positions, (list, tuple)):
        return None
    try:
        dated: list[tuple[date, Any]] = []
        for position in positions:
            maturity = getattr(position, "projected_exit_date", None)
            if (
                isinstance(maturity, date)
                and not isinstance(maturity, datetime)
                and maturity > as_of
            ):
                dated.append((maturity, position))
        if not dated:
            return None
        weights_by_date: dict[date, list[float]] = {}
        for maturity, position in sorted(dated, key=lambda item: item[0]):
            weight = getattr(position, "mark_weight", None)
            if (
                not isinstance(weight, Real)
                or isinstance(weight, bool)
                or not math.isfinite(weight)
            ):
                return None
            weights_by_date.setdefault(maturity, []).append(float(weight))
        if not (
            isinstance(open_exposure, Real)
            and not isinstance(open_exposure, bool)
            and math.isfinite(open_exposure)
            and isinstance(reserved_exposure, Real)
            and not isinstance(reserved_exposure, bool)
            and math.isfinite(reserved_exposure)
        ):
            return None
        total_exposure = float(open_exposure) + float(reserved_exposure)
        cap_ceiling = _MAX_PORTFOLO_PCT + 1e-9
        segments: list[str] = []
        recovered = False
        cumulative_release = 0.0
        for index, (maturity, weights) in enumerate(weights_by_date.items()):
            release_pct = sum(weights)
            cumulative_release += release_pct
            after_exposure = max(0.0, total_exposure - cumulative_release)
            if index == 0:
                days = (maturity - as_of).days
                segment = (
                    f"释放日程：最近到期 {maturity.month}/{maturity.day}（剩{days}天）"
                    f"释放 {len(weights)} 只 / {release_pct:.0%} 敞口"
                )
            else:
                segment = (
                    f"；{maturity.month}/{maturity.day} "
                    f"释放 {len(weights)} 只 / {release_pct:.0%} 敞口"
                )
            segment += f" → 约 {after_exposure:.0%}"
            if not recovered and after_exposure <= cap_ceiling:
                segment += "（降回上限内，可恢复出新仓）"
                recovered = True
            segments.append(segment)
        if not recovered:
            segments[-1] += f"（仍超 {_MAX_PORTFOLO_PCT:.0%} 上限，需继续等待）"
        return "".join(segments)
    except (TypeError, ValueError, KeyError, OSError):
        return None


def _next_session_after(as_of: date) -> date | None:
    """读时刻之后的首个交易日 (披露面专用; fail-open 家族纪律).

    R208 Op1: 影子建议「次日退出」执行在下一开盘, 与按合约到期日聚合的释放
    日程存在双轨张力 — 判定「影子是否早于合约到期」需要下一开盘日。日历缺席
    /毒化 as_of/会话数据耗尽 → None (调用方省略括注, 绝不为披露猜测日期)。
    """
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        return None
    try:
        sessions = _load_authoritative_session_dates()
        if not sessions:
            return None
        from src.paper_trading.btst_trade_calendar import TradingSessionCalendar

        return TradingSessionCalendar.from_dates(sessions).next_session(as_of)
    except Exception:  # noqa: BLE001 - 披露子句绝不阻断渲染
        return None


def _signal_coverage_clause(coverage: Any) -> str | None:
    """信号覆盖行 (R217 Op1): 覆盖断层从 log-WARNING 升入报告面。

    缺失==0 是健康静默 (返回 None — 与既有输出逐字节一致, 不渲染
    "缺失 0" 常驻噪声); 形状非法 (None / recent 非正 int / bool 毒化 /
    missing 非 tuple-list / 元素非 8 位日期串 / missing>recent) fail-open
    整行省略 (R157-R159 家族纪律), 绝不阻断渲染。
    """
    try:
        if coverage is None:
            return None
        recent = coverage.recent_sessions
        missing = coverage.missing
        if type(recent) is not int or recent <= 0:
            return None
        if isinstance(missing, (str, bytes)) or not isinstance(
            missing, (tuple, list)
        ):
            return None
        items = list(missing)
        if any(
            type(item) is not str or len(item) != 8 or not item.isdigit()
            for item in items
        ):
            return None
        if len(items) > recent or not items:
            return None
    except (TypeError, AttributeError, ValueError):
        return None
    shown = ",".join(items[-10:])
    suffix = " ..." if len(items) > 10 else ""
    return (
        f"信号覆盖：最近 {recent} 个交易日缺失 {len(items)} 日"
        f" (--daily-action 未运行, 信号无法补录): {shown}{suffix}"
    )


def render_daily_action_v2(
    run: DailyActionV2Run, *, verbose: bool = False, today: date | None = None
) -> str:
    """Render the daily operator view — one track regardless of ``verbose``.

    正文永远是可读的中文业务视图: 一行「今日摘要」结论先行, 后接新计划 /
    当日成交 / 持仓退出建议 / 不可计划候选 / 生命周期事件 / 台账, 每个集合
    用统一 ``_render_section`` 渲染, 空集合显式输出「无」. 新计划区在
    ``plan_details`` 非空时每只计划附完整交易计划块 (买入价位口径 / 买入理由
    / 先验胜率赔率 / T+N 退出合约 + 失效参考价仅披露). ``verbose`` 不再
    改变正文形态, 只在末尾追加「诊断明细」区: 每行 = 代码+名称 + 持仓状态
    (浮盈亏/持有天数, 仅持有中) + 中文含义 + 执行状态; 原始 key=value 审计
    码不在终端视图重复携带 — 持久在 JSON 报告/事件日志供日志对照 —
    正文与审计是两个层, 不互相污染.

    today (R206 Op1): 「剩N天」/到期释放日程子句族的读时刻基准 — v1
    render_daily_action 同款契约: 默认 None = 真实 wall clock (生产读路径
    零接线缝: 渲染本体即读时刻语义), 测试必须显式注入, 否则日历越过夹具到期日
    后断言落空 (R90 日历漂移家族); 非 date 毒化 (datetime/str) 退化
    run.service_run.trade_date 冻结锚, 渲染保持 total。信号日事实
    (当日成交 entry==trade_date 过滤, verbose 持有天数) 仍锚 trade_date —
    前瞻剩余天数与信号日快照两角色分流, 各锚其位。
    """
    from src.screening.offensive.trade_lifecycle import FillSource
    from src.tools.tushare_api import get_stock_name

    def _label(ticker: str) -> str:
        # 与 v1 render_daily_action 同款: 查不到名就退回纯代码.
        name = get_stock_name(ticker)
        return f"{ticker} {name}" if name and name != ticker else ticker

    as_of = run.service_run.trade_date
    # 「剩N天」读时刻锚 (R206 Op1): v1 today 契约对齐 — operator 关心「从读时刻
    # 起还要等几天」, 信号日做基准会让剩N天比直觉多 2-3 天 (周日读周一到期仓
    # 显示「剩3天」实录, 9:25 竞价时点误读)。默认墙钟, 注入 date 采纳, 毒化
    # 退化冻结锚 (渲染 total, fail-open 家族)。
    read_as_of = (
        today
        if isinstance(today, date) and not isinstance(today, datetime)
        else (as_of if today is not None else _wall_clock_today())
    )
    references = dict(run.reference_prices)
    debug: list[str] = []
    # R208: 影子建议「次日退出」与释放日程 (按合约到期日聚合) 的双轨张力显形 —
    # 影子早于到期时行内括注命名 (跟随建议即提前兑现), 到期日 == 下一开盘或
    # 日历缺席 → 不括注 (无张力不虚报, fail-open)。
    shadow_next_session = _next_session_after(read_as_of)

    # candidate_not_plan_eligible 是 detect 前的数据契约拒票 (未触发; 数据事故日
    # 量级可达数百, 0715 曾 263/267) — 与 panel 日志同例折叠为一行计数, 不让
    # 契约噪声淹没可操作的拦截 (强度不足/数据过期等), 并保持漏斗算术一致
    # (命中 = 可计划 + 不可计划 中的"不可计划"必须只计触发后被拦的票).
    actionable_blocked = tuple(
        candidate
        for candidate in run.blocked_candidates
        if candidate.reason != "candidate_not_plan_eligible"
    )
    ineligible_count = len(run.blocked_candidates) - len(actionable_blocked)

    # 当日成交: 只列 signal 日当天结算的 fills — 数日前入场的仓位不误标为当日开仓.
    synthetic_trades = [
        t
        for t in run.open_positions
        if t.fill_source is FillSource.SYNTHETIC_OPEN and t.entry_date == as_of
    ]
    confirmed_trades = [
        t
        for t in run.open_positions
        if t.fill_source in {FillSource.MANUAL_CONFIRMATION, FillSource.BROKER_IMPORT}
        and t.entry_date == as_of
    ]

    # ---- 摘要行: 结论先行 ----
    # 阻断 (block_reasons) 的完整结论由 dispatcher 前置到正文之前
    # (render_readiness_block / render_run_block, 原因/影响); 摘要若再输出
    # 「⛔ + 原因」会与结论重复, 所以摘要只服务正常扫描的事件概览 (只列非零
    # 事件, 全零退化为「今日无新计划」), block 场景整段让位给 dispatcher 结论.
    summary = None
    if not run.service_run.block_reasons:
        parts: list[str] = []
        if run.plans:
            parts.append(f"新计划 {len(run.plans)} 只")
        if run.undetected_pending_plans:
            # 会话口径计数 (2026-08-20 事件): 摘要此前只陈述本次运行, 对台账里
            # 早前运行创建的待成交计划只字未提 — 与敞口行同屏互不引用.
            parts.append(f"既有待成交 {len(run.undetected_pending_plans)} 只（早前运行创建）")
        if synthetic_trades or confirmed_trades:
            parts.append(f"当日成交 {len(synthetic_trades) + len(confirmed_trades)} 笔")
        if run.service_run.exit_plans:
            parts.append(f"退出计划 {len(run.service_run.exit_plans)} 只")
        if run.service_run.completed_exits:
            parts.append(f"完成退出 {len(run.service_run.completed_exits)} 只")
        if actionable_blocked:
            parts.append(f"不可计划 {len(actionable_blocked)} 只")
        summary = " · ".join(parts) or "今日无新计划"

    lines = [f"━━━ 每日动作 · 信号日 {as_of.isoformat()}（周{_weekday_zh(as_of)}）━━━", ""]
    # regime 披露 (2026-08-18 审查项 4): regime gate 是新仓前置条件 (crisis/
    # risk_off 阻断), 此前只能从"有无计划"反推 — 危机日被阻断时 operator
    # 看不到原因. None (旧构造点不带) 时整行省略.
    if getattr(run, "regime", None):
        gate_note = (
            "（当前不阻断新仓；crisis/risk_off 信号日将阻断）"
            if run.regime == "normal"
            else "（⚠ 该 regime 阻断新仓，今日不应有新计划）"
        )
        lines.append(f"Regime：{run.regime}{gate_note}")
        lines.append("")
    # 重入邻近度披露行 (R176 Op1): d1 信号日 blip/run 形态区分 — R168 决定性
    # 对比此前只在夜刷诊断报告, 操作员在危机后首个 normal 信号日的视图与
    # 平常逐字节相同。fail-open 家族 (输入缺失/非 d1 形态整行省略),
    # 披露不是行为改变 (宪法 #2)。
    reentry_line = _render_reentry_proximity_line(run)
    if reentry_line:
        lines.append(reentry_line)
        lines.append("")
    # 止损启用条件读数行 (R157 Op1, 清单项 5): 两个启用判读输入 (连续 crisis
    # 天数 / 回撤相对 -15% 参考线余量) 的日度合取显形 — 此前分居本行 (单日
    # 标签) 与台账行 (无参考对照) 两个分离数字。fail-open 家族 (输入缺失
    # 整行省略), 披露不是行为改变 (宪法 #2)。
    stop_readiness_line = _render_stop_loss_readiness_line(run)
    if stop_readiness_line:
        lines.append(stop_readiness_line)
        lines.append("")
    # 触发器状态行 (R85 Op1): 判定面证据的日度可见性 — 账本缺失/空时
    # 整行省略 (fail-open), 与 regime 行的省略语义一致.
    trigger_line = _render_trigger_state_line()
    if trigger_line:
        lines.append(trigger_line)
        lines.append("")
    # 日层 cohort 触发器状态行 (R126 Op3): 强度族之外的另一预注册判定面 —
    # 账本缺失/空时整行省略 (fail-open), 与上方状态行同族省略语义.
    day_cohort_trigger_line = _render_day_cohort_trigger_line()
    if day_cohort_trigger_line:
        lines.append(day_cohort_trigger_line)
        lines.append("")
    # 证据新鲜度告警行 (R115 Op2): 判定面夜刷静默冻结的显式告警 — 异常
    # (陈旧 ≥2 交易日 / 昨夜刷新失败) 时出行, 正常日省略零噪声.
    freshness_line = _render_evidence_freshness_line(as_of)
    if freshness_line:
        lines.append(freshness_line)
        lines.append("")
    # 翻转状态行 (R87 Op1): 当日逐刷新口径差的披露 — 零翻转/无工件省略.
    flip_line = _render_flip_state_line(as_of)
    if flip_line:
        lines.append(flip_line)
        lines.append("")
    # 执行面缺口参考行 (R92 Op3): gap 判别证据的日度可见性 — 证据缺失时
    # 整行省略 (fail-open), 与触发器/翻转行的省略语义一致.
    gap_line = _render_gap_reference_line()
    if gap_line:
        lines.append(gap_line)
        lines.append("")
    # 先验漂移披露行 (R109 Op1): 冻结先验 vs 最新 court 证据的日度可见性 —
    # 报告缺失/损坏/未达材料阈值时整行省略 (fail-open), 同上三家省略语义.
    drift_line = _render_prior_drift_line()
    if drift_line:
        lines.append(drift_line)
        lines.append("")
    # 近期窗条件化披露行 (R149 Op3): 尾 N 信号日三读数的日度可见性 — 全窗
    # 漂移行的镜像补齐 (R149 Op1 两度登记的日报消费面), trailing_window 不可
    # 用整行省略 (fail-open 家族), 与上方各行省略语义一致.
    trailing_line = _render_trailing_window_line()
    if trailing_line:
        lines.append(trailing_line)
        lines.append("")
    # 宇宙对齐行 (R118 Op1): 证据宇宙 vs 生产宇宙对账 + realized 兑现 —
    # summary 缺失/损坏整行省略 (fail-open 家族), 与上方五行省略语义一致.
    alignment_line = _render_universe_alignment_line()
    if alignment_line:
        lines.append(alignment_line)
        lines.append("")
    # 入选质量构成行 (R114 Op3): 当日输出与 court 证据的并置 — 无 picks/
    # 证据缺失整行省略 (fail-open 家族), 与上方四行省略语义一致.
    quality_line = _render_picks_quality_line(run.plan_details)
    if quality_line:
        lines.append(quality_line)
        lines.append("")
    cohort_line = _render_day_cohort_line(run.plan_details)
    if cohort_line:
        lines.append(cohort_line)
        lines.append("")
    if summary is not None:
        lines.append(f"今日摘要：{summary}")
        lines.append("")

    # ---- 新计划 ----
    # plan_details 非空时, 每只计划首行下接完整交易计划块 (买入/理由/先验/退出);
    # 旧构造点 (DailyActionService.render 等) 不传 details, 保持单行格式.
    plan_rows: list[str] = []
    details_by_ticker = {detail.ticker: detail for detail in run.plan_details}
    auto_topn = (
        _load_auto_topn_tickers(as_of.strftime("%Y%m%d")) if details_by_ticker else set()
    )
    converge_shown = False
    # 渲染对账 join: 本次重新检出但非本次创建的计划 → 标注出身 (幂等重跑时
    # 新计划区此前不区分"新建"与"既有重新检出", 操作员无法分辨计划来源).
    created_now = {
        item.ticker for item in getattr(run.service_run, "new_plans", ())
    }
    for plan in run.plans:
        entry = ""
        if plan.planned_entry_date is not None:
            entry = (
                f"计划 {plan.planned_entry_date.month}/{plan.planned_entry_date.day}"
                f"（周{_weekday_zh(plan.planned_entry_date)}）入场"
            )
        weight = ""
        if plan.planned_weight is not None:
            weight = f"权重 {plan.planned_weight:.1%}"
        if plan.ticker not in created_now:
            entry = (entry + " " if entry else "") + "〔既有计划·本次重新检出〕"
        ref = references.get(plan.ticker)
        ref_text = _fmt_ref_price(ref)
        plan_rows.append(
            "  ".join(
                part
                for part in (
                    _pad_to(_label(plan.ticker), _LABEL_WIDTH),
                    ref_text,
                    entry,
                    weight,
                )
                if part
            )
        )
        detail = details_by_ticker.get(plan.ticker)
        if detail is not None:
            converge = plan.ticker.split(".")[0] in auto_topn
            converge_shown = converge_shown or converge
            plan_rows.extend(
                _format_plan_detail_rows(
                    detail,
                    reference_price=references.get(plan.ticker),
                    planned_entry_date=plan.planned_entry_date,
                    converge=converge,
                )
            )
        if verbose:
            debug.append(
                _debug_action_item_line(
                    plan, _pad_to(_label(plan.ticker), _LABEL_WIDTH), as_of
                )
            )
    if converge_shown:
        plan_rows.append(
            "  ⭐双信号 = 同日也在 --auto Top-N（收敛子集历史胜率更高，"
            "但 bootstrap CI[-7%,+28%] 跨 0 未达显著，勿据此加仓）"
        )
    # 先验口径脚注 (渲染一次, 不逐票重复): 样本出处来自 Distribution.provenance,
    # 执行口径参考是 BTST journal 执行重建 — 两个口径差 ~3pp 是口径差不是退化.
    prior_provenance = {
        detail.distribution.provenance
        for detail in run.plan_details
        if detail.distribution is not None and detail.distribution.provenance
    }
    if prior_provenance:
        footnote = "；".join(sorted(prior_provenance))
        if any(detail.setup == "btst_breakout" for detail in run.plan_details):
            footnote += f"；{BTST_EXECUTABLE_REFERENCE}"
        plan_rows.append(f"  先验口径：{footnote}")
    lines.extend(_render_section(f"新计划（{len(run.plans)} 只）", plan_rows))
    lines.append("")

    # ---- 既有待成交计划（本次未再检出）----
    # 台账↔扫描对账 join (2026-08-20 事件): 22:47 重跑的操作员视图对 18:09
    # 创建的计划只字未提 — "无新计划"的结论与敞口行的"待成交"同屏矛盾.
    # 此区把台账侧事实显式陈述出来: 计划仍在, 按约入场, 只是本次扫描没看见.
    if run.undetected_pending_plans:
        pending_rows: list[str] = []
        for ref in run.undetected_pending_plans:
            entry = ""
            if ref.planned_entry_date is not None:
                entry = (
                    f"计划 {ref.planned_entry_date.month}/{ref.planned_entry_date.day}"
                    f"（周{_weekday_zh(ref.planned_entry_date)}）入场"
                )
            weight = f"权重 {ref.planned_weight:.1%}" if ref.planned_weight is not None else ""
            pending_rows.append(
                "  ".join(
                    part
                    for part in (
                        _pad_to(_label(ref.ticker), _LABEL_WIDTH),
                        entry,
                        weight,
                        f"创建于 {_format_created_at(ref.created_at)}",
                    )
                    if part
                )
            )
        lines.extend(
            _render_section(
                f"既有待成交计划（{len(run.undetected_pending_plans)} 只，本次未再检出）",
                pending_rows,
            )
        )
        lines.append("")

    # ---- 当日成交 ----
    # raw_entry_price 类型是 Optional — 正常成交行恒有价, 但一行坏数据不该崩掉
    # 整个操作员视图: 缺价显式标注, 不编造也不抛 TypeError. 两渠道行恒在 (回归
    # 测试钉住的契约: 渠道标签空也显示 = "两通道都结算过且皆无", 不是冗余).
    def _fill_row(t: Any) -> str:
        price_text = f"@{t.raw_entry_price:.2f}" if t.raw_entry_price is not None else "成交价缺失"
        return f"{_pad_to(_label(t.ticker), _LABEL_WIDTH)} {price_text}"

    fill_rows: list[str] = []
    if synthetic_trades:
        fill_rows.append(f"模拟成交：{len(synthetic_trades)} 笔")
        fill_rows.extend(_fill_row(t) for t in synthetic_trades)
    else:
        fill_rows.append("模拟成交：无")
    if confirmed_trades:
        fill_rows.append(f"确认成交：{len(confirmed_trades)} 笔")
        fill_rows.extend(_fill_row(t) for t in confirmed_trades)
    else:
        fill_rows.append("确认成交：无")
    lines.extend(_render_section("当日成交", fill_rows))
    lines.append("")

    # ---- 持仓退出建议（影子, 不触发真实交易）----
    # 未实现盈亏子句 (R158 Op1): 与影子退出信号同一价格帧的 as-of 口径浮盈亏
    # (「我的仓位现在赚了还是亏了」, v1 渲染器已有需求, v2 迁移曾静默丢失)。
    # fail-open 家族纪律: 字段缺失/None/非有限 → 子句省略, 行不阻断主视图。
    # T+10 到期子句 (R159 Op1): v1 C-DAILY-ACTION-POSITION-VISIBILITY 的
    # 「到期 X (剩N天)」迁移恢复 — 同日到期 cohort (集中释放) 由此日度可见。
    shadow_rows: list[str] = []
    for trade in run.open_positions:
        label = _pad_to(_label(trade.ticker), _LABEL_WIDTH)
        advice = "建议次日退出" if trade.shadow_would_exit_next_open else "维持持有"
        if trade.shadow_would_exit_next_open and shadow_next_session is not None:
            maturity = getattr(trade, "projected_exit_date", None)
            if (
                isinstance(maturity, date)
                and not isinstance(maturity, datetime)
                and maturity > shadow_next_session
            ):
                advice += "（早于合约到期）"
        pnl = getattr(trade, "shadow_unrealized_pct", None)
        pnl_clause = ""
        if isinstance(pnl, Real) and not isinstance(pnl, bool) and math.isfinite(pnl):
            pnl_clause = f" 浮 {pnl:+.1%}"
        maturity_clause = _maturity_clause(
            getattr(trade, "projected_exit_date", None), read_as_of
        )
        shadow_rows.append(f"{label}{pnl_clause} 影子建议：{advice}{maturity_clause}")
        if verbose:
            debug.append(
                _debug_shadow_line(
                    trade, _pad_to(_label(trade.ticker), _LABEL_WIDTH), as_of
                )
            )
    lines.extend(_render_section("持仓退出建议（影子，不改变默认退出）", shadow_rows))
    lines.append("")

    # ---- gap 影子日度可见性 (R200/R201; 纯披露 宪法 #2) ----
    # 事实行 (R200, complete 装配 sidecar 计数) 与读数行 (R201, 最新 pack 报告
    # 罚分读数) 独立披露 — 一者在场即出 section, 双双缺失整节省略.
    gap_shadow_rows = [
        row for row in (run.gap_shadow_line, _gap_shadow_reading_line()) if row
    ]
    if gap_shadow_rows:
        lines.extend(
            _render_section("gap 影子（前向证据 · 纯披露）", gap_shadow_rows)
        )
        lines.append("")

    # ---- 不可计划候选 ----
    # 强度不足的候选附分量下钻行 (哪个维度拖累了强度); 其他原因中文表已够
    # 清楚, 保持单行. 节后的扫描漏斗行回答"为什么只有这几只".
    blocked_rows: list[str] = []
    for candidate in actionable_blocked:
        label = _pad_to(_label(candidate.ticker), _LABEL_WIDTH)
        if candidate.reason == "trigger_strength_below_threshold":
            gap = max(0.0, _MIN_TRIGGER_STRENGTH - candidate.trigger_strength)
            reason_text = (
                f"触发强度不足（{candidate.trigger_strength:.2f} < "
                f"{_MIN_TRIGGER_STRENGTH:.2f} 阈值，差 {gap:.2f}）"
            )
        else:
            reason_text = _block_reason_zh(candidate.reason)
        blocked_rows.append(
            f"{label} {_fmt_ref_price(candidate.reference_price)}  原因：{reason_text}"
        )
        if candidate.reason == "trigger_strength_below_threshold":
            breakdown = _format_strength_breakdown(candidate.metadata)
            if breakdown:
                blocked_rows.append(breakdown)
        if verbose:
            debug.append(
                f"{_pad_to(_label(candidate.ticker), _LABEL_WIDTH)}  "
                f"不可计划：{_block_reason_zh(candidate.reason)}"
            )
    lines.extend(
        _render_section(f"不可计划候选（{len(actionable_blocked)} 只）", blocked_rows)
    )
    if ineligible_count:
        lines.append(f"  另：{ineligible_count} 只不具备计划资格（数据契约拒票，未触发信号，已从明细折叠）")
    lines.append("")

    # ---- 容量拦截 (计划层) ----
    # 2026-08-18 审查项 1: 行业集中/组合敞口/单票上限拦截此前在 service 层是裸
    # continue — 强度达标的候选从漏斗里凭空消失 (命中 ≠ 可计划 + 不可计划).
    # 上限决定买什么, 不决定看什么: 每只被拦候选留痕 + 原因披露, 仓位释放后
    # operator 可自行判断是否还有次日机会. 空集时不渲染 (无信息量).
    capacity_skipped = tuple(run.capacity_skipped or ())
    if capacity_skipped:
        capacity_rows: list[str] = []
        for skip in capacity_skipped:
            label = _pad_to(_label(skip.ticker), _LABEL_WIDTH)
            capacity_rows.append(
                f"{label} {_fmt_ref_price(references.get(skip.ticker))}  原因：{skip.detail}"
            )
            if verbose:
                debug.append(
                    f"{_pad_to(_label(skip.ticker), _LABEL_WIDTH)}  "
                    f"容量拦截：{skip.detail}"
                )
        lines.extend(
            _render_section(f"容量拦截（{len(capacity_skipped)} 只）", capacity_rows)
        )
        lines.append("")

    # ---- 扫描漏斗: 未命中票从来不是候选, 漏斗把沉默的大多数变成数字 ----
    # 算术闭合 (2026-08-18): 命中 = 可计划 + 不可计划 + 容量拦截 — 第三项
    # 此前缺失, 13 命中只交代 7 只的操作员不可复核算不出来.
    if run.funnel is not None:
        capacity_suffix = ""
        if capacity_skipped:
            reason_counts: dict[str, int] = {}
            for skip in capacity_skipped:
                reason_counts[skip.reason] = reason_counts.get(skip.reason, 0) + 1
            reason_zh = {
                "industry_concentration": "行业",
                "portfolio_cap": "敞口",
                "ticker_cap": "单票",
            }
            parts = " · ".join(
                f"{reason_zh.get(reason, reason)} {count}"
                for reason, count in reason_counts.items()
            )
            capacity_suffix = f" · 容量拦截 {len(capacity_skipped)} 只（{parts}）"
        # 闭合格式 (2026-08-23): 宇宙→扫描的差额显式分解 (验证拒绝/永久排除/
        # 数据拒绝), 漏斗算术可复核算得出来; universe 为 None 的旧构造点退化为
        # 旧格式.
        if run.funnel.universe is not None:
            # R191 Op1 计数走 getattr 回退: ScanFunnel 恒有字段 (默认 0),
            # 旧 duck-type 对象缺字段时按 0 呈现不崩 (与 detect_miss_stages 同纪律).
            funnel_head = (
                f"扫描漏斗：宇宙 {run.funnel.universe} 只"
                f" → 验证拒绝 {run.funnel.verify_blocked} · 永久排除 {run.funnel.excluded_permanent}"
                f" · 数据拒绝 {run.funnel.data_rejected}"
                f" · 就绪拦截 {getattr(run.funnel, 'readiness_excluded', 0)}"
                f" · 计划不合格 {getattr(run.funnel, 'not_plan_eligible', 0)}"
                f" → 扫描 {run.funnel.scannable} 只 → 涨幅≥9.5% {run.funnel.prefilter_passed} 只 → "
                f"命中 {run.funnel.hits} 只 → 可计划 {len(run.plans)} 只 · "
                f"不可计划 {len(actionable_blocked)} 只{capacity_suffix}"
            )
        else:
            funnel_head = (
                f"扫描漏斗：扫描 {run.funnel.scannable} 只 → 涨幅≥9.5% {run.funnel.prefilter_passed} 只 → "
                f"命中 {run.funnel.hits} 只 → 可计划 {len(run.plans)} 只 · "
                f"不可计划 {len(actionable_blocked)} 只{capacity_suffix}"
            )
        lines.append(funnel_head)
        # per-condition 分桶 (R80 Op2): 只列非零桶, "涨幅≥9.5% → 命中" 之间不再
        # 是黑箱 — 普跌分发日 C2 全挡、行业弱势日 C3 全挡自解释 (0828 取证曾只能
        # 手工复现检测路径).
        buckets = getattr(run.funnel, "detect_miss_stages", None) or {}
        if buckets:
            parts = " · ".join(
                f"{stage} {n}" for stage, n in sorted(buckets.items()) if n
            )
            lines.append(f"  未命中分桶：{parts}")
        # R191 Op1: 就绪门拦截分桶 — 拦截原因自解释, 与未命中分桶同纪律
        # (只列非零桶; 旧 duck-type 对象缺字段时省略整行).
        readiness_buckets = getattr(run.funnel, "readiness_miss_stages", None) or {}
        if readiness_buckets:
            readiness_parts = " · ".join(
                f"{stage} {n}"
                for stage, n in sorted(readiness_buckets.items())
                if n
            )
            lines.append(f"  就绪拦截分桶：{readiness_parts}")
        lines.append("")

    # ---- 信号覆盖: 覆盖断层从 log-WARNING 升入报告面 (R217 Op1; 纯披露) ----
    # 9:25 决策面必须能看到扫描宇宙完整性 — 缺失日 setup 信号永久丢失.
    # 健康日 (缺失 0) / coverage None / 形状非法 → 零行, 与既有输出逐字节一致.
    coverage_clause = _signal_coverage_clause(getattr(run, "signal_coverage", None))
    if coverage_clause:
        lines.append(coverage_clause)
        lines.append("")

    # ---- 排除名单可见性 (2026-08-23 Item 5): 配置不是隐形政策 ----
    # EXTRA_EXCLUDED_TICKERS 从扫描宇宙里静默删票, 输出零体现 — 与"配置不是
    # 权限"的宪法精神冲突. 非空时必须陈述.
    from src.tools.ashare_board_utils import extra_excluded_tickers

    extra_excluded = extra_excluded_tickers()
    if extra_excluded:
        shown = ",".join(sorted(extra_excluded))
        if len(shown) > 80:
            shown = shown[:80] + "…"
        lines.append(
            f"排除名单：EXTRA_EXCLUDED_TICKERS 生效 {len(extra_excluded)} 只（{shown}）— 不参与扫描"
        )
        lines.append("")

    # ---- 生命周期事件 ----
    lifecycle_sections = (
        ("跳过计划", run.service_run.skipped_plans),
        ("退出计划", run.service_run.exit_plans),
        ("延迟退出", run.service_run.deferred_exits),
        ("完成退出", run.service_run.completed_exits),
    )
    for title, items in lifecycle_sections:
        if not items:
            continue
        rows: list[str] = []
        for item in items:
            # 到期子句仅「退出计划」区 (R159 Op2 F-a): day-9/10 退出窗口的
            # 日期可见性; 延迟退出延期后日期不可靠, 其余区无日期语义。
            clause = ""
            if title == "退出计划":
                clause = _maturity_clause(
                    getattr(item, "target_exit_date", None), read_as_of
                )
            rows.append(f"{_pad_to(_label(item.ticker), _LABEL_WIDTH)}{clause}")
            if verbose:
                debug.append(
                    _debug_action_item_line(
                        item, _pad_to(_label(item.ticker), _LABEL_WIDTH), as_of
                    )
                )
        lines.extend(_render_section(f"{title}（{len(items)}）", rows))
        lines.append("")

    # ---- 台账 ----
    valuation = run.service_run.valuation
    stale = f" 数据过期 {len(valuation.stale_tickers)} 只" if valuation.stale_tickers else ""
    lines.append(
        f"台账：净值 {valuation.nav:,.0f} · 峰值 {valuation.peak:,.0f} · "
        f"回撤 {_format_drawdown(valuation.drawdown)}{stale}"
    )
    # 敞口披露 (2026-08-18 审查项 4, v1 有 v2 曾丢): 今日敞口约束是否 binding
    # 直接决定强度达标的候选会不会被拦 (见容量拦截区) — 不显示时 operator
    # 无从知道 603110 型候选消失的原因. reserved 含全部待成交计划 (跨信号日).
    open_exposure = getattr(run.service_run, "open_exposure", None)
    reserved_exposure = getattr(run.service_run, "reserved_exposure", None)
    if open_exposure is not None and reserved_exposure is not None:
        total_exposure = open_exposure + reserved_exposure
        at_cap = " ⚠达上限" if total_exposure >= _MAX_PORTFOLO_PCT - 1e-9 else ""
        lines.append(
            f"敞口：持仓 {open_exposure:.0%} + 待成交计划 {reserved_exposure:.0%} "
            f"= {total_exposure:.0%} / {_MAX_PORTFOLO_PCT:.0%} 上限{at_cap}"
        )
        # 到期释放日程聚合行 (R162 Op1): 敞口行的前瞻补全 — 当前约束何时松开.
        # R202 Op1: 与 pending_exit_releases (EXIT_PENDING 持仓的 forced 退出
        # cohort) 组合消费 — forced 是台账持久化事实, 比日历推导的 projected
        # 更确定; 排除它则恰在最大释放 cohort 释放前一日失明 (9/11 实录).
        release_clause = _release_schedule_clause(
            (*run.open_positions, *run.pending_exit_releases),
            open_exposure,
            reserved_exposure,
            read_as_of,
        )
        if release_clause:
            lines.append(release_clause)

    # ---- verbose 诊断区: 中文业务行 (原始码持久在 JSON 报告/事件日志) ----
    if run.service_run.block_reason and verbose:
        debug.append(f"运行阻断：{_run_block_reason_zh(run.service_run.block_reason)}")
    if run.service_run.block_reasons and verbose:
        debug.append(
            f"运行阻断：{'；'.join(_run_block_reason_zh(code) for code in run.service_run.block_reasons)}"
        )
    if run.service_run.blocked_tickers and verbose:
        debug.append(f"manifest 拦截票：{','.join(run.service_run.blocked_tickers)}")
    if run.service_run.ticker_gate_blocks and verbose:
        debug.append("manifest 门控拦截")
        debug.extend(
            f"  {_pad_to(_label(block.ticker), _LABEL_WIDTH)}  "
            f"{'；'.join(_DEBUG_GATE_REASON_ZH.get(reason, reason) for reason in block.reasons)}"
            for block in run.service_run.ticker_gate_blocks
        )
    if verbose and debug:
        lines.append("")
        lines.append("──────────────────── 诊断明细（--verbose）────────────────────")
        lines.extend(f"  {d}" for d in debug)

    return "\n".join(lines)


def _load_prices_for_ticker(ticker: str, report_date: str) -> pd.DataFrame:
    """加载 ticker 价格 (tushare 优先, 含报告日前的历史)。"""
    cutoff = pd.to_datetime(str(report_date).replace("-", ""), format="%Y%m%d", errors="coerce")
    cache = Path("data/price_cache") / f"{ticker}.csv"
    if cache.exists():
        df = pd.read_csv(cache, dtype={"date": str})
        df["date"] = pd.to_datetime(df["date"])
        if pd.notna(cutoff):
            df = df[df["date"] <= cutoff]
        return df.sort_values("date").reset_index(drop=True)
    # 拉取 (tushare)
    from src.tools.tushare_api import get_tushare_token

    token = get_tushare_token()
    if not token:
        return pd.DataFrame()
    import tushare as ts

    pro = ts.pro_api(token=token)
    suffix = ".SZ" if ticker.startswith(("0", "3")) else ".SH"
    raw = pro.daily(ts_code=f"{ticker}{suffix}", start_date="20200101", end_date=report_date)
    if raw is None or len(raw) == 0:
        return pd.DataFrame()
    df = (
        pd.DataFrame(
            {
                "date": pd.to_datetime(raw["trade_date"], format="%Y%m%d"),
                "close": raw["close"].astype(float),
                "open": raw["open"].astype(float),
                "high": raw["high"].astype(float),
                "low": raw["low"].astype(float),
                "pct_change": raw["pct_chg"].astype(float),
            }
        )
        .sort_values("date")
        .reset_index(drop=True)
    )
    cache.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_csv(cache, df)
    if pd.notna(cutoff):
        df = df[df["date"] <= cutoff]
    return df


def _record_gap_shadow_advisory(
    tracker: PaperTracker,
    as_of: str,
    price_loader: Any,
    authoritative_sessions: tuple[date, ...] | None = None,
) -> None:
    """gap 前向影子事实记录 (宪章杠杆 A; 纯披露 宪法 #2) — advisory 绝不阻断.

    影子记录是研究事实面, 不是交易证据面: 任何失败 (journal 损坏/日历未就绪/
    IO 异常) 只降级为 warning 日志, 信号生成与交易流程照常 —— 与 setup_output_log
    (计划证据面, 写失败阻断 rc13) 的纪律分域。
    """
    try:
        sessions = authoritative_sessions or _load_authoritative_session_dates()
    except Exception:  # noqa: BLE001 - advisory: 日历未就绪时 gap 记录按重试语义跳过
        logger.debug("gap_shadow: 权威会话日历不可用, 本次影子记录全部按重试处理", exc_info=True)
        sessions = ()
    try:
        from src.screening.offensive.gap_shadow import t1_session_resolver

        tracker.record_open_gap_shadow(
            str(as_of),
            price_loader=price_loader,
            t1_session_of=t1_session_resolver(sessions),
        )
    except Exception:  # noqa: BLE001 - 纯披露基础设施绝不阻断交易流程
        logger.warning("gap_shadow 记录失败 (advisory, 不阻断)", exc_info=True)


def generate_daily_action(
    report_path: Path | str | None = None,
    tracker: PaperTracker | None = None,
    tickers_to_scan: int = 30,
    *,
    use_data_fetcher: Any = None,
    price_loader: Any = None,
    scan_mode: str = "full_market",
    end_date: str | None = None,
    legacy_persistence: bool = True,
    legacy_capacity: bool = True,
    authoritative_sessions: tuple[date, ...] | None = None,
) -> list[DailyAction]:
    """生成今日机械动作。

    流程:
    1. 确定 trade_date + regime (full_market: price_cache 最新日; report: 报告日期)
    2. **先平到期仓位 + 回填 realized P&L** (驱动 drawdown, 保证熔断基于最新 nav)
    3. drawdown 熔断检查 (决定是否允许新仓)
    4. 扫描候选 ticker, 对每个跑所有已验证 setup 的 detect
    5. 命中票查对应 known_distribution → Kelly 仓位
    6. 风险计划 (止损 + 时间退出 + 失效条件)
    7. 写入 paper journal

    Args:
        scan_mode: "full_market" (默认, 扫 price_cache 全市场 302 ticker) 或
            "report" (读 --auto 报告的 top-N 候选, 旧模式, 测试兼容)
        use_data_fetcher: ``(ticker, start, end) -> [{"time", "close"}, ...]`` 注入
            seam, 传给 close_matured 取 T+N 收益 (测试用, 对齐 recommendation_tracker)
        price_loader: ``(ticker, report_date) -> DataFrame`` 注入 seam, 传给
            close_matured 读 low 序列检测止损触发 (测试用)
        end_date: 显式信号日覆盖 (YYYYMMDD 或 YYYY-MM-DD). 仅 full_market 模式生效;
            非空时跳过 price_cache 探测, 直接用指定日期 + regime_history 标签.
            传入已过买入窗口的旧日期会触发 _missed_entry_window_reason 保护 (设计如此).
    """
    if tracker is None:
        tracker = PaperTracker()
    _load_prices = price_loader if price_loader is not None else _load_prices_for_ticker
    tracker.last_action_stale_reason = ""

    # 1. 确定 trade_date + regime + 候选 ticker 列表
    if scan_mode == "report":
        # 旧模式: 读 --auto 报告 (测试兼容)
        if report_path is None:
            from src.screening.consecutive_recommendation import resolve_report_dir
            from src.screening.data_quality_audit import _find_latest_report

            latest = _find_latest_report(resolve_report_dir())
            if latest is None:
                return []
            report_path = latest
        with open(report_path, encoding="utf-8") as f:
            report = json.loads(f.read())
        trade_date = str(report.get("date", ""))
        recs = report.get("recommendations", [])[:tickers_to_scan]
        scan_tickers = [str(rec.get("ticker", "")) for rec in recs if rec.get("ticker")]
        regime = str(report.get("market_state", {}).get("regime_gate_level", "normal"))
    else:
        # full_market: 全市场扫描 (不依赖 --auto 报告的 score_b 候选池)
        if end_date:
            # 显式 --end-date 覆盖: 跳过 price_cache 探测 + 17:00 guard, 直接用指定日期
            trade_date = _compact_trade_date(end_date)
            regime = _regime_from_history(trade_date)
        else:
            if legacy_persistence:
                trade_date, regime = _resolve_trade_date_and_regime()
            else:
                trade_date, regime = _resolve_trade_date_and_regime(
                    wall_clock_guard=False
                )
        tracker.last_action_trade_date = trade_date
        latest_report_date = _latest_auto_report_date()
        sessions = authoritative_sessions or _load_authoritative_session_dates()
        report_compact = _compact_trade_date(latest_report_date)
        report_date_value = (
            datetime.strptime(report_compact, "%Y%m%d").date()
            if report_compact
            else None
        )
        eligible_report_sessions = (
            [session for session in sessions if session <= report_date_value]
            if report_date_value
            else []
        )
        latest_report_trade_date = (
            max(eligible_report_sessions).strftime("%Y%m%d")
            if eligible_report_sessions
            else ""
        )
        if latest_report_trade_date and trade_date and latest_report_trade_date > trade_date:
            tracker.last_action_stale_reason = f"price_cache 最新交易日 {trade_date} 落后于最新 --auto 报告交易日 {latest_report_trade_date}; " "为避免使用过期信号, 本次不输出新 BUY"
            tracker.close_matured(trade_date, use_data_fetcher=use_data_fetcher, price_loader=_load_prices)
            return []
        missed_window_reason = (
            _missed_entry_window_reason(trade_date)
            if legacy_persistence
            else _missed_entry_window_reason(
                trade_date, sessions=authoritative_sessions
            )
        )
        if missed_window_reason:
            tracker.last_action_stale_reason = missed_window_reason
            tracker.close_matured(trade_date, use_data_fetcher=use_data_fetcher, price_loader=_load_prices)
            return []
        all_cache_tickers = sorted(p.stem for p in Path("data/price_cache").glob("*.csv"))
        # 永久排除票 (退市/数据残缺, 如 000004): 残留 csv 会被 glob 拾起,
        # 每天以 industry_data_missing 进"不可计划候选"制造噪声. 在此根除.
        if any(is_excluded_ticker(t) for t in all_cache_tickers):
            all_cache_tickers = [t for t in all_cache_tickers if not is_excluded_ticker(t)]
        # ST 过滤 (安全: --auto 候选池在 Layer A 过滤 ST, full_market 直扫需独立过滤)
        st_tickers = _load_st_tickers()
        if st_tickers:
            excluded = [t for t in all_cache_tickers if t in st_tickers]
            if excluded:
                logger.info("full_market 扫描排除 %d 只 ST 股: %s", len(excluded), excluded[:5])
            scan_tickers = [t for t in all_cache_tickers if t not in st_tickers]
        else:
            scan_tickers = all_cache_tickers
        recs = []  # report 模式专用

    tracker.last_action_trade_date = trade_date
    tracker.last_action_regime = regime

    # 信号覆盖断层哨点 (对抗审查 BUG-1, 2026-08-17): 当次处理的信号日之前若有交易日
    # 无 setup_output_log, 说明 --daily-action 曾断跑 — 醒目披露, advisory 不阻断.
    # full_market 模式 (生产路径) 才检查; report 模式是 legacy/测试路径.
    if scan_mode == "full_market":
        try:
            from src.screening.offensive.setup_output_log import (
                warn_missing_signal_log_sessions,
            )

            warn_missing_signal_log_sessions(before=trade_date)
        except Exception:  # noqa: BLE001 - advisory, 绝不阻断信号生成
            logger.debug("信号覆盖断层检查失败 (advisory)", exc_info=True)

    # 2. 先平到期仓位 + 回填 realized P&L → 驱动 drawdown (闭环核心)
    tracker.close_matured(trade_date, use_data_fetcher=use_data_fetcher, price_loader=_load_prices)

    # 2b. gap 前向影子事实记录 (宪章杠杆 A; 纯披露 — advisory 绝不阻断信号生成)
    _record_gap_shadow_advisory(tracker, trade_date, _load_prices, authoritative_sessions)

    # 3. drawdown 熔断
    dd_action = tracker.drawdown_action()
    if dd_action == "liquidate":
        return []

    # 4. 资金流 store
    from src.screening.offensive.data.fund_flow_store import FundFlowStore

    store = FundFlowStore(cache_dir="data/fund_flow_cache/")

    # 5. 预加载每个已验证 setup 的 known_distribution (跳过被 DAILY_ACTION_DISABLED_SETUPS 暂停的)
    # OversoldBounce 默认暂停: 2026 实测 E[r]≈0 (crisis 亏钱), 避免占用仓位/资金流配额.
    # 可设 DAILY_ACTION_DISABLED_SETUPS=none 恢复 (补全历史数据重跑后再决定去留).
    disabled_setups = _env_setup_disable_list()
    setup_configs = []
    for name, cls, horizon in _VERIFIED_SETUPS:
        if name in disabled_setups:
            logger.info("setup %s 已通过 DAILY_ACTION_DISABLED_SETUPS 暂停, 跳过", name)
            continue
        dist = get_known_distribution(name, horizon)
        if dist is None:
            logger.warning("无 %s T+%d 已知分布, 跳过该 setup", name, horizon)
            continue
        setup_configs.append((name, cls(), horizon, dist))
    if not setup_configs:
        logger.warning("无任何已验证 setup 的 known_distribution, --daily-action 无法出信号")
        return []

    needs_industry_day_pct = any(name == "btst_breakout" for name, *_rest in setup_configs)
    industry_day_pct_by_ticker = _load_industry_day_pct_by_ticker(trade_date, scan_tickers) if needs_industry_day_pct else {}

    # 加载 ticker→行业映射 (供行业集中度限制用)
    _ticker_industry_map = _load_ticker_to_industry_from_snapshots(scan_tickers) if scan_tickers else {}

    # C-HELD-DEDUP: 排除已开仓 ticker, 防止"仓位释放后买以下候选"里出现当前已持有的票
    # (重复检测: 同一涨停日对已持仓票同样触发 setup, 不去重则 operator 看到候选即已持仓).
    held_tickers: set[str] = {str(p["ticker"]) for p in tracker.open_positions_detail()} if tracker else set()

    ranked_candidates: list[tuple[float, float, float, int, DailyAction]] = []
    for ticker in scan_tickers:
        if not ticker:
            continue
        if ticker in held_tickers:
            logger.debug("ticker %s 已持仓, 跳过候选检测 (去重)", ticker)
            continue
        prices = _load_prices(ticker, trade_date)
        if prices is None or len(prices) == 0:
            continue

        if not legacy_persistence and not _price_frame_is_fresh(prices, trade_date):
            terminal_close = prices.iloc[-1].get("close", 0.0)
            reference_price = (
                float(terminal_close) if pd.notna(terminal_close) else 0.0
            )
            tracker.last_scanner_blocks.append(
                BlockedCandidate(ticker, "stale_price_cache", reference_price)
            )
            continue

        last_row = prices.iloc[-1]
        pct = float(last_row.get("pct_change", 0.0) or 0.0)

        # 快速预过滤: 只有涨停日 (pct >= 9.5) 或超跌日才需要读 fund_flow.
        # 效率优化: 78%+ 的 ticker 不是涨停日, 跳过昂贵的 fund_flow CSV 读取.
        # 超跌判定用 pct_change 链式复合 (除权免疫); 链条断裂时不跳过 (交给 detect 判定).
        drop30 = chained_return_pct(prices, len(prices) - 31, len(prices) - 1) if len(prices) >= 31 else None
        needs_flow = pct >= 9.5 or (len(prices) >= 31 and (drop30 is None or drop30 <= -20))
        flow_records = store.get_range(ticker, "20200101", trade_date) if needs_flow else []

        # 对每个已验证 setup 跑 detect
        for setup_name, setup_obj, horizon, known_dist in setup_configs:
            # 快速预过滤 (避免对全量 ticker 跑慢 detect).
            # 用主板下限 9.5% 故意宽松: 它是所有板块涨停的公共下限 (科创/创业 20%,
            # 北交所 30% 都 ≥9.5%), 保证不漏任何潜在涨停股; 真正的板块自适应阈值
            # (limit_up_pct_for_ticker) 在 setup.detect 里按 ticker 精确判定.
            if setup_name == "btst_breakout" and pct < 9.5:
                continue  # BTST 只看涨停日
            if setup_name == "oversold_bounce":
                # OversoldBounce: 近30日跌幅需>20% (否则 detect 必 miss)
                # 与 detect 同口径: pct_change 链式复合 (除权免疫); 链条断裂放行给 detect.
                if len(prices) < 31:
                    continue
                drop30 = chained_return_pct(prices, len(prices) - 31, len(prices) - 1)
                if drop30 is not None and drop30 > -20:
                    continue

            industry_pct = industry_day_pct_by_ticker.get(ticker) if setup_name == "btst_breakout" else 0.0
            ctx = {
                "prices": prices,
                "fund_flow_records": flow_records,
                "industry_day_pct": industry_pct,
                "regime": regime,
            }
            result = setup_obj.detect(ticker, trade_date, ctx)
            if not result.hit:
                if scan_mode == "report":
                    tracker.record_skip(trade_date, ticker, setup_name, horizon, reasoning=f"未触发 (pct={pct:.1f}%)")
                continue

            # regime gate: 信号日 crisis/risk_off 不开新仓 (与 snapshot 路径同语义).
            # 放在仓位计算前 — 被闸票不进 ranked, render 的 blocked 由门循环统一披露.
            if regime in _REGIME_GATE_BLOCK_REGIMES:
                if scan_mode == "report":
                    tracker.record_skip(trade_date, ticker, setup_name, horizon, reasoning=f"regime 闸阻断 ({regime})")
                continue

            # 仓位计算: per-setup 上限 × drawdown 降仓 × trigger_strength 调节.
            # 简化: BTST Kelly f*=5.35 永远触顶 → 直接用 setup_max_pct, 去掉装饰性 Kelly 计算.
            # trigger_strength (新 alpha ranker: weekday+board+depth) 调节强弱信号仓位.
            setup_max_pct = _MAX_POSITION_PCT_BY_SETUP.get(setup_name, _MAX_POSITION_PCT)
            drawdown_factor = 0.5 if dd_action == "decrease" else 1.0
            strength_factor = max(0.3, min(1.0, float(result.trigger_strength)))
            kelly_pct = setup_max_pct * drawdown_factor * strength_factor
            if kelly_pct <= 0:
                if scan_mode == "report":
                    tracker.record_skip(trade_date, ticker, setup_name, horizon, reasoning="仓位为 0")
                continue

            # 风险计划 (止损基于盘整区底部, 物理结构自适应)
            # btst_breakout 在 metadata 中传入 range_based_stop_pct (基于 20 日最低价)
            range_stop = result.metadata.get("range_based_stop_pct") if result.metadata else None
            hard_stop_override = range_stop if range_stop is not None else -0.08
            risk = build_risk_plan(
                invalidation_condition=result.invalidation_condition,
                avg_loss=known_dist.avg_loss,
                natural_horizon=horizon,
                setup_name=setup_name,
                hard_stop_pct=hard_stop_override,
            )
            entry_price = float(last_row["close"])
            soft_stop_price = entry_price * (1 + risk.stop_loss_pct)
            hard_stop_price = entry_price * (1 + risk.hard_stop_pct)
            dist_summary = f"n={known_dist.n} winrate={known_dist.winrate:.0%} " f"cv={known_dist.convexity_ratio:.2f} E=+{known_dist.expected_return:.1%}"

            action = DailyAction(
                ticker=ticker,
                setup=setup_name,
                action="BUY",
                kelly_pct=kelly_pct,
                entry_price=entry_price,
                soft_stop=soft_stop_price,
                hard_stop=hard_stop_price,
                time_exit=risk.time_exit,
                invalidation_condition=result.invalidation_condition,
                distribution_summary=dist_summary,
                reasoning=f"{setup_name} T+{horizon} 命中; 仓位 {kelly_pct:.1%}; regime={regime}; drawdown={dd_action}",
                trigger_strength=float(result.trigger_strength),
                degraded=bool(getattr(result, "degraded", False)),
                degradation_reason=str(getattr(result, "degradation_reason", "") or ""),
            )
            ranked_candidates.append(
                (
                    float(result.trigger_strength),
                    horizon,
                    action,
                )
            )
            break  # 同票只取第一个命中的 setup (避免重复仓位)

    # 简化排序: 只按 trigger_strength 降序 (旧 4 键排序中 expected_return/convexity
    # 是同一 setup 的常量先验, 零区分度). trigger_strength 现在是真正的 alpha ranker.
    ranked_candidates.sort(
        key=lambda item: (
            -item[0],
            item[2].ticker,
        )
    )

    actions: list[DailyAction] = []
    # C-PORTFOLIO-CAP (20260710): 组合上限必须计入已开仓位 (T+10 跨日持仓).
    # 此前 portfolio_position_used 每次 run 从 0 起算 → 真实敞口峰值 260% (26 仓),
    # 61 天超 60% 上限. 现从 open_exposure 起算 (默认), 让 "组合 ≤ 60%" 真正按组合执行.
    # DAILY_ACTION_ENFORCE_OPEN_CAP=false 时恢复旧 per-run 行为 (逃生口).
    portfolio_position_used = float(getattr(tracker.state, "open_exposure", 0.0) or 0.0) if _enforce_open_cap() else 0.0

    # 行业集中度控制: 同一信号日同一行业最多 2 个仓位.
    # 回测验证: 集中日(≥50%同行业)平均收益 +6.3% vs 分散日 +9.7% (差 3.4pp).
    # 最差日全部是高度集中的 (通信 4/6, 有色 4/6). 限制集中度降低尾部风险.
    industry_count_today: dict[str, int] = {}
    _MAX_PER_INDUstry_DAILY = 2

    # 被风控过滤的候选 (按强度已排序). 单一真相源:
    #   - render 计数总述用 len(blocked_candidates)
    #   - render 明细列表直接遍历 blocked_candidates
    # 旧实现同时维护 cap_blocked_count (int) + blocked_candidates (list), 两者永远相等 → 冗余.
    blocked_candidates: list[DailyAction] = []

    for idx, (_trigger_strength, horizon, action) in enumerate(ranked_candidates):
        # 最低 trigger_strength 过滤: 去掉 ranker 底部信号 (Mon+SZmain 等).
        # NaN guard: setup 契约返回 float, 但除零/log(0) 等可能产生 NaN.
        # Python 中 NaN < threshold 永远为 False, 必须用 math.isnan 显式拦截.
        ts = action.trigger_strength
        if math.isnan(ts) or ts < _MIN_TRIGGER_STRENGTH:
            action.block_reason = f"强度 {ts:.2f} < {_MIN_TRIGGER_STRENGTH:.2f} 阈值" if not math.isnan(ts) else f"强度 NaN (setup 计算异常), 阈值 {_MIN_TRIGGER_STRENGTH:.2f}"
            blocked_candidates.append(action)
            continue

        # 最低入场价过滤: 低价股 (<3 元) 尾部亏损严重 (002217 @2.61 → -35.6%)
        if action.entry_price < _MIN_ENTRY_PRICE:
            action.block_reason = f"价格 {action.entry_price:.2f} < {_MIN_ENTRY_PRICE:.1f} 元下限"
            blocked_candidates.append(action)
            continue

        # 行业集中度限制
        ticker_industry = _ticker_industry_map.get(action.ticker, "unknown")
        if legacy_capacity and industry_count_today.get(ticker_industry, 0) >= _MAX_PER_INDUstry_DAILY:
            action.block_reason = f"行业集中 ({ticker_industry} 已 {_MAX_PER_INDUstry_DAILY} 仓)"
            blocked_candidates.append(action)
            continue

        kelly_pct = action.kelly_pct
        if legacy_capacity and portfolio_position_used + kelly_pct > _MAX_PORTFOLO_PCT:
            kelly_pct = max(0.0, _MAX_PORTFOLO_PCT - portfolio_position_used)
        if kelly_pct <= 0:
            # 剩余敞口不够 → 本候选及之后全部因敞口上限被跳过.
            for _ts, _h, rem_action in ranked_candidates[idx:]:
                rem_action.block_reason = f"敞口 {portfolio_position_used:.0%} 达 {_MAX_PORTFOLO_PCT:.0%} 上限"
                blocked_candidates.append(rem_action)
            break

        action.kelly_pct = kelly_pct
        action.reasoning = f"{action.setup} T+{horizon} 命中; 仓位 {kelly_pct:.1%}; regime={regime}; drawdown={dd_action}"
        actions.append(action)
        portfolio_position_used += kelly_pct
        industry_count_today[ticker_industry] = industry_count_today.get(ticker_industry, 0) + 1

        if legacy_persistence:
            tracker.record_buy(
                trade_date=trade_date,
                ticker=action.ticker,
                setup=action.setup,
                horizon=horizon,
                entry_price=action.entry_price,
                kelly_pct=kelly_pct,
                soft_stop=action.soft_stop,
                hard_stop=action.hard_stop,
                invalidation=action.invalidation_condition,
                reasoning=action.reasoning,
                trigger_strength=action.trigger_strength,
                degraded=action.degraded,
            )

    # C-DAILY-ACTION-POSITION-VISIBILITY: 暴露被风控过滤的候选 (按强度已排序),
    # 让 operator 看到"今日哪些票可交易" — 上限决定买什么, 不决定看什么.
    # blocked_candidates 只含被过滤的候选 (未买入), 不含已录入 actions 的候选.
    # C-PORTFOLIO-CAP: 暴露组合敞口状态供 render 披露 (operator 须看到为何不出新仓).
    tracker.last_portfolio_exposure = portfolio_position_used
    tracker.last_blocked_candidates = blocked_candidates
    return actions


def scan_from_verified_snapshot(
    snapshot: VerifiedDailyActionSnapshot,
) -> DailyActionScan:
    """Scan setups using a verified PIT snapshot instead of cache files.

    The scanner never reopens cache files. It adapts immutable frozen snapshot
    rows into a private detector DataFrame, filters manifest-degraded setups
    before detection, filters detector-degraded hits after detection, and emits
    only structured ``PlanCandidate`` provenance for actionable hits.
    """
    # Setup policy is frozen in the verified manifest. Runtime environment
    # changes after publication must not alter the authorized scan.
    enabled_setups = {
        setup_name
        for readiness in snapshot.manifest.ticker_readiness.values()
        for setup_name, capability in readiness.capabilities.items()
        if capability.enabled
    }
    setup_configs: list[tuple[str, Any, int, Any]] = []
    for name, cls, horizon in _VERIFIED_SETUPS:
        if name not in enabled_setups:
            continue
        dist = get_known_distribution(name, horizon)
        if dist is None:
            logger.warning(
                "scan_from_verified_snapshot: no known distribution for %s T+%d",
                name,
                horizon,
            )
            continue
        setup_configs.append((name, cls(), horizon, dist))
    if not setup_configs:
        logger.warning(
            "scan_from_verified_snapshot: no verified setup configs, returning empty"
        )
        return DailyActionScan(snapshot.signal_date, (), (), (), snapshot.snapshot_id)

    trade_date = snapshot.signal_date.strftime("%Y%m%d")
    regime = snapshot.regime
    snapshot_id = snapshot.snapshot_id

    ranked: list[tuple[float, int, str, str, float, RegimeAuthorization]] = []
    blocked: list[BlockedCandidate] = []
    reference_prices: dict[str, float] = {}
    # 扫描漏斗计数: 预筛/命中在 detect 前中后各打一点, 让"沉默的大多数"
    # (未命中票) 在渲染层变成可见数字. 仅 btst 启用时 评估次数 = 票数.
    evaluated_count = 0
    prefilter_passed = 0
    hit_count = 0
    detect_miss_stages: dict[str, int] = {}
    # 闭合扩展 (2026-08-23): 宇宙→扫描的差额分解 — 每个静默跳过通道都要有名字,
    # 票不允许在无痕通道里消失 (2026-08-20 事件: 22:47 的 300009).
    universe_count = len(snapshot.manifest.universe_tickers)
    verify_blocked_count = len(snapshot.ticker_blocks)
    excluded_permanent_count = 0
    data_rejected_count = 0
    not_plan_eligible_count = 0
    # R191 Op1: 就绪门拦截计数 — 每张票在漏斗头恰有一个去处, 无痕通道即缺陷.
    scannable_set = set(snapshot.scannable_tickers)
    readiness_excluded_count = 0
    readiness_miss_stages: dict[str, int] = {}
    for readiness_excluded_ticker in snapshot.manifest.universe_tickers:
        if readiness_excluded_ticker in snapshot.ticker_blocks:
            continue  # 已计 verify_blocked_count
        if readiness_excluded_ticker in scannable_set:
            continue
        readiness_excluded_count += 1
        ticker_readiness = snapshot.manifest.ticker_readiness.get(
            readiness_excluded_ticker
        )
        reasons: set[str] = set()
        if ticker_readiness is None:
            reasons.add("not_in_readiness")
        else:
            for capability in ticker_readiness.capabilities.values():
                if capability.enabled:
                    reasons.update(
                        str(reason) for reason in (capability.block_reasons or ())
                    )
            if not reasons:
                reasons.add("no_enabled_setup")
        stage_key = "+".join(sorted(reasons))
        readiness_miss_stages[stage_key] = readiness_miss_stages.get(stage_key, 0) + 1

    def price_frame(rows: Sequence[Any]) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "date": row.trade_date.isoformat(),
                    "open": float(row.open),
                    "high": float(row.high),
                    "low": float(row.low),
                    "close": float(row.close),
                    "volume": float(row.volume) if row.volume is not None else None,
                    "pct_change": float(row.pct_change) if row.pct_change is not None else None,
                }
                for row in rows
            ]
        )

    def flow_records(ticker: str, rows: Sequence[Any]) -> list[FundFlowRecord]:
        # main_net_pct=0.0 是有意的诚实哨兵, 不是静默清零: snapshot 的
        # FrozenFlowRow 只持久化 main_net_inflow (daily_action_snapshot.py),
        # 根本不带 main_net_pct —— 该字段在此数据源中不存在. 从别处补真实 pct
        # 会绕过 provenance gate (本次扫描必须只消费 verified snapshot), 故填
        # 0.0 表示 "本路径无此数据". 下游不得把它当作真实资金流比率解读.
        return [
            FundFlowRecord(
                ticker=ticker,
                date=row.trade_date.strftime("%Y%m%d"),
                close=float(row.close) if row.close is not None else 0.0,
                pct_change=float(row.pct_change) if row.pct_change is not None else 0.0,
                main_net_inflow=float(row.main_net_inflow),
                main_net_pct=0.0,
            )
            for row in rows
        ]

    for ticker in snapshot.scannable_tickers:
        # 永久排除票 (退市/数据残缺): 不进任何路径, 连 degraded 噪声都不产生.
        if is_excluded_ticker(ticker):
            excluded_permanent_count += 1
            continue
        for setup_name, setup_obj, horizon, known_dist in setup_configs:
            ctx = snapshot.setup_context(ticker, setup_name)
            if ctx is None:
                data_rejected_count += 1
                continue
            try:
                reference_prices[ticker] = snapshot.reference_price(ticker)
            except KeyError:
                data_rejected_count += 1
                continue
            entry_price = reference_prices[ticker]
            if not ctx.capability.plan_eligible:
                not_plan_eligible_count += 1
                blocked.append(BlockedCandidate(ticker, "candidate_not_plan_eligible", entry_price, setup_name))
                continue

            prices = price_frame(ctx.prices)
            if prices.empty:
                data_rejected_count += 1
                continue
            last_row = prices.iloc[-1]
            pct = float(last_row.get("pct_change", 0.0) or 0.0)

            if setup_name == "btst_breakout":
                evaluated_count += 1
                if pct < 9.5:
                    continue  # BTST 只看涨停日
                prefilter_passed += 1
            if setup_name == "oversold_bounce":
                # 与 detect 同口径: pct_change 链式复合 (除权免疫); 链条断裂放行给 detect.
                if len(prices) < 31:
                    continue
                drop30 = chained_return_pct(prices, len(prices) - 31, len(prices) - 1)
                if drop30 is not None and drop30 > -20:
                    continue

            industry_pct = ctx.industry_day_pct if setup_name == "btst_breakout" else 0.0
            detect_ctx = {
                "prices": prices,
                "fund_flow_records": flow_records(ticker, ctx.fund_flow_records),
                "industry_day_pct": industry_pct,
                "regime": regime,
            }
            result = setup_obj.detect(ticker, trade_date, detect_ctx)
            if not result.hit:
                stage = str(getattr(result, "miss_stage", "") or "") or "unattributed"
                detect_miss_stages[stage] = detect_miss_stages.get(stage, 0) + 1
                continue
            hit_count += 1
            if bool(getattr(result, "degraded", False)):
                blocked.append(BlockedCandidate(ticker, "detector_degraded", entry_price, setup_name, float(result.trigger_strength or 0.0), metadata=dict(result.metadata or {})))
                continue
            # regime gate: 信号日 crisis/risk_off 不开新仓. detect 照跑,
            # blocked 带完整 trigger_strength 诊断 — 面板继续积累危机日对照组.
            if regime in _REGIME_GATE_BLOCK_REGIMES:
                blocked.append(BlockedCandidate(ticker, "regime_gate_halt", entry_price, setup_name, float(result.trigger_strength or 0.0), metadata=dict(result.metadata or {})))
                continue

            setup_max_pct = _MAX_POSITION_PCT_BY_SETUP.get(setup_name, _MAX_POSITION_PCT)
            strength_factor = max(0.3, min(1.0, float(result.trigger_strength)))
            kelly_pct = setup_max_pct * strength_factor
            if kelly_pct <= 0:
                continue

            range_stop = result.metadata.get("range_based_stop_pct") if result.metadata else None
            hard_stop_override = range_stop if range_stop is not None else -0.08
            build_risk_plan(
                invalidation_condition=result.invalidation_condition,
                avg_loss=known_dist.avg_loss,
                natural_horizon=horizon,
                setup_name=setup_name,
                hard_stop_pct=hard_stop_override,
            )
            authorization = {
                "crisis": RegimeAuthorization.BTST_CRISIS,
                "risk_off": RegimeAuthorization.BTST_RISK_OFF,
            }.get(regime, RegimeAuthorization.NORMAL)
            ranked.append(
                (
                    float(result.trigger_strength),
                    horizon,
                    ticker,
                    setup_name,
                    kelly_pct,
                    authorization,
                    dict(result.metadata or {}),
                )
            )

    # Sort by trigger_strength desc, ticker asc — deterministic ordering.
    ranked.sort(key=lambda item: (-item[0], item[2]))

    # Apply minimum entry-price and trigger-strength thresholds (same as the
    # legacy scanner's blocked_candidates path) so the returned list matches the
    # shape operators expect: actionable candidates + filtered-out candidates.
    candidates: list[PlanCandidate] = []
    for trigger_strength, _horizon, ticker, setup_name, kelly_pct, authorization, metadata in ranked:
        ts = trigger_strength
        entry_price = reference_prices[ticker]
        if math.isnan(ts) or ts < _MIN_TRIGGER_STRENGTH:
            blocked.append(BlockedCandidate(ticker, "trigger_strength_below_threshold", entry_price, setup_name, float(ts) if not math.isnan(ts) else 0.0, metadata=dict(metadata)))
            continue
        if entry_price < _MIN_ENTRY_PRICE:
            blocked.append(BlockedCandidate(ticker, "entry_price_below_minimum", entry_price, setup_name, float(ts), metadata=dict(metadata)))
            continue
        ctx = snapshot.setup_context(ticker, setup_name)
        if ctx is None:
            blocked.append(BlockedCandidate(ticker, "candidate_not_plan_eligible", entry_price, setup_name))
            continue
        if setup_name not in _LEDGER_ENABLED_SETUPS:
            # 台账尚不能承接该 setup (如 OB): 拦截在 PlanCandidate 硬拒之前,
            # 否则异常会把当日全部新计划 (含 BTST) 一起 fail-closed.
            blocked.append(BlockedCandidate(ticker, "setup_not_ledger_enabled", entry_price, setup_name, float(ts)))
            continue
        candidates.append(
            PlanCandidate(
                ticker=ticker,
                setup=setup_name,
                setup_version="v2",
                signal_date=snapshot.signal_date,
                target_weight=kelly_pct,
                priority=len(candidates) + 1,
                snapshot_id=snapshot.snapshot_id,
                setup_consumed_fingerprint=ctx.consumed_fingerprint,
                detector_degraded=False,
                authorization=authorization,
                trigger_strength=float(trigger_strength),
                entry_price=entry_price,
                metadata=metadata,
            )
        )

    return DailyActionScan(
        snapshot.signal_date,
        tuple(candidates),
        tuple(blocked),
        tuple(sorted(reference_prices.items())),
        snapshot.snapshot_id,
        funnel=ScanFunnel(
            scannable=evaluated_count,
            prefilter_passed=prefilter_passed,
            hits=hit_count,
            universe=universe_count,
            verify_blocked=verify_blocked_count,
            excluded_permanent=excluded_permanent_count,
            data_rejected=data_rejected_count,
            readiness_excluded=readiness_excluded_count,
            readiness_miss_stages=dict(readiness_miss_stages),
            not_plan_eligible=not_plan_eligible_count,
            detect_miss_stages=dict(detect_miss_stages),
        ),
        regime=regime,
    )


def resolve_daily_action_signal(
    *,
    end_date: str | None = None,
    now_cn: datetime | None = None,
    open_sessions: Sequence[date] | None = None,
) -> tuple[date, str]:
    """Resolve the authoritative --daily-action signal session and regime."""
    sessions = tuple(
        _load_authoritative_session_dates()
        if open_sessions is None
        else open_sessions
    )
    selected = resolve_signal_session(
        now_cn=now_cn or _current_cn_datetime(),
        open_sessions=sessions,
        override=end_date,
    )
    compact = selected.strftime("%Y%m%d")
    return selected, _regime_from_history(compact)


def scan_daily_action_candidates(
    *,
    report_path: Path | str | None = None,
    tickers_to_scan: int = 30,
    price_loader: Any = None,
    scan_mode: str = "full_market",
    end_date: str | None = None,
    authoritative_sessions: tuple[date, ...] | None = None,
) -> DailyActionScan:
    """Scan cached market data without writing either legacy paper-trading store."""
    tracker = _ScannerCompatibilityState()

    actions = generate_daily_action(
        report_path=report_path,
        tracker=tracker,
        tickers_to_scan=tickers_to_scan,
        price_loader=price_loader,
        scan_mode=scan_mode,
        end_date=end_date,
        legacy_persistence=False,
        legacy_capacity=False,
        authoritative_sessions=authoritative_sessions,
    )
    signal_text = str(tracker.last_action_trade_date or end_date or "").replace("-", "")
    if not signal_text:
        signal_text = _current_cn_datetime().strftime("%Y%m%d")
    signal_date = datetime.strptime(signal_text, "%Y%m%d").date()
    regime = str(tracker.last_action_regime)
    authorization = {
        "crisis": RegimeAuthorization.BTST_CRISIS,
        "risk_off": RegimeAuthorization.BTST_RISK_OFF,
    }.get(regime, RegimeAuthorization.NORMAL)
    tradable = tuple(action for action in actions if not action.degraded)
    candidates = tuple(
        PlanCandidate(
            ticker=action.ticker,
            setup=action.setup,
            setup_version="v2",
            signal_date=signal_date,
            target_weight=action.kelly_pct,
            priority=priority,
            snapshot_id="legacy_unverified",
            setup_consumed_fingerprint="legacy_unverified",
            detector_degraded=bool(action.degraded),
            authorization=authorization,
            # 穿线 detect 诊断 (强度/参考价/metadata) — 渲染层的交易计划详情块
            # 与 setup_output_log 样本外面板都按这些字段取数, 缺失会退化为空壳.
            trigger_strength=float(action.trigger_strength),
            entry_price=float(action.entry_price),
            metadata=dict(action.metadata or {}),
        )
        for priority, action in enumerate(tradable, 1)
    )
    degraded = tuple(
        BlockedCandidate(action.ticker, "incomplete_setup_data", action.entry_price)
        for action in actions
        if action.degraded
    )
    blocked = degraded + tuple(tracker.last_scanner_blocks) + tuple(
        BlockedCandidate(
            action.ticker,
            action.block_reason or "scanner_policy",
            action.entry_price,
        )
        for action in tracker.last_blocked_candidates
    )
    references = tuple((action.ticker, action.entry_price) for action in actions)
    return DailyActionScan(signal_date, candidates, blocked, references)


def _render_candidate_list(
    lines: list[str],
    candidates: list[DailyAction],
    get_stock_name: Callable[[str], str],
    buy_date_label: str,
    *,
    limit: int = 10,
    auto_topn: set[str] | None = None,
) -> None:
    """渲染"今日候选"列表 (上限跳过的 BTST 命中), 让 operator 看到今天哪些票可交易.

    C-DAILY-ACTION-POSITION-VISIBILITY: 上限决定买什么, 不决定看什么. 候选按
    generate_daily_action 的强度排序 (ranked_candidates) 传入, 这里只做展示.
    超过 limit 个只显示前 limit 个 + 一行"其余 N 只略", 避免刷屏.
    C-DUAL-SIGNAL-CONVERGENCE: auto_topn 非空时, 同日也在 --auto Top-N 的候选
    标 ⭐双信号 (历史胜率更高, n 小仅供参考).
    """
    from colorama import Fore, Style

    topn = auto_topn or set()
    shown = candidates[:limit]
    for i, a in enumerate(shown, 1):
        name = get_stock_name(a.ticker)
        label = f"{a.ticker} {name}" if name and name != a.ticker else a.ticker
        converge = " ⭐双信号" if a.ticker.split(".")[0] in topn else ""
        # Bug B: degraded 命中 (如资金流历史不足) 标 ⚠残缺, 让 operator 知道
        # 这个命中未经完整 setup 条件验证 — 运行时检测口径比回测分布更宽松.
        degraded_tag = " ⚠残缺" if getattr(a, "degraded", False) else ""
        # block_reason: 精确展示该候选被过滤的具体原因 (价格/强度/行业/敞口),
        # 替代旧的笼统 "三者之一". operator 据此判断 "等价格涨上来" vs "这票废了".
        block_tag = f"  {Fore.YELLOW}⚠ {a.block_reason}{Style.RESET_ALL}" if getattr(a, "block_reason", "") else ""
        # 标注"先验(驱动Kelly)"区别于表头的"真实回测"——两套不可比的数字用用途标签区分.
        # trigger_strength 是候选排序的真实依据 (星期+板块+区间位置+波动率压缩), 需展示让排序可解释.
        lines.append(f"  {Fore.WHITE}{i}. {Fore.CYAN}{label}{Style.RESET_ALL}  [{_setup_display_name(a.setup)}]  " f"强度 {a.trigger_strength:.2f}  参考价 ~{a.entry_price:.2f}  先验(驱动Kelly) {a.distribution_summary}{converge}{degraded_tag}{block_tag}")
    rest = len(candidates) - len(shown)
    if rest > 0:
        lines.append(f"  {Fore.WHITE}...其余 {rest} 只略 (强度更低){Style.RESET_ALL}")


def _gap_shadow_matured_clause(
    pack_dir: Path | str | None, *, total: int
) -> str | None:
    """事实行 (sidecar 分类总体) ↔ 读数行 (pack 结果成熟总体) 的口径桥接子句
    (R208 Op1; 2026-09-13 对抗审查: 34 分类 vs 24 成熟两总体此前无任何衔接,
    「未观测」易被误读成「结果未观测」; 纯披露 宪法 #2, fail-open 家族纪律).

    M = pack skip.n + keep.n (严格 int/非 bool/非负); pack 缺失/损坏/形状不符
    → None (子句省略, 行其余部分不变); M > total = 工件矛盾 → None 不渲染
    矛盾读数 (R119 P3 家族)。
    """
    if pack_dir is None:
        return None
    found = _latest_gap_shadow_pack(pack_dir)
    if found is None:
        return None
    _path, payload = found
    matured = 0
    for label in ("skip", "keep"):
        bucket = payload.get(label)
        if not isinstance(bucket, dict):
            return None
        n = bucket.get("n")
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            return None
        matured += n
    if matured > total:
        return None
    return f" · 结果成熟 {matured}/{total}"


def _gap_shadow_line_parts(
    journal_dir: Path | str, pack_dir: Path | str | None = None
) -> str | None:
    """gap 影子可见性行文案单一实现 (R200 Op1; 纯披露 宪法 #2, fail-open 家族纪律).

    v1 渲染 (tracker._dir + 进程内 summary) 与 v2 装配 (canonical sidecar 位置,
    无进程内新增) 共用同一文案; sidecar 缺失/损坏/空 → None, 绝不让披露行阻断
    主流程。

    R208 Op1: 「未观测」正名「gap 缺失」— 该计数是 gap 数据缺席 (would_skip
    为 None), 与读数行的「结果成熟」(T+10 到期入样) 是两个总体, 旧词恰与后者
    撞名。词面为两渲染面共有 (v1 wrapper 亦改词, R200『v1 输出逐字节不变』自
    本条起仅对结构成立)。``pack_dir`` 显式传入时 (v2 装配 canonical 目录) 追加
    「结果成熟 M/累计」桥接子句 (见 :func:`_gap_shadow_matured_clause`); v1
    wrapper 不传 → 无桥接子句。
    """
    try:
        from src.screening.offensive.gap_shadow import (
            GAP_SHADOW_FILENAME,
            load_shadow_entries,
        )

        entries = load_shadow_entries(Path(journal_dir) / GAP_SHADOW_FILENAME)
    except Exception:  # noqa: BLE001 - 披露行绝不阻断渲染
        return None
    if not entries:
        return None
    skips = sum(1 for e in entries if e.get("would_skip") is True)
    unobservable = sum(1 for e in entries if e.get("would_skip") is None)
    line = (
        f"gap 影子: 累计 {len(entries)} 笔 · would-skip {skips} · gap 缺失 {unobservable}"
    )
    bridge = _gap_shadow_matured_clause(pack_dir, total=len(entries))
    if bridge:
        line += bridge
    return line


def _gap_shadow_operator_line(tracker: PaperTracker) -> str | None:
    """gap 影子日度可见性行 (R198 Op1; R200 起文案经 _gap_shadow_line_parts).

    累计口径读 gap_shadow.jsonl sidecar 真相 (load_shadow_entries 严格装载),
    本轮新增读 tracker.last_gap_shadow_summary (R196 记录摘要)。sidecar 缺失/
    损坏/stub 无 _dir → None 整行省略, 绝不让披露行阻断渲染。
    """
    journal_dir = getattr(tracker, "_dir", None)
    if journal_dir is None:
        return None
    line = _gap_shadow_line_parts(journal_dir)
    if line is None:
        return None
    summary = getattr(tracker, "last_gap_shadow_summary", None)
    if isinstance(summary, dict) and isinstance(summary.get("appended"), int):
        line += f" · 本轮新增 {summary['appended']}"
    return "  " + line


def render_daily_action(
    actions: list[DailyAction],
    trade_date: str,
    tracker: PaperTracker,
    *,
    closed_positions: list[dict[str, Any]] | None = None,
    explain: bool = False,
    today: date | str | None = None,
) -> str:
    """渲染机械动作 (decision support, 移除情绪)。

    Args:
        closed_positions: close_matured 返回的平仓摘要 (今日到期平仓的仓位).
            若有, 在组合状态后渲染平仓段, 让 operator 看到 realized P&L 演进.
            默认从 tracker.last_closed_positions 读 (generate_daily_action 已缓存).
        explain: 展开术语说明 + 执行规则 (默认隐藏, 用 --verbose 调出).
            跑了一周以上的 operator 已熟记规则, 默认精简去掉每天重复的 11 行噪音.
        today: "剩N天" / 到期释放日程的 as-of 基准. 默认 None = 真实 wall clock
            (生产). 测试必须显式注入, 否则日历越过持仓到期日后 release 分支
            消失、断言落空 (R90 日历漂移家族).
    """
    from colorama import Fore, Style

    # 默认从 tracker 缓存读 (generate_daily_action 调 close_matured 时已写入)
    if closed_positions is None:
        closed_positions = getattr(tracker, "last_closed_positions", None) or []

    state = tracker.state
    dd = tracker.drawdown_action()
    dd_tag = {  # risk state
        "normal": f"{Fore.GREEN}正常{Style.RESET_ALL}",
        "decrease": f"{Fore.YELLOW}-15%降仓{Style.RESET_ALL}",
        "liquidate": f"{Fore.RED}-20%清仓{Style.RESET_ALL}",
    }[dd]
    next_trade_date = _resolve_next_trade_date(trade_date)
    buy_date_label = next_trade_date or "下一交易日"

    # 累计已实现盈亏的限定语: 0 笔 EXIT 时无信息含量, 用限定语区分"待结算"与"N笔已平仓".
    closed_count = sum(1 for rec in tracker._load_journal() if rec.get("action") == "EXIT")
    realized_qualifier = "(待到期结算)" if closed_count == 0 else f"({closed_count}笔已平仓)"

    lines = [
        f"\n{Fore.CYAN}{Style.BRIGHT}📋 机械交易计划 — 信号日: {trade_date}{Style.RESET_ALL}",
        f"  计划买入日: {buy_date_label}  组合敞口: {state.open_exposure:.0%} / {_MAX_PORTFOLO_PCT:.0%} 上限" + (" ⚠超配" if state.open_exposure > _MAX_PORTFOLO_PCT + 1e-9 else ""),
    ]
    # 执行价口径 + 净值/回撤/持仓数 → --verbose (每次跑都一样的口径说明 + 初始状态无信息量).
    if explain:
        lines.append(f"  执行价口径: {buy_date_label} 开盘; 当前展示价为信号日收盘参考价")
        lines.append(f"  组合净值: {state.nav:.3f}  回撤: {_format_drawdown(state.drawdown_pct)}  风控状态: {dd_tag}")
        lines.append(f"  持仓数: {state.open_positions}  累计已实现: {state.realized_pnl_pct:+.2%} {realized_qualifier}")
    # C-PORTFOLIO-CAP: 若本次跳过新信号, 显式披露原因.
    # cap_blocked 可能由多种原因触发: 强度不足/价格过低/行业集中/敞口上限.
    # 每个候选的具体 block_reason 在候选列表里展示, 这里只做计数总述.
    blocked = list(getattr(tracker, "last_blocked_candidates", []) or [])
    cap_blocked = len(blocked)
    if cap_blocked > 0 and not actions:
        at_cap = state.open_exposure >= _MAX_PORTFOLO_PCT - 1e-9
        if at_cap:
            lines.append(f"  {Fore.YELLOW}⚠ 组合敞口已达 {_MAX_PORTFOLO_PCT:.0%} 上限 — {cap_blocked} 个新信号被跳过, 待仓位释放后恢复{Style.RESET_ALL}")
        else:
            lines.append(f"  {Fore.YELLOW}ℹ {cap_blocked} 个信号未通过风控过滤 (具体原因见候选行){Style.RESET_ALL}")
    for policy_line in _setup_policy_lines(explain=explain):
        lines.append(f"  {policy_line}")

    # gap 影子日度可见性 (R198 Op1; 纯披露 — 无 sidecar/损坏时整行省略)
    shadow_line = _gap_shadow_operator_line(tracker)
    if shadow_line:
        lines.append(shadow_line)

    # C-DAILY-ACTION-POSITION-VISIBILITY: 列出当前持仓 + 到期释放日程.
    # 此前只显示 "持仓数: N" (计数), operator 看不到自己买了什么、何时到期释放.
    from src.tools.tushare_api import get_stock_name

    # as_of 用今天 (而非信号日 trade_date) — operator 关心 "从今天起还要等几天仓位释放",
    # 不是 "从信号日起过了几天". 信号日做基准会让 "剩N天" 比直觉多 2-3 天.
    today_str = _coerce_today_yyyymmdd(today)
    open_details = tracker.open_positions_detail(as_of=today_str, price_loader=_load_prices_for_ticker)
    if open_details:
        lines.append(f"\n  {Fore.WHITE}📌 当前持仓 ({len(open_details)} 只, 敞口 {state.open_exposure:.0%}):{Style.RESET_ALL}")
        for p in open_details:
            name = get_stock_name(p["ticker"]) if p["ticker"] else ""
            label = f"{p['ticker']} {name}" if name and name != p["ticker"] else p["ticker"]
            days = p["days_to_maturity"]
            if days is None:
                maturity_label = f"到期 {p['matures_on'] or '?'}"
            elif days <= 0:
                maturity_label = f"{Fore.YELLOW}今日到期{Style.RESET_ALL}"
            else:
                maturity_label = f"到期 {p['matures_on']} (剩{days}天)"
            # 浮动盈亏: operator 直觉需求 — "我的仓位现在赚了还是亏了".
            # unrealized_pct 来自 price_cache latest close, 标 "浮" 与 realized P&L 区分.
            upct = p.get("unrealized_pct")
            if upct is not None:
                upct_color = Fore.GREEN if upct >= 0 else Fore.RED
                pnl_label = f"  {upct_color}浮 {upct:+.1%}{Style.RESET_ALL}"
            else:
                pnl_label = f"  浮 --"
            lines.append(f"  - {Fore.CYAN}{label}{Style.RESET_ALL}  [{_setup_display_name(p['setup'])}]  " f"{p['buy_date']}买入 @{p['entry_price']:.2f} ({p['kelly_pct']:.0%}){pnl_label}  {maturity_label}")
        # 到期释放日程: operator 关心 "仓位何时释放 / 释放后敞口多少"
        soonest = next((p for p in open_details if p["days_to_maturity"] is not None and p["days_to_maturity"] > 0), None)
        if soonest:
            soonest_date = soonest["matures_on"]
            release_n = sum(1 for p in open_details if p["matures_on"] == soonest_date)
            release_pct = sum(p["kelly_pct"] for p in open_details if p["matures_on"] == soonest_date)
            after_exposure = max(0.0, state.open_exposure - release_pct)
            lines.append(f"  {Fore.WHITE}💡 最近到期 {soonest_date}: " f"释放 {release_n} 只/{release_pct:.0%}敞口 → 约 {after_exposure:.0%}" + (f" (仍超 {_MAX_PORTFOLO_PCT:.0%} 上限, 需继续等待)" if after_exposure > _MAX_PORTFOLO_PCT + 1e-9 else f" (降回上限内, 可恢复出新仓)") + f"{Style.RESET_ALL}")
        if explain:
            lines.append(f"  {Fore.WHITE}释放机制: 每仓在买入日 + setup horizon 天后的下一次 --daily-action 自动平仓回填 P&L (无需手动){Style.RESET_ALL}")

    # 今日平仓摘要 (闭环核心: operator 看到 realized P&L 演进 + 止损触发披露)
    if closed_positions:
        lines.append(f"\n  {Fore.WHITE}📤 今日到期平仓 ({len(closed_positions)} 只):{Style.RESET_ALL}")
        for c in closed_positions:
            pnl = c.get("realized_pnl", 0.0)
            pnl_color = Fore.GREEN if pnl >= 0 else Fore.RED
            stop_flag = ""
            if c.get("stop_would_have_triggered"):
                stop_flag = f"  {Fore.YELLOW}⚠ 期间触硬止损{Style.RESET_ALL}"
            ticker = c.get("ticker", "")
            name = get_stock_name(ticker) if ticker else ""
            ticker_label = f"{ticker} {name}" if name and name != ticker else ticker
            lines.append(f"  - {Fore.CYAN}{ticker_label}{Style.RESET_ALL}  " f"realized {pnl_color}{pnl:+.1%}{Style.RESET_ALL}  " f"exit ~{c.get('exit_price', 0.0):.2f}{stop_flag}")

    stale_reason = getattr(tracker, "last_action_stale_reason", "")
    if stale_reason:
        lines.append(f"\n  {Fore.RED}⚠ 数据滞后 — {stale_reason}{Style.RESET_ALL}")
        lines.append(f"  {Fore.YELLOW}本次不输出新 BUY; 请先刷新 data/price_cache / fund_flow_cache 后重跑。{Style.RESET_ALL}")
        return "\n".join(lines)

    if dd == "liquidate":
        lines.append(f"\n  {Fore.RED}⚠ DRAWDOWN 熔断 (-20%) — 不出新仓, 平掉所有持仓{Style.RESET_ALL}")
        return "\n".join(lines)

    # C-DUAL-SIGNAL-CONVERGENCE: 加载信号日 --auto Top-N, 标记 BTST 命中里同日
    # 也在 --auto Top-N 的票 (双信号收敛, 历史胜率更高 76% vs 66%, n 小仅供参考).
    auto_topn = _load_auto_topn_tickers(trade_date)
    all_hits = list(actions) + blocked
    converge_n = sum(1 for a in all_hits if a.ticker.split(".")[0] in auto_topn)
    if auto_topn and all_hits and converge_n:
        # C-DUAL-SIGNAL-CONVERGENCE: bootstrap 验证 (20260710) — 观察到收敛子集胜率
        # +10.8pp, 但 95% CI [-6.8%, +27.5%] 跨 0, P(无优势)=11.7% → 未达统计显著.
        # 诚实披露: 标记事实 (同日在两系统), 但不宣称"已验证更优", 防止 operator
        # 据噪声点估计加仓. 待样本累积 (n>100 收敛子集) 后重测.
        lines.append(f"  {Fore.WHITE}⭐ 双信号: {converge_n}/{len(all_hits)} 只 BTST 命中同日也在 --auto Top-N (bootstrap 未达显著 CI[-7%,+28%], 可能是噪声, 勿据此加仓){Style.RESET_ALL}")
    if not actions and not blocked:
        lines.append(f"\n  {Fore.YELLOW}今日无凸性 setup 命中 (空仓等待){Style.RESET_ALL}")
        return "\n".join(lines)

    if not actions and blocked:
        # 有命中但全部未录入 — 列出候选, 让 operator 知道今天哪些票有信号.
        # 每个候选的 block_reason 在 _render_candidate_list 里精确展示 (价格/强度/行业/敞口),
        # 这里只做总述, 不再笼统说 "三者之一".
        at_cap = state.open_exposure >= _MAX_PORTFOLO_PCT - 1e-9
        if at_cap:
            reason = f"组合敞口 {state.open_exposure:.0%} 达 {_MAX_PORTFOLO_PCT:.0%} 上限"
        else:
            reason = f"全部被风控过滤 (具体原因见每行)"
        lines.append(f"\n  {Fore.YELLOW}今日 {len(blocked)} 个 setup 命中 — {reason}, 本次暂不买入. " f"仓位释放后按强度优先买以下候选:{Style.RESET_ALL}\n")
        _render_candidate_list(lines, blocked, get_stock_name, buy_date_label, limit=12, auto_topn=auto_topn)
        lines.append(f"\n  {Fore.WHITE}(候选仅供参考; 上限保护期可不操作, 或用上限外资金自行决策){Style.RESET_ALL}")
        # 候选行含"先验(驱动Kelly)"和"强度", 与表头"真实回测"是两套独立统计 —
        # 在候选后即时标注用途, 避免跨段对照时混淆 (术语完整版用 --verbose 查看).
        if explain:
            lines.append(f"  {Fore.WHITE}说明: 先验(驱动Kelly)≠表头真实回测, 两套独立统计; 强度=排序依据; T+N=交易日, 剩N天=日历日(以今天为基准), 未到期仓位浮动盈亏为参考{Style.RESET_ALL}")
        return "\n".join(lines)

    lines.append(f"\n  {Fore.GREEN}计划 BUY ({len(actions)} 只, {buy_date_label} 开盘执行):{Style.RESET_ALL}\n")
    for i, a in enumerate(actions, 1):
        # ticker + 中文名 (get_stock_name 解析失败时回退 ticker 本身, 不重复显示)
        name = get_stock_name(a.ticker)
        ticker_label = f"{a.ticker} {name}" if name and name != a.ticker else a.ticker
        converge = " ⭐双信号" if a.ticker.split(".")[0] in auto_topn else ""
        # Bug B: degraded 命中标 ⚠残缺 + 披露原因, 让 operator 知道未经完整条件验证.
        degraded_tag = ""
        if getattr(a, "degraded", False):
            degraded_tag = f"  {Fore.YELLOW}⚠残缺: {a.degradation_reason}{Style.RESET_ALL}"
        lines.append(f"  {Fore.WHITE}{i}. {Fore.CYAN}{ticker_label}{Style.RESET_ALL}  [{_setup_display_name(a.setup)}]  " f"仓位 {a.kelly_pct:.1%}  参考价(信号日收盘) ~{a.entry_price:.2f}{converge}{degraded_tag}")
        lines.append(f"     风险价位: 软止损 {a.soft_stop:.2f} (观察) / " f"硬止损 {a.hard_stop:.2f} (披露/人工执行参考; paper P&L 不按止损出场)  " f"时间退出: {a.time_exit}")
        lines.append(f"     先验分布: {a.distribution_summary}")
        lines.append(f"     {Fore.YELLOW}失效: {a.invalidation_condition}{Style.RESET_ALL}\n")

    # C-DAILY-ACTION-POSITION-VISIBILITY: BUY 之后若还有被风控过滤的候选, 也列出来
    # (operator 想知道"今天还有哪些票可交易", 上限只限买不限看).
    if blocked:
        lines.append(f"  {Fore.WHITE}其余 {len(blocked)} 个候选 (未通过风控过滤, 具体原因见每行):{Style.RESET_ALL}")
        _render_candidate_list(lines, blocked, get_stock_name, buy_date_label, limit=8, auto_topn=auto_topn)

    if explain:
        lines.append(f"  {Fore.WHITE}术语说明:{Style.RESET_ALL}")
        lines.append(f"  - 软止损=历史平均亏损x1.5的观察线, 用于风险参考, 不是自动卖出触发")
        lines.append(f"  - 硬止损=固定-8%的风控参考线; 止损触发只做披露, paper P&L 按 T+N 收盘回填")
        lines.append(f"  - 先验分布: n=历史样本数, winrate=历史胜率, cv=凸性比, E=历史平均收益 (与表头'真实回测'两套独立统计, 各自标注用途)")
        lines.append(f"  - 强度=trigger_strength(星期25%+板块25%+区间位置25%+波动率压缩25%), 决定候选排序和仓位大小")
        lines.append(f"  - T+N=交易日; 剩N天=日历日(T+10≈14日历日); 到期按第N个交易日收盘结算P&L; 未到期仓位浮动盈亏不计入")
        # Bug B: 若本次有 degraded 命中, 集中披露让 operator 注意未经完整条件验证的信号.
        all_hits = list(actions) + list(blocked)
        degraded_hits = [a for a in all_hits if getattr(a, "degraded", False)]
        if degraded_hits:
            lines.append(f"  - {Fore.YELLOW}⚠残缺=命中缺资金流均值过滤条件 (fund_flow_cache 历史<5日), 运行时检测比回测分布更宽松; 本次 {len(degraded_hits)}/{len(all_hits)} 只命中为残缺, 补全资金流历史后复跑可收紧{Style.RESET_ALL}")

        lines.append(f"\n  {Fore.WHITE}执行规则 (按规则执行):{Style.RESET_ALL}")
        lines.append(f"  - {buy_date_label} 开盘买入 (不追涨, 涨停买不到就放弃)")
        lines.append(f"  - 只执行预先写好的买入/止损/到期规则, 不临盘主观加仓/扛单")
        lines.append(f"  - 硬止损或失效条件触发 → 规则上应当日收盘处理; 当前 journal 只记录 stop_would_trigger")
        lines.append(f"  - 到期 (setup horizon) → 无条件平 (不恋战)")
        lines.append(f"  - 回撤 -15% 自动降仓 / -20% 清仓")
    # 闭环已自动: close_matured 在 generate_daily_action 开头平到期仓并回填 P&L.
    # 此前写 "30 天后用 --paper-pnl 复盘" 是死承诺 (该命令从未实现).
    lines.append(f"\n  {Fore.WHITE}已写入 paper journal (按各 setup horizon 到期自动平仓 + 回填 realized P&L){Style.RESET_ALL}")
    return "\n".join(lines)
