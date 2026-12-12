#!/usr/bin/env python
"""v3_trial_evidence — 官方 Trial 累积前向证据只读消费面 (R225 Op1)。

trial-btst-regime-r1 自 2026-08-28 启动以来在真实 trial root 累积了双臂
NAV 阶梯与 pair 决策, 但没有任何工具把它们变成可操作读数; 且 Observe 期
实锤: 密封 SAP 的 ``block_rule='monthly'`` (owner 批准值, seal 忠实记录)
与冻结评估器 ``_sap_block_length`` 的数字块长语法结构性不相容 —— 固定评估
日 2026-11-26 的官方终评估必然 ``invalid_block_rule`` fail-closed。本工具
把该事实从评估日爆雷变成今天类型化响亮披露 (``frozen_evaluation.status =
'blocked'``), owner 可据此决定修复路径 (评估器语法扩展 vs SAP 修订)。

只读纪律 (与 v3_trial_status / v3_trial_execution_audit 同款):
- 全部 sqlite 经 ``mode=ro&immutable=1`` 冷读, 对 trial root 字节级零突变
  (测试钉死); 不构造任何 src repository (它们会落 WAL/DDL 写副作用)。
- 冻结统计零 fork: 配对 delta 与分量下界只经
  ``src...evidence.paired_statistics`` 的公开纯函数; ``_sap_block_length``
  私有复用 (单一实现), 工具内无任何重实现的统计数学。官方场景装配
  (``_scenario_assessment`` 的 bootstrap∧HAC∧时序折痕 min-selection) 不在
  v1 复制 —— 该装配消费 replay 工件 (``PairedReplayResult``), live 前向
  trial 的终评估接线属独立 frontier 项; 因此本工具披露的分量读数标注
  ``official_assembly_not_replicated``, 不是官方 LCB。
- coverage 官方谓词 (成熟 outcome / decision-day / ESS) 依赖 Outcome
  Finalizer 与消费台账对 live trial 的接线, v1 不可推导 → 显式 ``null``
  不猜测; 资本面代理计数 (CLOSED 持仓等) 单独披露并标注 proxy。
- 纯诊断 (宪法 #2): 只披露不判定; 缺列/改名列/损坏 JSON 一律 typed
  fail-closed, 不猜测语义。发现是运营事实, 不是权限或证据结论。

exit_preflight 段 (R243 Op1) — 首次退出结算只读预检: R226 条款⑤
``derive_exit_obligations`` 的首个真实数据消费方。在官方 trial 第一次真实
资本结算 (首批 T+10 退出 2026-09-22) 前, 把退出链在真实生产状态上端到端
预检: 退出义务从臂台账单独派生 (ledger-only, 条款⑤本义), 退出会话从权威
日历经 ``derive_trading_schedule`` 单一实现派生 (零 T+10 算术 fork), 决策
行 ``counterfactual_lines`` 构造 ``LineExpectation`` 建议性交叉核对
(``cross_check_exit_identity``), 双臂对称核对 (同一信号会话同一合约),
bar 就绪披露 (退出会话 bar 未发布 = pending 预期, 不判失败)。
``shadow:``/``lot:`` 前缀镜像 ``session_driver.open_line_from_shadow_line``
的确定性派生, 由 drift-guard 测试钉死不漂。任何 lot↔line 背离 / 开仓 lot
缺 expectation / 双臂不对称 / 坏 opening event 都以 typed 码响亮披露 ——
在结算日前显形, 而非结算日在 append-only 证据线上爆雷。
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import date, datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Sequence

from src.screening.offensive.v3.capital.exit_liveness import (
    EXIT_LIMIT_PRICE_CENTS,
    ExitLivenessError,
    LineExpectation,
    cross_check_exit_identity,
    derive_exit_obligations,
)
from src.screening.offensive.v3.evidence.paired_statistics import (
    PairedNavPoint,
    PairedStatisticsError,
    block_bootstrap_lcb,
    newey_west_lcb,
    paired_daily_log_growth,
)
# 单一实现纪律: 块长语法只此一处 (数字提取 + fail-closed), 私有复用。
from src.screening.offensive.v3.evidence.paired_statistics import (  # noqa: E402
    _sap_block_length,
)
from src.screening.offensive.v3.evidence.trading_schedule import (  # noqa: E402
    TradingScheduleError,
    derive_trading_schedule,
    load_authoritative_dates,
)
from scripts.v3_trial_operational_audit import (  # noqa: E402
    TrialAuditError,
    read_bar_sessions,
    read_spine,
)

TRIAL_DB = "governance.sqlite3"
DECISIONS_DB = "decisions.sqlite3"
BARS_DB = "bars-evidence.sqlite3"

NAV_REQUIRED_COLUMNS = (
    "as_of",
    "observation_kind",
    "log_growth_kind",
    "log_growth_nav_numerator",
    "log_growth_nav_denominator",
)
POSITIONS_REQUIRED_COLUMNS = ("security_id", "state", "settled_quantity_units")

# 镜像 session_driver.open_line_from_shadow_line 的确定性派生前缀
# (position_lineage_id/economic_lot_id 由 shadow_line_id 派生)。
# 单一实现纪律: 漂移由 test_prefix_drift_guard_with_session_driver 钉死。
_LINEAGE_PREFIX = "shadow:"
_LOT_PREFIX = "lot:"
_PREFLIGHT_POSITION_COLUMNS = (
    "position_lineage_id",
    "economic_lot_id",
    "security_id",
    "state",
    "settled_quantity_units",
    "opened_by_event_id",
)

COVERAGE_THRESHOLDS = {
    "mature_outcomes": 150,
    "decision_days": 60,
    "effective_sample_size": 60.0,
    "tickers": 80,
    "months": 12,
}


class TrialEvidenceError(RuntimeError):
    """Fail-closed rejection of an evidence consumption input."""

    def __init__(self, code: str, details: Mapping[str, Any] | None = None):
        super().__init__(f"{code}: {details or {}}")
        self.code = code
        self.details = dict(details or {})


def _ro_connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)


def _require_columns(
    conn: sqlite3.Connection, table: str, required: Sequence[str]
) -> None:
    columns = {
        str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")
    }
    missing = [name for name in required if name not in columns]
    if missing:
        raise TrialEvidenceError(
            "schema_drift", {"table": table, "missing_columns": missing}
        )


# ---------------------------------------------------------------------------
# 治理事实 (密封 trial/SAP manifest)
# ---------------------------------------------------------------------------


def load_governance_facts(root: Path, trial_id: str) -> dict[str, Any]:
    """冷读密封 trial + SAP manifest; trial 未知 = 启动未完成 (not_seeded)。"""
    path = root / TRIAL_DB
    if not path.is_file():
        return {}
    conn = _ro_connect(path)
    try:
        _require_columns(
            conn,
            "sealed_trials",
            ("trial_id", "trial_manifest_json", "sap_manifest_json"),
        )
        row = conn.execute(
            "SELECT trial_manifest_json, sap_manifest_json FROM sealed_trials"
            " WHERE trial_id = ?",
            (trial_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {}
    try:
        trial = json.loads(str(row[0]))
        sap = json.loads(str(row[1]))
    except json.JSONDecodeError as exc:
        raise TrialEvidenceError(
            "governance_manifest_corrupt", {"error": str(exc)}
        ) from exc
    return {"trial": trial, "sap": sap}


# ---------------------------------------------------------------------------
# 双臂 NAV 阶梯 (精确有理数, 与评估器 _points_for 同语义)
# ---------------------------------------------------------------------------


def _read_arm_nav_rows(root: Path, arm: str) -> list[dict[str, Any]]:
    path = root / "arms" / arm / "capital.sqlite3"
    conn = _ro_connect(path)
    try:
        _require_columns(conn, "nav_observations", NAV_REQUIRED_COLUMNS)
        rows = conn.execute(
            "SELECT as_of, observation_kind, log_growth_nav_numerator,"
            " log_growth_nav_denominator FROM nav_observations ORDER BY as_of"
        ).fetchall()
    finally:
        conn.close()
    parsed: list[dict[str, Any]] = []
    for as_of, kind, numerator, denominator in rows:
        if str(kind) != "AS_OBSERVED":
            raise TrialEvidenceError(
                "unsupported_observation_kind",
                {"arm": arm, "as_of": str(as_of), "kind": str(kind)},
            )
        parsed.append(
            {
                "as_of": str(as_of),
                "numerator": numerator,
                "denominator": denominator,
            }
        )
    return parsed


def _arm_ratio_sessions(rows: Sequence[Mapping[str, Any]]) -> list[date]:
    """有前值比的观察日 (跳过 NO_PRIOR/None 比值行, 评估器同语义)。"""
    sessions: list[date] = []
    for row in rows:
        if row["numerator"] is None or row["denominator"] is None:
            continue
        day = date.fromisoformat(row["as_of"][:10])
        if not sessions or sessions[-1] != day:
            sessions.append(day)
    return sessions


def build_paired_points(
    root: Path, arms: Sequence[str] = ("champion", "challenger")
) -> tuple[PairedNavPoint, ...]:
    """双臂精确有理数 NAV 阶梯; 不对齐/非 AS_OBSERVED typed fail-closed。"""
    per_arm: dict[str, list[date]] = {}
    per_arm_rows: dict[str, list[dict[str, Any]]] = {}
    for arm in arms:
        rows = _read_arm_nav_rows(root, arm)
        per_arm_rows[arm] = rows
        per_arm[arm] = _arm_ratio_sessions(rows)
    reference = per_arm[arms[0]]
    for arm in arms[1:]:
        if per_arm[arm] != reference:
            raise TrialEvidenceError(
                "session_alignment",
                {
                    "arm": arm,
                    "sessions": len(per_arm[arm]),
                    f"{arms[0]}_sessions": len(reference),
                },
            )
    if len(reference) < 2:
        raise TrialEvidenceError(
            "too_short", {"ratio_sessions": len(reference)}
        )
    points: list[PairedNavPoint] = []
    index_by_arm_date: dict[str, dict[date, dict[str, int]]] = {}
    for arm in arms:
        lookup: dict[date, dict[str, int]] = {}
        for row in per_arm_rows[arm]:
            if row["numerator"] is None or row["denominator"] is None:
                continue
            day = date.fromisoformat(row["as_of"][:10])
            lookup.setdefault(
                day,
                {
                    "numerator": _as_int(row["numerator"], arm, day),
                    "denominator": _as_int(row["denominator"], arm, day),
                },
            )
        index_by_arm_date[arm] = lookup
    for day in reference:
        point = {"session": day}
        for arm in arms:
            rationals = index_by_arm_date[arm][day]
            point[f"{arm}_nav_numerator"] = rationals["numerator"]
            point[f"{arm}_nav_denominator"] = rationals["denominator"]
        points.append(
            PairedNavPoint(
                session=day,
                champion_nav_numerator=point["champion_nav_numerator"],
                champion_nav_denominator=point["champion_nav_denominator"],
                challenger_nav_numerator=point["challenger_nav_numerator"],
                challenger_nav_denominator=point["challenger_nav_denominator"],
            )
        )
    return tuple(points)


def compute_trial_contrast(
    points: Sequence[PairedNavPoint],
    run_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """双臂对比读数 (R312): 这次试验到底有没有产生对比。

    paired trial 的意义是测 champion − challenger。若两臂逐点阶梯比值全等,
    且每个 RUN 会话的 counterfactual line 逐字段相同, 则官方 Δ **结构性为 0**
    —— 任何统计都不可能产生功效。该事实必须先于「评估器是否可用」被看见:
    现有输出只有「结算双臂对称: ok」, 对称反而被读成优点。

    累计 log growth 由阶梯比值精确乘积推导 (Fraction), 浮点仅用于显示;
    空点集 → None (未开始/未播种, 不冒充读数)。
    """
    if not points:
        return None
    champion_growth = Fraction(1)
    challenger_growth = Fraction(1)
    identical_points = 0
    for point in points:
        champion_step = Fraction(
            point.champion_nav_numerator, point.champion_nav_denominator
        )
        challenger_step = Fraction(
            point.challenger_nav_numerator, point.challenger_nav_denominator
        )
        champion_growth *= champion_step
        challenger_growth *= challenger_step
        if champion_step == challenger_step:
            identical_points += 1

    by_session: dict[str, dict[str, Any]] = {}
    for row in run_rows:
        by_session.setdefault(str(row.get("signal_session")), {})[
            str(row.get("arm")).upper()
        ] = row.get("decision")
    compared_sessions = 0
    identical_sessions = 0
    for _session, arms in sorted(by_session.items()):
        champion = arms.get("CHAMPION")
        challenger = arms.get("CHALLENGER")
        if champion is None or challenger is None:
            continue
        compared_sessions += 1
        if _line_signature(champion) == _line_signature(challenger):
            identical_sessions += 1

    paired_delta = math.log(float(champion_growth / challenger_growth))
    degenerate = identical_points == len(points)
    reason = None
    if degenerate and compared_sessions and identical_sessions == compared_sessions:
        reason = (
            "双臂逐点阶梯全等且全部 RUN 会话决策逐字段相同 — 试验未产生差异暴露,"
            " 官方 Δ 结构性为 0 (champion ≡ challenger)"
        )
    elif degenerate:
        reason = "双臂逐点阶梯比值全等 — 无差异暴露 (RUN 决策同一性未确认)"
    return {
        "sessions": len(points),
        "identical_points": identical_points,
        "champion_log_growth": math.log(float(champion_growth)),
        "challenger_log_growth": math.log(float(challenger_growth)),
        "paired_delta_log": paired_delta,
        "run_sessions_compared": compared_sessions,
        "run_sessions_identical": identical_sessions,
        "degenerate": degenerate,
        "reason": reason,
    }


def _line_signature(decision: Mapping[str, Any]) -> tuple[tuple[Any, ...], ...]:
    """决策的 counterfactual line 归一签名 (零对比判定用, 不比非经济字段)。"""
    lines = decision.get("counterfactual_lines") or []
    signature = []
    for line in lines:
        if not isinstance(line, Mapping):
            continue
        signature.append(
            (
                line.get("security_id"),
                line.get("quantity"),
                line.get("limit_price_cents"),
                line.get("target_entry_session"),
                line.get("target_exit_session"),
            )
        )
    return tuple(sorted(signature, key=repr))


def _as_int(value: Any, arm: str, day: date) -> int:
    if type(value) is not int:
        raise TrialEvidenceError(
            "nav_rational_invalid",
            {"arm": arm, "as_of": day.isoformat(), "value": repr(value)},
        )
    return value


# ---------------------------------------------------------------------------
# 冻结评估尝试 (分量读数; 官方场景装配不复制)
# ---------------------------------------------------------------------------


def compute_frozen_component_bounds(
    points: Sequence[PairedNavPoint], sap: Mapping[str, Any]
) -> dict[str, Any]:
    """SAP 冻结参数下的分量下界; 块长语法不相容 = typed blocked 披露。"""
    params = {
        "bootstrap_method": sap.get("bootstrap_method"),
        "block_rule": sap.get("block_rule"),
        "repetitions": sap.get("repetitions"),
        "seed": sap.get("seed"),
        "one_sided_confidence_level": sap.get("one_sided_confidence_level"),
    }
    try:
        block_length = _sap_block_length(str(params["block_rule"]))
    except PairedStatisticsError as exc:
        return {
            "status": "blocked",
            "code": exc.code,
            "sap_block_rule": params["block_rule"],
            "note": (
                "密封 SAP 与冻结评估器块长语法不相容; 官方终评估"
                " (fixed_assessment_date) 会以同一 code fail-closed"
            ),
        }
    try:
        deltas = paired_daily_log_growth(points)
        confidence = float(params["one_sided_confidence_level"] or 0.0)
        bootstrap = block_bootstrap_lcb(
            deltas,
            method=str(params["bootstrap_method"]),
            block_length=block_length,
            repetitions=int(params["repetitions"] or 0),
            seed=int(params["seed"] or 0),
            confidence=confidence,
        )
        hac = newey_west_lcb(
            deltas, lag=min(4, len(deltas) - 1), confidence=confidence
        )
    except PairedStatisticsError as exc:
        return {
            "status": "blocked",
            "code": exc.code,
            "sap_block_rule": params["block_rule"],
        }
    mean = sum(deltas) / len(deltas)
    return {
        "status": "ok",
        "n_deltas": len(deltas),
        "mean_delta": mean,
        "bootstrap_lcb": bootstrap,
        "hac_lcb": hac,
        "block_length": block_length,
        "official_assembly_not_replicated": (
            "_scenario_assessment 的最保守 min-selection (bootstrap∧HAC∧"
            "时序折痕) 未在 v1 复制 —— 单一实现纪律; 本段分量读数不是官方"
            " LCB, 官方装配消费 replay 工件, live trial 终评估接线属"
            " 独立 frontier 项"
        ),
    }


# ---------------------------------------------------------------------------
# 决策 / 持仓 / coverage / pending / freshness
# ---------------------------------------------------------------------------


def _read_decisions(root: Path, trial_id: str) -> list[dict[str, Any]]:
    path = root / DECISIONS_DB
    if not path.is_file():
        return []
    conn = _ro_connect(path)
    try:
        _require_columns(
            conn, "trial_arm_decisions", ("signal_session", "arm", "decision_json")
        )
        rows = conn.execute(
            "SELECT signal_session, arm, decision_json FROM"
            " trial_arm_decisions WHERE trial_id = ? ORDER BY signal_session",
            (trial_id,),
        ).fetchall()
    finally:
        conn.close()
    parsed: list[dict[str, Any]] = []
    for session, arm, decision_json in rows:
        try:
            decision = json.loads(str(decision_json))
        except json.JSONDecodeError as exc:
            raise TrialEvidenceError(
                "decision_json_corrupt",
                {"signal_session": str(session), "arm": str(arm), "error": str(exc)},
            ) from exc
        if not type(decision) is dict:
            raise TrialEvidenceError(
                "decision_json_corrupt",
                {"signal_session": str(session), "arm": str(arm)},
            )
        if decision.get("artifact_kind") == "shadow_decision":
            if not decision.get("target_entry_session"):
                raise TrialEvidenceError(
                    "decision_entry_missing",
                    {"signal_session": str(session), "arm": str(arm)},
                )
            shape = "run"
        elif "reason" in decision:
            shape = "no_trade"
        else:
            raise TrialEvidenceError(
                "decision_shape_unknown",
                {"signal_session": str(session), "arm": str(arm)},
            )
        parsed.append(
            {
                "signal_session": str(session),
                "arm": str(arm),
                "shape": shape,
                "decision": decision,
            }
        )
    return parsed


def _read_positions(root: Path, arm: str) -> dict[str, list[dict[str, Any]]]:
    path = root / "arms" / arm / "capital.sqlite3"
    conn = _ro_connect(path)
    try:
        _require_columns(conn, "positions", POSITIONS_REQUIRED_COLUMNS)
        rows = conn.execute(
            "SELECT security_id, state, settled_quantity_units FROM positions"
            " ORDER BY security_id, position_lineage_id"
        ).fetchall()
    finally:
        conn.close()
    result: dict[str, list[dict[str, Any]]] = {"OPEN": [], "CLOSED": []}
    for security_id, state, quantity in rows:
        bucket = result.get(str(state))
        if bucket is None:
            raise TrialEvidenceError(
                "position_state_unknown",
                {"arm": arm, "security_id": str(security_id), "state": str(state)},
            )
        bucket.append(
            {
                "security_id": str(security_id),
                "settled_quantity_units": quantity,
            }
        )
    return result


def _arm_pending_exits(
    root: Path,
    arm: str,
    run_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """OPEN 持仓 + 决策行 target_exit_session 交叉 (行键 = security)。"""
    positions = _read_positions(root, arm)
    exit_by_security: dict[str, str] = {}
    for row in run_rows:
        if str(row["arm"]) != str(arm).upper():
            continue
        for line in row["decision"].get("counterfactual_lines") or []:
            security = line.get("security_id")
            exit_session = line.get("target_exit_session")
            if security is not None and exit_session is not None:
                exit_by_security.setdefault(str(security), str(exit_session))
    enriched = [
        {**position, "target_exit_session": exit_by_security.get(position["security_id"])}
        for position in positions["OPEN"]
    ]
    return {
        "open_positions": len(positions["OPEN"]),
        "closed_positions": len(positions["CLOSED"]),
        "positions": enriched,
    }


def _months_spanned(sessions: Sequence[date]) -> int:
    return len({(day.year, day.month) for day in sessions})


# ---------------------------------------------------------------------------
# exit_preflight (R243 Op1): 首次退出结算只读预检面
# ---------------------------------------------------------------------------


class _PreflightPositionRow(NamedTuple):
    position_lineage_id: str
    economic_lot_id: str
    security_id: str
    state: str
    settled_quantity_units: int
    opened_by_event_id: str


class _RawLedgerExitView:
    """``LedgerExitView`` on ``mode=ro&immutable=1`` sqlite3。

    零写纪律: 绝不构造 src ``CapitalRepository`` (其 ``__init__`` 落
    WAL/DDL 写副作用); 行形状镜像 ``GatewayTransactionContext``
    ``open_position_rows`` 的派生消费面 (纯读, 无版本增长)。
    """

    def __init__(self, path: Path) -> None:
        self._conn = _ro_connect(path)

    def open_position_rows(self) -> Sequence[_PreflightPositionRow]:
        _require_columns(self._conn, "positions", _PREFLIGHT_POSITION_COLUMNS)
        rows = self._conn.execute(
            "SELECT position_lineage_id, economic_lot_id, security_id, state,"
            " settled_quantity_units, opened_by_event_id FROM positions"
            " ORDER BY position_lineage_id"
        ).fetchall()
        return [_PreflightPositionRow(*row) for row in rows]

    def opening_event_for(self, event_id: str) -> tuple[str, str, str] | None:
        try:
            row = self._conn.execute(
                "SELECT economic_event_id, event_kind, effective_at"
                " FROM economic_events WHERE economic_event_id = ?",
                (str(event_id),),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            raise TrialEvidenceError(
                "economic_events_schema_drift", {"error": str(exc)}
            ) from exc
        if row is None:
            return None
        return (str(row[0]), str(row[1]), str(row[2]))

    def close(self) -> None:
        self._conn.close()


def _preflight_parse_date(value: Any, context: Mapping[str, Any]) -> date:
    text = str(value)
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise TrialEvidenceError(
            "decision_line_date_malformed", {**context, "value": text}
        ) from exc


def _preflight_slice_factory(
    calendar_dates: set[date], available_at: datetime
):
    """官方规则: signal session = 入场结算会话在权威日历上的前一会话;
    T+10 算术零 fork, 只经 ``derive_trading_schedule`` 单一实现。"""
    ordered = sorted(calendar_dates)

    def slice_for(entry_session: date):
        if entry_session not in calendar_dates:
            raise TrialEvidenceError(
                "exit_preflight_entry_session_not_in_calendar",
                {"entry_settlement_session": entry_session.isoformat()},
            )
        predecessors = [day for day in ordered if day < entry_session]
        if not predecessors:
            raise TrialEvidenceError(
                "exit_preflight_signal_session_missing",
                {"entry_settlement_session": entry_session.isoformat()},
            )
        try:
            return derive_trading_schedule(
                signal_session=predecessors[-1],
                calendar_dates=calendar_dates,
                available_at=available_at,
            )
        except TradingScheduleError as exc:
            raise TrialEvidenceError(
                exc.code, dict(getattr(exc, "details", {}))
            ) from exc

    return slice_for


def _preflight_expectations(
    run_rows: Sequence[Mapping[str, Any]], arm: str
) -> dict[str, LineExpectation]:
    """决策行 → LineExpectation (按 position_lineage_id); 缺字段 typed fail-closed。"""
    expectations: dict[str, LineExpectation] = {}
    for row in run_rows:
        if str(row["arm"]) != str(arm).upper():
            continue
        for line in row["decision"].get("counterfactual_lines") or []:
            shadow_line_id = line.get("shadow_line_id")
            security = line.get("security_id")
            qty = line.get("target_quantity_units")
            exit_session = line.get("target_exit_session")
            context = {"arm": arm, "shadow_line_id": str(shadow_line_id)}
            if not shadow_line_id or not security or qty is None or not exit_session:
                raise TrialEvidenceError(
                    "decision_line_identity_incomplete", context
                )
            lineage = _LINEAGE_PREFIX + str(shadow_line_id)
            if lineage in expectations:
                raise TrialEvidenceError(
                    "decision_line_duplicate", {**context, "position_lineage_id": lineage}
                )
            expectations[lineage] = LineExpectation(
                economic_lot_id=_LOT_PREFIX + str(shadow_line_id),
                security_id=str(security),
                quantity_units=int(qty),
                target_exit_session=_preflight_parse_date(exit_session, context),
                exit_limit_price_cents=EXIT_LIMIT_PRICE_CENTS,
            )
    return expectations


def _obligation_payload(
    obligation, published_bars: set[date]
) -> dict[str, Any]:
    exit_session = obligation.target_exit_session
    return {
        "security_id": str(obligation.security_id),
        "quantity_units": int(obligation.quantity_units),
        "signal_session": obligation.signal_session.isoformat(),
        "entry_settlement_session": obligation.entry_settlement_session.isoformat(),
        "target_exit_session": exit_session.isoformat(),
        "exit_limit_price_cents": int(obligation.exit_limit_price_cents),
        "bar_status": "published" if exit_session in published_bars else "pending",
    }


def _arm_exit_preflight(
    root: Path,
    arm: str,
    run_rows: Sequence[Mapping[str, Any]],
    calendar_dates: set[date],
    available_at: datetime,
    published_bars: set[date],
) -> dict[str, Any]:
    ledger = root / "arms" / arm / "capital.sqlite3"
    try:
        view = _RawLedgerExitView(ledger)
    except FileNotFoundError:
        return {"status": "arm_ledger_missing", "path": str(ledger)}
    try:
        try:
            obligations = derive_exit_obligations(
                view, _preflight_slice_factory(calendar_dates, available_at)
            )
        except ExitLivenessError as exc:
            return {
                "status": "derivation_error",
                "code": exc.code,
                "details": dict(exc.details),
            }
        except TrialEvidenceError as exc:
            return {
                "status": "derivation_error",
                "code": exc.code,
                "details": exc.details,
            }
        try:
            expectations = _preflight_expectations(run_rows, arm)
        except TrialEvidenceError as exc:
            return {
                "status": "derivation_error",
                "code": exc.code,
                "details": exc.details,
            }
        try:
            cross_check_exit_identity(obligations, expectations)
            cross: dict[str, Any] = {
                "status": "ok",
                "expected_lines": len(expectations),
            }
        except ExitLivenessError as exc:
            cross = {
                "status": "breach",
                "code": exc.code,
                "details": dict(exc.details),
            }
        return {
            "status": "ok",
            "open_obligations": len(obligations),
            "obligations": [
                _obligation_payload(obligation, published_bars)
                for obligation in obligations
            ],
            "cross_check": cross,
        }
    finally:
        view.close()


def _preflight_symmetry(arm_results: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    ok_arms = {
        arm: result for arm, result in arm_results.items() if result.get("status") == "ok"
    }
    if len(ok_arms) != len(arm_results) or len(ok_arms) < 2:
        return {
            "status": "not_comparable",
            "note": "有臂未达 ok, 对称性不判定 (如实披露, 不猜测)",
        }
    fingerprints = {
        arm: json.dumps(
            sorted(
                (
                    item["security_id"],
                    item["quantity_units"],
                    item["signal_session"],
                    item["target_exit_session"],
                )
                for item in result["obligations"]
            ),
            ensure_ascii=False,
            sort_keys=True,
        )
        for arm, result in ok_arms.items()
    }
    if len(set(fingerprints.values())) == 1:
        return {"status": "ok"}
    return {
        "status": "asymmetric",
        "detail": {arm: json.loads(value) for arm, value in fingerprints.items()},
    }


# ---------------------------------------------------------------------------
# closure (R245 Op1): 完局判定与结案读数面
#
# 完局谓词 mechanical: 全部 enrolled 会话 terminal (双臂 decision 行覆盖
# = decided, 或 spine 最新 revision = NO_RUN = finalize 终态) + 双臂零
# OPEN lot + 窗口 elapsed (最新 bar 会话 >= 最晚 assessment 会话)。
# blocked = 真实分歧 (undecided 会话 assessment <= 最新 bar, 或 OPEN lot
# target_exit_session <= 最新 bar); 其余 = in_progress。语义分工: 覆盖
# 矩阵/核销面归 operational_audit, 成交/费用事实归 settlements, 本段只
# 回答一个问题——trial 前向窗口是否已完整收口, 还差什么。
# ---------------------------------------------------------------------------

#: finalize 终态 (R41: 错过会话唯一官方出口是 finalize-missed 补 NO_RUN;
#: RUN/BLOCKED/NO_SIGNAL 等其余 revision 状态当前生产零写入方, 出现即
#: 如实披露 spine_status 且不冒充终态)。
_SPINE_TERMINAL_STATUS = "NO_RUN"


def _arm_open_lots(
    root: Path,
    arm: str,
    run_rows: Sequence[Mapping[str, Any]],
    latest_bar: str | None,
) -> dict[str, Any]:
    """OPEN lot 逐项披露 + 退出逾期判定 (target_exit_session <= 最新 bar)。"""
    positions = _read_positions(root, arm)
    exit_by_security: dict[str, str] = {}
    for row in run_rows:
        if str(row["arm"]) != str(arm).upper():
            continue
        for line in row["decision"].get("counterfactual_lines") or []:
            security = line.get("security_id")
            exit_session = line.get("target_exit_session")
            if security is not None and exit_session is not None:
                exit_by_security.setdefault(str(security), str(exit_session))
    lots = []
    for position in positions["OPEN"]:
        target = exit_by_security.get(str(position["security_id"]))
        lots.append(
            {
                "security_id": position["security_id"],
                "settled_quantity_units": position.get("settled_quantity_units"),
                "target_exit_session": target,
                "exit_overdue": bool(
                    target is not None
                    and latest_bar is not None
                    and target <= latest_bar
                ),
            }
        )
    return {"open_positions": len(positions["OPEN"]), "open_lots": lots}


def build_trial_closure(
    root: Path,
    trial_id: str,
    arms: Sequence[str],
    decisions: Sequence[Mapping[str, Any]],
    run_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """closure payload 段; spine 缺库 = typed skip (additive 形状守卫)。"""
    try:
        enrolled, revisions = read_spine(root)
    except TrialAuditError as exc:
        if exc.code == "store_missing":
            return {
                "status": "spine_unavailable",
                "note": (
                    "spine 报名面缺失 (启动未完成形态) — 完局判定跳过;"
                    " 既有读数形状不变 (additive key, 消费面 fail-open)"
                ),
            }
        raise TrialEvidenceError(exc.code, exc.details) from exc
    facts = load_governance_facts(root, trial_id)
    program = facts["trial"].get("research_program_id")
    enrolled = [s for s in enrolled if s.research_program_id == program]

    decided_by_session: dict[str, set[str]] = {}
    for row in decisions:
        decided_by_session.setdefault(row["signal_session"], set()).add(
            str(row["arm"]).upper()
        )
    arm_keys = {str(arm).upper() for arm in arms}
    latest_revision: dict[str, tuple[int, str]] = {}
    for rev in revisions:
        prior = latest_revision.get(rev.signal_session)
        if prior is None or rev.revision > prior[0]:
            latest_revision[rev.signal_session] = (rev.revision, rev.status)

    undecided: list[dict[str, Any]] = []
    decided_count = 0
    no_run_count = 0
    for row in enrolled:
        session = row.signal_session
        if arm_keys and arm_keys <= decided_by_session.get(session, set()):
            decided_count += 1
            continue
        status_pair = latest_revision.get(session)
        status = status_pair[1] if status_pair else None
        if status == _SPINE_TERMINAL_STATUS:
            no_run_count += 1
            continue
        undecided.append(
            {
                "signal_session": session,
                "assessment_date": row.assessment_date,
                "past_due": False,
                "spine_status": status,
            }
        )

    bars = read_bar_sessions(root)
    latest_bar = max(bars) if bars else None
    last_assessment = (
        max(row.assessment_date for row in enrolled) if enrolled else None
    )
    window_elapsed = bool(
        latest_bar is not None
        and last_assessment is not None
        and latest_bar >= last_assessment
    )
    for entry in undecided:
        entry["past_due"] = bool(
            latest_bar is not None and entry["assessment_date"] <= latest_bar
        )

    arm_states = {
        arm: _arm_open_lots(root, arm, run_rows, latest_bar) for arm in arms
    }
    undecided_past_due = [e for e in undecided if e["past_due"]]
    exit_overdue = any(
        lot["exit_overdue"]
        for state in arm_states.values()
        for lot in state["open_lots"]
    )
    all_closed = all(state["open_positions"] == 0 for state in arm_states.values())
    if undecided_past_due or exit_overdue:
        status = "blocked"
    elif not undecided and all_closed and window_elapsed:
        status = "complete"
    else:
        status = "in_progress"
    return {
        "status": status,
        "research_program_id": program,
        "last_assessment_session": last_assessment,
        "latest_bar_session": latest_bar,
        "window_elapsed": window_elapsed,
        "counts": {
            "enrolled": len(enrolled),
            "decided": decided_count,
            "no_run_terminal": no_run_count,
            "undecided": len(undecided),
        },
        "undecided_sessions": undecided,
        "arms": arm_states,
    }


def build_settlement_readout(
    root: Path,
    arms: Sequence[str],
    run_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """settlements payload 段 (R244 Op1): CLOSED lot 退出成交事实冷读披露。

    零结算 = typed ``none_yet`` (合法形态); 费用以平仓会话作用域关联
    (台账列级 lot 关联为 null), 同会话多 lot typed 歧义不猜测; 已实现
    净额显式 proxy 标注 (宪法 #2: 诊断非官方 outcome)。
    """
    arm_results = {
        arm: _arm_settlements(root, arm, run_rows) for arm in arms
    }
    if all(result.get("status") == "none_yet" for result in arm_results.values()):
        return {"status": "none_yet", "arms": arm_results}
    symmetry = _settlement_symmetry(arm_results)
    findings = any(
        result.get("status") not in ("ok", "none_yet")
        for result in arm_results.values()
    ) or symmetry.get("status") != "ok"
    return {
        "status": "findings" if findings else "ok",
        "arms": arm_results,
        "paired_symmetry": symmetry,
    }


def _arm_settlements(
    root: Path,
    arm: str,
    run_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    path = root / "arms" / arm / "capital.sqlite3"
    try:
        conn = _ro_connect(path)
    except FileNotFoundError:
        return {"status": "arm_ledger_missing", "path": str(path)}
    try:
        try:
            closed = conn.execute(
                "SELECT position_lineage_id, economic_lot_id, security_id,"
                " cost_basis_cents, opened_by_event_id FROM positions"
                " WHERE state = 'CLOSED' ORDER BY position_lineage_id"
            ).fetchall()
        except sqlite3.OperationalError as exc:
            return {
                "status": "error",
                "code": "positions_schema_drift",
                "details": {"error": str(exc)},
            }
        if not closed:
            return {"status": "none_yet", "closed_lots": 0}
        fills: dict[str, dict[str, Any]] = {}
        for lineage, lot, security, cost_basis, opened_by in closed:
            try:
                events = conn.execute(
                    "SELECT economic_event_id, effective_at FROM economic_events"
                    " WHERE economic_lot_id = ? AND event_kind = 'TRADE_EXECUTED'"
                    " AND economic_event_id != ? ORDER BY effective_at",
                    (str(lot), str(opened_by)),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                return {
                    "status": "error",
                    "code": "economic_events_schema_drift",
                    "details": {"error": str(exc)},
                }
            if len(events) != 1:
                return {
                    "status": (
                        "closed_without_exit_fill"
                        if not events
                        else "multiple_exit_fills"
                    ),
                    "lot": {
                        "position_lineage_id": str(lineage),
                        "economic_lot_id": str(lot),
                    },
                    "exit_events": [str(row[0]) for row in events],
                }
            fills[str(lineage)] = {
                "lot": str(lot),
                "security_id": str(security),
                "cost_basis_cents": int(cost_basis or 0),
                "event_id": str(events[0][0]),
                "exit_session": str(events[0][1])[:10],
            }
        # 会话作用域费用关联: 先收集全部平仓会话, 同会话多 lot = 歧义
        session_lots: dict[str, list[str]] = {}
        for lineage, info in fills.items():
            session_lots.setdefault(info["exit_session"], []).append(lineage)
        fee_association: dict[str, Any] = {"status": "session_scoped"}
        session_fees: dict[str, int | None] = {}
        for session, lot_lineages in session_lots.items():
            if len(lot_lineages) > 1:
                fee_association = {
                    "status": "ambiguous",
                    "session": session,
                    "lot_count": len(lot_lineages),
                }
                session_fees[session] = None
                continue
            try:
                fee_rows = conn.execute(
                    "SELECT economic_event_id FROM economic_events"
                    " WHERE event_kind = 'FEE_CHARGED' AND effective_at LIKE ?",
                    (f"{session}%",),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                return {
                    "status": "error",
                    "code": "economic_events_schema_drift",
                    "details": {"error": str(exc)},
                }
            total = 0
            for (fee_event_id,) in fee_rows:
                legs = conn.execute(
                    "SELECT direction, cash_amount_cents FROM"
                    " economic_event_legs WHERE economic_event_id = ?",
                    (fee_event_id,),
                ).fetchall()
                for direction, cash in legs:
                    if direction == "DEBIT" and cash is not None:
                        total += int(cash)
            session_fees[session] = total
        try:
            expectations = _preflight_expectations(run_rows, arm)
        except TrialEvidenceError as exc:
            return {
                "status": "error",
                "code": exc.code,
                "details": exc.details,
            }
        settlements: list[dict[str, Any]] = []
        for lineage, info in fills.items():
            try:
                legs = conn.execute(
                    "SELECT asset_kind, direction, cash_amount_cents,"
                    " quantity_units FROM economic_event_legs"
                    " WHERE economic_event_id = ?",
                    (info["event_id"],),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                return {
                    "status": "error",
                    "code": "economic_event_legs_schema_drift",
                    "details": {"error": str(exc)},
                }
            proceeds = sum(
                int(cash)
                for kind, direction, cash, _ in legs
                if kind == "CASH" and direction == "CREDIT" and cash is not None
            )
            quantity = sum(
                int(qty)
                for kind, _, _, qty in legs
                if kind == "SECURITY" and qty is not None
            )
            if not legs or proceeds <= 0 or quantity <= 0:
                return {
                    "status": "error",
                    "code": "exit_leg_shape_unexpected",
                    "details": {"event_id": info["event_id"], "legs": len(legs)},
                }
            fees = session_fees.get(info["exit_session"])
            net = (
                None
                if fees is None
                else proceeds - info["cost_basis_cents"] - fees
            )
            expected = expectations.get(lineage)
            target = (
                expected.target_exit_session.isoformat() if expected else None
            )
            deferral = (
                None
                if target is None or target == info["exit_session"]
                else {
                    "target_exit_session": target,
                    "actual_exit_session": info["exit_session"],
                }
            )
            settlements.append(
                {
                    "security_id": info["security_id"],
                    "quantity_units": quantity,
                    "exit_session": info["exit_session"],
                    "proceeds_cents": proceeds,
                    "exit_fees_cents": fees,
                    "cost_basis_cents": info["cost_basis_cents"],
                    "realized_net_proxy_cents": net,
                    "realized_note": "proxy (诊断非官方 outcome)",
                    "deferral": deferral,
                }
            )
        settlements.sort(key=lambda item: item["security_id"])
        return {
            "status": "ok",
            "settlements": settlements,
            "fee_association": fee_association,
        }
    finally:
        conn.close()


def _settlement_symmetry(
    arm_results: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    ok_arms = {
        arm: result
        for arm, result in arm_results.items()
        if result.get("status") == "ok"
    }
    if len(ok_arms) != len(arm_results) or len(ok_arms) < 2:
        return {
            "status": "not_comparable",
            "note": "有臂未达 ok, 对称性不判定 (如实披露, 不猜测)",
        }
    fingerprints = {
        arm: json.dumps(
            sorted(
                (
                    item["security_id"],
                    item["quantity_units"],
                    item["exit_session"],
                    item["proceeds_cents"],
                    item["exit_fees_cents"],
                )
                for item in result["settlements"]
            ),
            ensure_ascii=False,
            sort_keys=True,
        )
        for arm, result in ok_arms.items()
    }
    if len(set(fingerprints.values())) == 1:
        return {"status": "ok"}
    return {
        "status": "asymmetric",
        "detail": {arm: json.loads(v) for arm, v in fingerprints.items()},
    }


def build_exit_preflight(
    root: Path,
    arms: Sequence[str],
    run_rows: Sequence[Mapping[str, Any]],
    *,
    published_bars: set[date],
    calendar_dates: set[date] | None,
) -> dict[str, Any]:
    """exit_preflight payload 段; calendar 缺席 = typed skip (additive 形状守卫)。"""
    if calendar_dates is None:
        return {
            "status": "calendar_unavailable",
            "note": (
                "权威日历未提供 (既有调用面/日历文件缺失) — 退出预检跳过;"
                " 既有读数形状不变 (additive key, 消费面 fail-open)"
            ),
        }
    arm_results = {
        arm: _arm_exit_preflight(
            root, arm, run_rows, calendar_dates, datetime.now(timezone.utc), published_bars
        )
        for arm in arms
    }
    symmetry = _preflight_symmetry(arm_results)
    findings = any(
        result.get("status") != "ok"
        or result.get("cross_check", {}).get("status") != "ok"
        for result in arm_results.values()
    ) or symmetry.get("status") != "ok"
    return {
        "status": "findings" if findings else "ready",
        "arms": arm_results,
        "paired_symmetry": symmetry,
    }


def collect_evidence(
    root: Path,
    trial_id: str,
    arms: Sequence[str] = ("champion", "challenger"),
    *,
    calendar_dates: set[date] | None = None,
) -> dict[str, Any]:
    """全量只读证据 payload; 缺治理库 = 合法启动形态 (not_seeded)。"""
    facts = load_governance_facts(root, trial_id)
    if not facts:
        return {
            "trial_id": trial_id,
            "status": "not_seeded",
            "paired_points": 0,
        }
    try:
        bars = read_bar_sessions(root)
    except TrialAuditError as exc:
        raise TrialEvidenceError(exc.code, exc.details) from exc
    decisions = _read_decisions(root, trial_id)
    run_rows = [row for row in decisions if row["shape"] == "run"]
    try:
        points = build_paired_points(root, arms)
    except FileNotFoundError as exc:
        raise TrialEvidenceError(
            "arm_ledger_missing", {"path": str(exc)}
        ) from exc
    sessions = [point.session for point in points]
    ladder_sessions = [sessions[0]] if sessions else []
    if len(sessions) > 1:
        ladder_sessions = sessions
    ratio_sessions = _arm_ratio_sessions(
        _read_arm_nav_rows(root, arms[0])
    )
    pending_exits = {
        arm: _arm_pending_exits(root, arm, run_rows) for arm in arms
    }
    tickers = {
        arm: len(
            {
                position["security_id"]
                for bucket in _read_positions(root, arm).values()
                for position in bucket
            }
        )
        for arm in arms
    }
    coverage = {
        "thresholds": COVERAGE_THRESHOLDS,
        "official_mature_outcomes": None,
        "official_decision_days": None,
        "official_effective_sample_size": None,
        "note": (
            "官方谓词依赖 Outcome Finalizer / 消费台账对 live trial 的接线,"
            " v1 不可推导显式 null; 资本面代理计数单独披露 (proxy, 非官方"
            " outcome 判定)"
        ),
        "proxies": {
            "sessions_with_pairs_any": len({row["signal_session"] for row in decisions}),
            "sessions_with_run_pairs": len({row["signal_session"] for row in run_rows}),
            "mature_outcome_proxy": {
                arm: pending_exits[arm]["closed_positions"] for arm in arms
            },
            "mature_outcome_proxy_champion": pending_exits[arms[0]]["closed_positions"],
            "mature_outcome_proxy_challenger": pending_exits[arms[-1]]["closed_positions"],
            "distinct_tickers_champion": tickers[arms[0]],
            "distinct_tickers_challenger": tickers[arms[-1]],
            "months_spanned_ladder": _months_spanned(ratio_sessions),
        },
    }
    latest_nav_as_of = max(ratio_sessions).isoformat() if ratio_sessions else None
    latest_bar = max(bars) if bars else None
    payload: dict[str, Any] = {
        "trial_id": trial_id,
        "status": "ok",
        "trial": {
            "minimum_economic_effect": facts["trial"].get("minimum_economic_effect"),
            "fixed_assessment_date": facts["trial"].get("fixed_assessment_date"),
        },
        "sap": {
            "primary_metric": facts["sap"].get("primary_metric"),
            "execution_mode": facts["sap"].get("execution_mode"),
            "bootstrap_method": facts["sap"].get("bootstrap_method"),
            "block_rule": facts["sap"].get("block_rule"),
            "repetitions": facts["sap"].get("repetitions"),
            "seed": facts["sap"].get("seed"),
            "one_sided_confidence_level": facts["sap"].get(
                "one_sided_confidence_level"
            ),
        },
        "paired_points": len(points),
        "contrast": compute_trial_contrast(points, run_rows),
        "first_session": sessions[0].isoformat() if sessions else None,
        "last_session": sessions[-1].isoformat() if sessions else None,
        "frozen_evaluation": compute_frozen_component_bounds(
            points, facts["sap"]
        ),
        "coverage": coverage,
        "pending_exits": pending_exits,
        "exit_preflight": build_exit_preflight(
            root,
            arms,
            run_rows,
            published_bars={date.fromisoformat(key) for key in bars},
            calendar_dates=calendar_dates,
        ),
        "settlements": build_settlement_readout(root, arms, run_rows),
        "closure": build_trial_closure(root, trial_id, arms, decisions, run_rows),
        "freshness": {
            "latest_bar_session": latest_bar,
            "latest_nav_as_of": latest_nav_as_of,
        },
        "decision_summary": {
            "total": len(decisions),
            "run": len(run_rows),
            "no_trade": len(decisions) - len(run_rows),
        },
    }
    return payload


def render_human(payload: Mapping[str, Any]) -> str:
    lines: list[str] = []
    if payload.get("status") == "not_seeded":
        return (
            f"v3 Trial 证据消费面: trial {payload['trial_id']} 尚未封存"
            " (governance 缺行) — 合法启动形态, 零读数\n"
        )
    lines.append(f"━━━ v3 Trial 前向证据 ({payload['trial_id']}) ━━━")
    lines.append(
        "阶梯: {} 比率点 ({} → {}) · 决策 {} 行 / RUN {} / 无交易 {}".format(
            payload["paired_points"],
            payload["first_session"],
            payload["last_session"],
            payload["decision_summary"]["total"],
            payload["decision_summary"]["run"],
            payload["decision_summary"]["no_trade"],
        )
    )
    contrast = payload.get("contrast")
    if isinstance(contrast, dict):
        if contrast.get("degenerate"):
            lines.append(
                f"对比: ⚠ 退化 — {contrast['reason']}"
                f" (RUN 会话逐字段相同 {contrast['run_sessions_identical']}"
                f"/{contrast['run_sessions_compared']} · 逐点全等"
                f" {contrast['identical_points']}/{contrast['sessions']})"
            )
        else:
            lines.append(
                f"对比: Δlog={contrast['paired_delta_log']:+.6f}"
                f" · champ {contrast['champion_log_growth']:+.6f}"
                f" / chall {contrast['challenger_log_growth']:+.6f}"
                f" · 差异会话"
                f" {contrast['run_sessions_compared'] - contrast['run_sessions_identical']}"
                f"/{contrast['run_sessions_compared']}"
            )
    frozen = payload["frozen_evaluation"]
    if frozen["status"] == "blocked":
        lines.append(
            "冻结评估: ⚠ BLOCKED code={} (SAP block_rule={!r}) — {}".format(
                frozen.get("code"),
                frozen.get("sap_block_rule"),
                frozen.get("note", "官方终评估将同码 fail-closed"),
            )
        )
    else:
        lines.append(
            "冻结评估分量: n={} · mean_delta={:.8f} · bootstrap_lcb={:.8f}"
            " · hac_lcb={:.8f} (block_length={}; 非官方 LCB)".format(
                frozen["n_deltas"],
                frozen["mean_delta"],
                frozen["bootstrap_lcb"],
                frozen["hac_lcb"],
                frozen["block_length"],
            )
        )
    coverage = payload["coverage"]
    proxies = coverage["proxies"]
    lines.append(
        "coverage 代理 (官方谓词不可推导=null): RUN 会话 {} · 成熟 proxy"
        " chal={} / champ={} · 月跨度 {} (阈值 12) · 票数 champ={} (阈值 80)".format(
            proxies["sessions_with_run_pairs"],
            proxies["mature_outcome_proxy_challenger"],
            proxies["mature_outcome_proxy_champion"],
            proxies["months_spanned_ladder"],
            proxies["distinct_tickers_champion"],
        )
    )
    for arm, pending in payload["pending_exits"].items():
        for position in pending["positions"]:
            lines.append(
                "待出场 [{}]: {} ×{} → 评估日 {}".format(
                    arm,
                    position["security_id"],
                    position["settled_quantity_units"],
                    position.get("target_exit_session") or "未知",
                )
            )
    freshness = payload["freshness"]
    lines.append(
        "新鲜度: 最新 bar {} · 最新 NAV {}".format(
            freshness["latest_bar_session"], freshness["latest_nav_as_of"]
        )
    )
    preflight = payload.get("exit_preflight") or {}
    if preflight and preflight.get("status") != "calendar_unavailable":
        bar_text = {"published": "已发布", "pending": "待发布(预期)"}
        for arm, result in preflight.get("arms", {}).items():
            for item in result.get("obligations", []):
                lines.append(
                    "退出预检 [{}]: {} ×{} → 信号 {} · 入场结算 {} · 退出 {}"
                    " (限价下限 {} 分) · bar {}".format(
                        arm,
                        item["security_id"],
                        item["quantity_units"],
                        item["signal_session"],
                        item["entry_settlement_session"],
                        item["target_exit_session"],
                        item["exit_limit_price_cents"],
                        bar_text[item["bar_status"]],
                    )
                )
            if result.get("status") == "derivation_error":
                lines.append(
                    "退出预检派生失败 [{}]: ⚠ {} {}".format(
                        arm, result.get("code"), result.get("details") or {}
                    )
                )
                continue
            cross = result.get("cross_check") or {}
            if cross.get("status") != "ok":
                lines.append(
                    "退出预检交叉核对 [{}]: ⚠ {} {}".format(
                        arm, cross.get("code"), cross.get("details") or {}
                    )
                )
        symmetry = preflight.get("paired_symmetry") or {}
        if symmetry.get("status") == "ok":
            lines.append("退出预检双臂对称: ok")
        elif symmetry.get("status") == "asymmetric":
            lines.append(
                "退出预检双臂对称: ⚠ asymmetric {}".format(
                    symmetry.get("detail") or ""
                )
            )
    settlements = payload.get("settlements") or {}
    if settlements.get("status") == "none_yet":
        lines.append("结算读数: 暂无已平仓 lot (none_yet)")
    elif settlements:
        for arm, result in settlements.get("arms", {}).items():
            status = result.get("status")
            if status == "none_yet":
                continue
            if status in ("closed_without_exit_fill", "multiple_exit_fills"):
                lines.append(
                    "结算 [{}]: ⚠ {} {}".format(
                        arm, status, result.get("lot") or result.get("exit_events") or ""
                    )
                )
                continue
            if status == "error":
                lines.append(
                    "结算 [{}]: ⚠ {} {}".format(
                        arm, result.get("code"), result.get("details") or {}
                    )
                )
                continue
            for item in result.get("settlements", []):
                fees = item.get("exit_fees_cents")
                net = item.get("realized_net_proxy_cents")
                deferral = item.get("deferral")
                lines.append(
                    "结算 [{}]: {} ×{} → 退出 {} · proceeds {} 分 · 费用 {} ·"
                    " 已实现净额 proxy {} 分{}".format(
                        arm,
                        item["security_id"],
                        item["quantity_units"],
                        item["exit_session"],
                        item["proceeds_cents"],
                        "歧义" if fees is None else "{} 分".format(fees),
                        "歧义" if net is None else "{} 分".format(net),
                        ""
                        if not deferral
                        else " · 顺延 {}→{}".format(
                            deferral["target_exit_session"],
                            deferral["actual_exit_session"],
                        ),
                    )
                )
        sym = settlements.get("paired_symmetry") or {}
        if sym.get("status") == "ok":
            lines.append("结算双臂对称: ok")
        elif sym.get("status") == "asymmetric":
            lines.append(
                "结算双臂对称: ⚠ asymmetric {}".format(sym.get("detail") or "")
            )
    closure = payload.get("closure") or {}
    if closure:
        if closure.get("status") == "spine_unavailable":
            lines.append("完局判定: spine 缺席 (skipped)")
        else:
            counts = closure.get("counts") or {}
            lines.append(
                "完局判定: {} · 报名 {} = decided {} + NO_RUN {} + 未决 {}"
                " · 窗口 elapsed {} (bar {} / 最晚 assessment {})".format(
                    closure.get("status"),
                    counts.get("enrolled"),
                    counts.get("decided"),
                    counts.get("no_run_terminal"),
                    counts.get("undecided"),
                    closure.get("window_elapsed"),
                    closure.get("latest_bar_session"),
                    closure.get("last_assessment_session"),
                )
            )
            for entry in closure.get("undecided_sessions") or []:
                lines.append(
                    "未决 [{}]: assessment {}{}{}".format(
                        entry["signal_session"],
                        entry["assessment_date"],
                        " · 逾期未决" if entry.get("past_due") else "",
                        " · spine_status={}".format(entry["spine_status"])
                        if entry.get("spine_status")
                        else "",
                    )
                )
            for arm, state in (closure.get("arms") or {}).items():
                for lot in state.get("open_lots") or []:
                    lines.append(
                        "OPEN [{}]: {} ×{} → 退出 {}{}".format(
                            arm,
                            lot["security_id"],
                            lot.get("settled_quantity_units"),
                            lot.get("target_exit_session"),
                            " · 逾期未平" if lot.get("exit_overdue") else "",
                        )
                    )
    return "\n".join(lines) + "\n"


def render_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="v3 官方 Trial 累积前向证据只读消费面 (零写入)"
    )
    parser.add_argument("--trial-root", default="data/v3_trial_root")
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--arms", default="champion,challenger")
    parser.add_argument("--calendar", default="data/reports/trade_calendar.json")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    calendar_dates: set[date] | None = None
    try:
        calendar_dates = load_authoritative_dates(args.calendar)
    except (OSError, TradingScheduleError):
        calendar_dates = None  # calendar_unavailable 形态在 payload 内如实披露
    try:
        payload = collect_evidence(
            Path(args.trial_root),
            args.trial_id,
            tuple(args.arms.split(",")),
            calendar_dates=calendar_dates,
        )
    except TrialEvidenceError as exc:
        print(
            json.dumps(
                {"ok": False, "errors": [exc.code], "details": exc.details},
                ensure_ascii=False,
            )
        )
        return 3
    if args.as_json:
        print(render_json(payload))
    else:
        print(render_human(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
