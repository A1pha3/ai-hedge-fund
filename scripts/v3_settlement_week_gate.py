#!/usr/bin/env python3
"""v3 结算周就绪门 (settlement-week readiness gate) — 只读聚合器 (R249 Op1)。

2026-09-22 首次真实退出结算 (双臂 600162.SH ×300) 前的就绪判定此前是
「多条命令 + 人工判读」: runbook 步 0 身份巡检 + ``v3_trial_evidence.py``
closure/exit_preflight/settlements 三段人读 + bar 源新鲜度人工对表。本工具
把 runbook 结算前检查清单固化为恰一 typed 判定行 (verdict 行在第一行,
R247/R248 consumer 恰一行契约同族), 供周末/结算日窗口一键可重验。

零谓词 fork: 每个 check 只消费既有单一实现 —
  identity       verify_identity_directory          (src, runbook 步 0 巡检)
  quiescence     v3_settlement_preflight 守卫 helper (R246 冷读信任前提)
  evidence       collect_evidence 单次冷读           (R225 单一实现)
  closure        payload["closure"] 段               (R245 完局/逾期谓词)
  exit_preflight payload["exit_preflight"] 段        (R243 义务派生+对称)
  bar_source     最新真实 daily_*.csv vs latest_bar  (一致性核查, 零新阈值)

verdict 决策树 (机械序, 全 check 评估完再判定):
  任一 check FAIL            → GATE_NOT_READY checks=<声明序逗连>  rc=1
  全绿且有 OPEN lot          → GATE_READY exit=<earliest> arms=<n> rc=0
  全绿无 OPEN:
    settlements none_yet     → GATE_NOT_APPLICABLE reason=no_open_obligations
    closure complete         → GATE_SETTLED closed_lots=<sum>      rc=0
    其余                     → GATE_NOT_APPLICABLE reason=between_cohorts

fail-closed 方向: 不可读的 check 不能算绿 — evidence 冷读 typed 失败 →
``GATE_EVIDENCE_UNAVAILABLE code=<code>`` rc=3 (无 verdict 行, 无人可误读);
trial 未播种 → evidence FAIL 而非 skip。零写自证同 R246 最响语义: trial
root 与 identity 目录 tree digest 前后相等, 不等 → ``GATE_ROOT_MUTATED``
rc=4 (纯读路径下即工具自身越界)。

与 R246 ``v3_settlement_preflight.py`` 互补不重叠: gate = 廉价随时可跑的
就绪读面 (秒级, 零副本); preflight = 近结算日的深演练 (隔离副本全链预演)。
本工具不构成权限、不推进任何义务 (宪法 #9 义务照常由夜链 advance 推进)。
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Sequence

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
for _path in (_REPO_ROOT, str(Path(__file__).resolve().parent)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from scripts.v3_settlement_preflight import (  # noqa: E402
    SettlementPreflightError,
    _assert_no_symlinks,
    _assert_wal_quiescent,
    _tree_digest,
)
from scripts.v3_trial_evidence import (  # noqa: E402
    TrialEvidenceError,
    collect_evidence,
)
from src.screening.offensive.v3.evidence.governance_identity import (  # noqa: E402
    GovernanceIdentityError,
    verify_identity_directory,
)
from src.screening.offensive.v3.evidence.trading_schedule import (  # noqa: E402
    TradingScheduleError,
    load_authoritative_dates,
)

#: check 声明序 (NOT_READY checks= 串与逐行输出的确定性来源)。
CHECK_ORDER = (
    "identity",
    "quiescence",
    "evidence",
    "closure",
    "exit_preflight",
    "bar_source",
)

_BAR_STEM_RE = re.compile(r"^daily_(\d{8})$")


class GateEvidenceUnavailable(RuntimeError):
    """evidence 冷读失败 (fail-closed: 无 verdict 行, rc=3)。"""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _closed_lot_count(state: dict[str, Any]) -> int:
    """settlements 臂状态的 closed lot 计数 (两种既有形态):
    none_yet 短路形态带 ``closed_lots`` 计数, ok 形态带 ``settlements`` 列表。"""
    items = state.get("settlements")
    if items is not None:
        return len(items)
    return int(state.get("closed_lots") or 0)


def _check(name: str, ok: bool, code: str | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "status": "ok" if ok else "fail",
        **({} if code is None else {"code": code}),
    }


def _compact(session: str | None) -> str | None:
    return session.replace("-", "") if session else None


def _open_lots_by_arm(closure: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    arms = closure.get("arms") or {}
    return {
        str(arm): list(state.get("open_lots") or [])
        for arm, state in arms.items()
        if isinstance(state, dict)
    }


def _closure_check(closure: dict[str, Any], open_by_arm: dict[str, list]) -> dict[str, Any]:
    """closure 段判定 (R245 谓词消费面); fail 子形态固定判定序:
    spine 缺席 → past_due 扫描 → exit_overdue 扫描 → latest_bar 缺席 →
    status 粗码兜底。精确码先于 status 兜底 — blocked 世界 (past_due/
    exit_overdue 的载体形态) 必须落到精确子码, 否则该码经真实输入不可达
    (R249 Op2 attempt 1 判定序缺陷的修复, verdict 行为不变)。"""

    def fail(code: str) -> dict[str, Any]:
        return _check("closure", False, code)

    status = closure.get("status")
    if status == "spine_unavailable":
        return fail("closure_spine_unavailable")
    for entry in closure.get("undecided_sessions") or []:
        if entry.get("past_due"):
            return fail("closure_past_due_undecided")
    if any(lot.get("exit_overdue") for lots in open_by_arm.values() for lot in lots):
        return fail("closure_exit_overdue")
    open_total = sum(len(lots) for lots in open_by_arm.values())
    latest_bar = closure.get("latest_bar_session")
    if open_total and latest_bar is None:
        return fail("closure_latest_bar_missing")
    if status not in ("in_progress", "complete"):
        return fail("closure_status_unexpected")
    return _check("closure", True)


def _preflight_check(
    preflight: dict[str, Any], open_by_arm: dict[str, list]
) -> dict[str, Any]:
    """exit_preflight 段判定; 无 OPEN 世界 skip→ok (settlements 面接管)。"""
    open_total = sum(len(lots) for lots in open_by_arm.values())
    if not open_total:
        return _check("exit_preflight", True)
    if preflight.get("status") != "ready":
        return _check("exit_preflight", False, "exit_preflight_not_ready")
    symmetry = preflight.get("paired_symmetry") or {}
    if symmetry.get("status") != "ok":
        return _check("exit_preflight", False, "exit_preflight_asymmetric")
    obligations = sum(
        int(state.get("open_obligations") or 0)
        for state in (preflight.get("arms") or {}).values()
        if isinstance(state, dict)
    )
    if obligations < 1:
        return _check("exit_preflight", False, "exit_preflight_no_obligations")
    return _check("exit_preflight", True)


def _bar_source_check(
    bar_source: Path | None, latest_bar: str | None
) -> dict[str, Any]:
    """bar 源一致性: 最新真实快照 >= trial 已消费的最新 bar (零新阈值)。"""
    if latest_bar is None:
        return _check("bar_source", True)
    target = _compact(latest_bar)
    if bar_source is None or not Path(bar_source).is_dir():
        return _check("bar_source", False, "bar_source_unavailable")
    stems = [
        match.group(1)
        for match in (
            _BAR_STEM_RE.match(path.stem) for path in Path(bar_source).glob("*.csv")
        )
        if match
    ]
    if not stems:
        return _check("bar_source", False, "bar_source_unavailable")
    if max(stems) < target:
        return _check("bar_source", False, "bar_source_behind")
    return _check("bar_source", True)


def evaluate(
    root: Path,
    trial_id: str,
    *,
    arms: Sequence[str] = ("champion", "challenger"),
    identity_dir: Path,
    calendar_dates: set | None = None,
    bar_source: Path | None = None,
) -> dict[str, Any]:
    """全 check 评估 (只读) → verdict payload; evidence 冷读失败 raise。"""
    checks: dict[str, dict[str, Any]] = {}

    try:
        verify_identity_directory(Path(identity_dir))
        checks["identity"] = _check("identity", True)
    except GovernanceIdentityError as exc:
        checks["identity"] = _check("identity", False, exc.code)

    try:
        _assert_no_symlinks(Path(root))
        _assert_wal_quiescent(Path(root))
        checks["quiescence"] = _check("quiescence", True)
    except SettlementPreflightError as exc:
        checks["quiescence"] = _check("quiescence", False, exc.code)

    try:
        payload = collect_evidence(
            Path(root), trial_id, tuple(arms), calendar_dates=calendar_dates
        )
    except TrialEvidenceError as exc:
        raise GateEvidenceUnavailable(exc.code) from exc
    except sqlite3.DatabaseError as exc:
        # 垃圾字节/非库文件: 同样响亮 rc=3 无 verdict 行 (只换异常类型,
        # 不把任何失败伪装成绿 — fail-closed 方向不变)。
        raise GateEvidenceUnavailable("evidence_unreadable") from exc

    if payload.get("status") == "not_seeded":
        checks["evidence"] = _check("evidence", False, "trial_not_seeded")
        closure: dict[str, Any] = {}
        preflight: dict[str, Any] = {}
        latest_bar = None
        open_by_arm: dict[str, list] = {}
    else:
        checks["evidence"] = _check("evidence", True)
        closure = payload.get("closure") or {}
        preflight = payload.get("exit_preflight") or {}
        latest_bar = closure.get("latest_bar_session")
        open_by_arm = _open_lots_by_arm(closure)
        if not closure:
            checks["closure"] = _check("closure", False, "closure_missing")
            checks["exit_preflight"] = _check(
                "exit_preflight", False, "exit_preflight_missing"
            )

    if "closure" not in checks:
        checks["closure"] = _closure_check(closure, open_by_arm)
    if "exit_preflight" not in checks:
        checks["exit_preflight"] = _preflight_check(preflight, open_by_arm)
    checks["bar_source"] = _bar_source_check(bar_source, latest_bar)

    ordered = [checks[name] for name in CHECK_ORDER]
    red = [c["name"] for c in ordered if c["status"] == "fail"]
    payload_out: dict[str, Any] = {
        "trial_id": trial_id,
        "checks": ordered,
        "latest_bar_session": latest_bar,
        "open_lots_total": sum(len(lots) for lots in open_by_arm.values()),
    }
    if red:
        payload_out["verdict"] = "NOT_READY"
        payload_out["verdict_line"] = "GATE_NOT_READY checks=" + ",".join(red)
        payload_out["failed_checks"] = red
        return payload_out

    if open_by_arm and payload_out["open_lots_total"]:
        targets = sorted(
            lot.get("target_exit_session") or ""
            for lots in open_by_arm.values()
            for lot in lots
        )
        arms_with_lots = sum(1 for lots in open_by_arm.values() if lots)
        earliest = targets[0] if targets else ""
        payload_out["verdict"] = "READY"
        payload_out["earliest_target_exit_session"] = earliest
        payload_out["arms_with_open_lots"] = arms_with_lots
        payload_out["verdict_line"] = (
            f"GATE_READY exit={earliest} arms={arms_with_lots}"
        )
        return payload_out

    settlements = payload.get("settlements") or {}
    if settlements.get("status") == "none_yet":
        payload_out["verdict"] = "NOT_APPLICABLE"
        payload_out["reason"] = "no_open_obligations"
        payload_out["verdict_line"] = "GATE_NOT_APPLICABLE reason=no_open_obligations"
        return payload_out
    if closure.get("status") == "complete":
        closed = sum(
            _closed_lot_count(state)
            for state in (settlements.get("arms") or {}).values()
            if isinstance(state, dict)
        )
        payload_out["verdict"] = "SETTLED"
        payload_out["closed_lots"] = closed
        payload_out["verdict_line"] = f"GATE_SETTLED closed_lots={closed}"
        return payload_out
    payload_out["verdict"] = "NOT_APPLICABLE"
    payload_out["reason"] = "between_cohorts"
    payload_out["verdict_line"] = "GATE_NOT_APPLICABLE reason=between_cohorts"
    return payload_out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="v3 结算周就绪门 — 只读聚合器 (恰一 typed 判定, 零写入)"
    )
    parser.add_argument("--trial-root", default="data/v3_trial_root")
    parser.add_argument("--trial-id", default="trial-btst-regime-r1")
    parser.add_argument("--arms", default="champion,challenger")
    parser.add_argument("--identity-dir", default="data/v3_governance_identity")
    parser.add_argument("--calendar", default="data/reports/trade_calendar.json")
    parser.add_argument(
        "--bar-source", default="data/research/btst_court/raw/daily"
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    root = Path(args.trial_root)
    identity_dir = Path(args.identity_dir)
    bar_source = Path(args.bar_source)
    arms = tuple(args.arms.split(","))

    try:
        calendar_dates = load_authoritative_dates(args.calendar)
    except (OSError, TradingScheduleError):
        calendar_dates = None

    before = (_tree_digest(root), _tree_digest(identity_dir))
    try:
        payload = evaluate(
            root,
            args.trial_id,
            arms=arms,
            identity_dir=identity_dir,
            calendar_dates=calendar_dates,
            bar_source=bar_source,
        )
    except GateEvidenceUnavailable as exc:
        print(f"GATE_EVIDENCE_UNAVAILABLE code={exc.code}")
        return 3
    after = (_tree_digest(root), _tree_digest(identity_dir))
    if before != after:
        print("GATE_ROOT_MUTATED")
        return 4

    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(payload["verdict_line"])
        for check in payload["checks"]:
            if check["status"] == "ok":
                print(f"  ok {check['name']}")
            else:
                print(f"  FAIL {check['name']}: {check.get('code')}")

    return 0 if payload["verdict"] != "NOT_READY" else 1


if __name__ == "__main__":
    sys.exit(main())
