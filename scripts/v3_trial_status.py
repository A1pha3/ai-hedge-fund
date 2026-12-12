#!/usr/bin/env python
"""v3 官方前向 Trial 只读观测面 (R107 Op1; R105 登记观测面缺口的收口).

一条命令拼出此前需要 15+ 次手工 sqlite 查询的 trial 图景 (R105 入册的
运营摩擦: spine enrollment / 双臂 decision reason / arms NAV / evidence
命名空间 / nightly 链)。owner 日常监控唯一活跃改进路径 (前向证据积累、
首个 RUN 生命周期) 的输入面。

诚实边界 (与 threshold_trigger.py 同款读取侧纪律):
- **只读**: 全部 sqlite 经 ``mode=ro&immutable=1`` 冷读 (夜间链 PAIR_ENUM
  同款纪律) — 不创建/触碰 ``-shm``、不能 checkpoint、不能写主库; 字节级
  零写入 (含文件集不变) 有测试钉死。**新鲜度边界如实**: immutable 只见
  已 checkpoint 的主文件——活 writer (夜间链 23:05 窗口内) 未落盘增量
  不可见, 失败方向=欠新鲜, 与夜间链 advance 枚举面语义一致; 干净关闭的
  writer (每阶段结束) 已 checkpoint, 冷读可见全部已提交数据。
- **verbatim 披露, 不重推导**: per-arm 决策按 decision_json 原文披露
  kind/reason/line_count; canonical ``classify_pair_session`` 的
  RUN/NO_SIGNAL/BLOCKED 语义属 frozen evaluator, 本工具的 summary 计数
  是披露面口径 (no_trade = 两臂均 no-trade; run = 任一臂有入场线)。
- **缺库是合法启动形态** (R37: decisions 缺失 → 首 decide 自建;
  arms 缺失 → genesis-seed 未跑): per-section 报 ``missing``, 整体
  exit 0; **损坏库 per-section 报 ``error`` 不吞** (P2-1 纪律)。
- trial root 目录不存在 = 操作员错误 → exit 2。

用法:
    .venv/bin/python scripts/v3_trial_status.py
    .venv/bin/python scripts/v3_trial_status.py --trial-root data/v3_trial_root --json
    .venv/bin/python scripts/v3_trial_status.py --nightly-history logs/cron/v3_nightly_history.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from src.screening.offensive.v3.contracts import PositionState

DEFAULT_TRIAL_ROOT = Path("data/v3_trial_root")
DEFAULT_NIGHTLY_HISTORY = Path("logs/cron/v3_nightly_history.jsonl")
ARMS = ("champion", "challenger")
EVIDENCE_DBS = ("evidence.sqlite3", "bars-evidence.sqlite3")
# canonical 持仓 held 集 (repository.py open_position_rows 同款): LEGAL_TERMINAL
# 是 bust/correction 后的法律终态持仓, 不是在持——绝不计入。
HELD_POSITION_STATES = (PositionState.OPEN.value, PositionState.EXIT_PENDING.value)


class TrialStatusError(ValueError):
    """操作员错误 (非报告状态): trial root 不存在。"""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _connect_ro(path: Path) -> sqlite3.Connection:
    """只读冷连接 (immutable): 不创建 -shm、不写主库, 只见已 checkpoint 数据。"""
    return sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)


def _open_fact_db(path: Path, required_table: str):
    """分层类型化打开: (状态, 连接或异常)。

    - ``missing``: 文件不存在 (启动前形态);
    - ``not_initialized``: 合法 sqlite 但 required 表未落 (R37 钉死的合法
      启动形态——决策库 0 字节/空 schema 由首 decide 自愈落表, 绝非损坏);
    - ``error``: 非 sqlite 字节 / 查询失败 (fail-closed, 不吞);
    - ``ok``: 表在, 连接已开 (caller 负责 close)。
    """
    if not path.is_file():
        return "missing", None
    try:
        conn = _connect_ro(path)
        try:
            row = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (required_table,),
            ).fetchone()
        except sqlite3.Error as exc:
            conn.close()
            return ("error", exc)
        if row is None:
            conn.close()
            return "not_initialized", None
        return "ok", conn
    except sqlite3.Error as exc:
        return ("error", exc)


def _wal_bytes(path: Path) -> int:
    """-wal sidecar 大小: >0 时 immutable 冷读可能滞后于活写者 (披露面)。"""
    try:
        return (Path(str(path) + "-wal")).stat().st_size
    except OSError:
        return 0


def _section_ok(**fields: Any) -> dict[str, Any]:
    return {"status": "ok", **fields}


def _section_missing(detail: str) -> dict[str, Any]:
    return {"status": "missing", "detail": detail}


def _section_not_initialized(detail: str) -> dict[str, Any]:
    return {"status": "not_initialized", "detail": detail}


def _section_error(exc: BaseException) -> dict[str, Any]:
    return {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}


def _collect_trial(root: Path) -> dict[str, Any]:
    db = root / "decisions.sqlite3"
    state, conn_or_exc = _open_fact_db(db, "trial_registrations")
    if state == "missing":
        return _section_missing("decisions store not initialized (no decide yet)")
    if state == "not_initialized":
        return _section_not_initialized(
            "decisions store schema not yet created (no decide committed)"
        )
    if state == "error":
        return _section_error(conn_or_exc)
    conn = conn_or_exc
    try:
        rows = conn.execute(
            "SELECT trial_id, registered_at, genesis_manifest_json"
            " FROM trial_registrations"
        ).fetchall()
    except sqlite3.Error as exc:
        return _section_error(exc)
    finally:
        conn.close()
    registrations = []
    for trial_id, registered_at, genesis_json in rows:
        genesis: dict[str, Any] = {}
        try:
            manifest = json.loads(genesis_json)
            if isinstance(manifest, dict):
                genesis = {
                    "sealed_at": manifest.get("sealed_at"),
                    "champion_normalized_hash": manifest.get(
                        "champion_normalized_hash"
                    ),
                    "challenger_normalized_hash": manifest.get(
                        "challenger_normalized_hash"
                    ),
                }
        except (json.JSONDecodeError, TypeError):
            genesis = {"parse_error": True}
        registrations.append(
            {
                "trial_id": trial_id,
                "registered_at": str(registered_at),
                "genesis": genesis,
            }
        )
    return _section_ok(registrations=registrations)


def _collect_spine(root: Path) -> dict[str, Any]:
    db = root / "spine.sqlite3"
    state, conn_or_exc = _open_fact_db(db, "expected_sessions")
    if state == "missing":
        return _section_missing("spine not registered (enroll-spine 未跑)")
    if state == "not_initialized":
        return _section_not_initialized(
            "spine schema not yet created (enroll-spine 未跑)"
        )
    if state == "error":
        return _section_error(conn_or_exc)
    conn = conn_or_exc
    try:
        enrolled = conn.execute(
            "SELECT research_program_id, signal_session, assessment_date,"
            " enrolled_at FROM expected_sessions ORDER BY signal_session"
        ).fetchall()
        revisions = conn.execute(
            "SELECT signal_session, revision, status, recorded_at"
            " FROM session_status_revisions ORDER BY signal_session, revision"
        ).fetchall()
    except sqlite3.Error as exc:
        return _section_error(exc)
    finally:
        conn.close()
    terminal: dict[str, dict[str, Any]] = {}
    for session, revision, status, recorded_at in revisions:
        terminal[str(session)] = {
            "status": status,
            "revision": revision,
            "recorded_at": str(recorded_at),
        }
    sessions = [
        {
            "signal_session": str(session),
            "assessment_date": str(assessment),
            "terminal_status": terminal.get(str(session)),
        }
        for program, session, assessment, enrolled_at in enrolled
    ]
    return _section_ok(
        enrolled_count=len(sessions),
        first_session=sessions[0]["signal_session"] if sessions else None,
        last_session=sessions[-1]["signal_session"] if sessions else None,
        terminal_status_count=len(terminal),
        sessions=sessions,
    )


def _line_signature_digest(obj: Mapping[str, Any]) -> str | None:
    """RUN 决策的经济签名 (R312 C5): counterfactual line 四字段排序后 sha256。

    只取经济字段 (security/quantity/limit/两目标日) — 非经济字段 (id、时间、
    溯源) 的差异不构成「试验产生对比」。非 run 形态 → None 不冒充。
    """
    lines = obj.get("counterfactual_lines")
    if not isinstance(lines, list):
        return None
    normalized = []
    for line in lines:
        if not isinstance(line, Mapping):
            continue
        normalized.append(
            {
                "security_id": line.get("security_id"),
                "quantity": line.get("quantity"),
                "limit_price_cents": line.get("limit_price_cents"),
                "target_entry_session": line.get("target_entry_session"),
                "target_exit_session": line.get("target_exit_session"),
            }
        )
    normalized.sort(key=lambda item: repr(sorted(item.items())))
    blob = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _nav_series_digest(navs: Sequence[Any]) -> str | None:
    """NAV 序列签名 (R312 C5): (as_of, nav_cents) 逐行拼接后 sha256。"""
    if not navs:
        return None
    blob = "\n".join(f"{row[0]}|{row[1]}" for row in navs)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _contrast_section(
    arms: Mapping[str, Any], decisions: Mapping[str, Any]
) -> dict[str, Any]:
    """两臂是否产生差异 (R312 C5): 摘要级判定, 不复制统计。

    NAV 序列签名相同 **且** 每个配对会话的决策签名相同 → degenerate
    (试验未产生差异暴露)。任一臂缺失/无配对会话 → ``available=False``
    (不冒充读数)。权威 Δ / log growth 由 ``scripts/v3_trial_evidence.py``
    的 ``contrast`` 段承担 (单一实现)。
    """
    names = list(arms)
    if len(names) != 2:
        return {"available": False, "reason": "arm_count"}
    digests = []
    for name in names:
        section = arms[name]
        if not isinstance(section, Mapping) or section.get("status") != "ok":
            return {"available": False, "reason": f"arm_unavailable:{name}"}
        digest = section.get("nav_series_sha256")
        if not isinstance(digest, str):
            return {"available": False, "reason": f"nav_series_missing:{name}"}
        digests.append(digest)
    identical_decisions = 0
    paired_sessions = 0
    if isinstance(decisions, Mapping) and decisions.get("status") == "ok":
        for arm_rows in (decisions.get("sessions") or {}).values():
            signatures = [
                row.get("signature")
                for row in arm_rows.values()
                if isinstance(row, Mapping)
            ]
            if len(signatures) != 2 or any(not isinstance(sig, str) for sig in signatures):
                continue
            paired_sessions += 1
            if signatures[0] == signatures[1]:
                identical_decisions += 1
    nav_identical = len(set(digests)) == 1
    degenerate = bool(nav_identical and paired_sessions and identical_decisions == paired_sessions)
    return {
        "available": True,
        "nav_series_identical": nav_identical,
        "paired_sessions": paired_sessions,
        "identical_decisions": identical_decisions,
        "degenerate": degenerate,
        "authoritative_readout": "scripts/v3_trial_evidence.py (contrast 段)",
    }


def _classify_decision_json(raw: str) -> dict[str, Any]:
    """读侧 verbatim 分类 (不重推导 canonical classify_pair_session)。"""
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return {"kind": "unparseable"}
    if not isinstance(obj, dict):
        return {"kind": "unparseable"}
    if obj.get("decision_kind") == "shadow_decision" or isinstance(
        obj.get("counterfactual_lines"), list
    ):
        lines = obj.get("counterfactual_lines")
        return {
            "kind": "run",
            "line_count": len(lines) if isinstance(lines, list) else None,
            "signature": _line_signature_digest(obj),
        }
    if isinstance(obj.get("reason"), str):
        return {
            "kind": "no_trade",
            "reason": obj["reason"],
            "signature": "reason:" + obj["reason"],
        }
    return {"kind": "unknown", "signature": None}


def _collect_decisions(root: Path) -> dict[str, Any]:
    db = root / "decisions.sqlite3"
    state, conn_or_exc = _open_fact_db(db, "trial_arm_decisions")
    if state == "missing":
        return _section_missing("decisions store not initialized (no decide yet)")
    if state == "not_initialized":
        return _section_not_initialized(
            "decisions store schema not yet created (no decide committed)"
        )
    if state == "error":
        return _section_error(conn_or_exc)
    conn = conn_or_exc
    try:
        rows = conn.execute(
            "SELECT signal_session, arm, decision_json, created_at"
            " FROM trial_arm_decisions ORDER BY signal_session, arm"
        ).fetchall()
    except sqlite3.Error as exc:
        return _section_error(exc)
    finally:
        conn.close()
    sessions: dict[str, dict[str, dict[str, Any]]] = {}
    for session, arm, decision_json, created_at in rows:
        arm_row = dict(_classify_decision_json(decision_json))
        arm_row["created_at"] = str(created_at)
        sessions.setdefault(str(session), {})[str(arm)] = arm_row
    run_sessions = 0
    no_trade_sessions = 0
    for arm_rows in sessions.values():
        if any(row.get("kind") == "run" for row in arm_rows.values()):
            run_sessions += 1
        elif arm_rows and all(
            row.get("kind") == "no_trade" for row in arm_rows.values()
        ):
            no_trade_sessions += 1
    return _section_ok(
        session_count=len(sessions),
        run_sessions=run_sessions,
        no_trade_sessions=no_trade_sessions,
        sessions=sessions,
    )


def _collect_arm(root: Path, arm: str) -> dict[str, Any]:
    db = root / "arms" / arm / "capital.sqlite3"
    state, conn_or_exc = _open_fact_db(db, "nav_observations")
    if state == "missing":
        return _section_missing(f"arm ledger not restored (genesis-seed 未跑): arms/{arm}")
    if state == "not_initialized":
        return _section_not_initialized(
            f"arm ledger schema not created: arms/{arm}"
        )
    if state == "error":
        return _section_error(conn_or_exc)
    conn = conn_or_exc
    try:
        navs = conn.execute(
            "SELECT as_of, nav_cents, capital_version, issued_unit_quanta"
            " FROM nav_observations ORDER BY capital_version"
        ).fetchall()
        placeholders = ",".join("?" for _ in HELD_POSITION_STATES)
        positions = conn.execute(
            f"SELECT security_id, state, settled_quantity_units"
            f" FROM positions WHERE state IN ({placeholders})"
            " ORDER BY security_id",
            HELD_POSITION_STATES,
        ).fetchall()
    except sqlite3.Error as exc:
        return _section_error(exc)
    finally:
        conn.close()
    latest_nav = (
        {
            "as_of": str(navs[-1][0]),
            "nav_cents": navs[-1][1],
            "capital_version": navs[-1][2],
        }
        if navs
        else None
    )
    return _section_ok(
        nav_observation_count=len(navs),
        nav_series_sha256=_nav_series_digest(navs),
        latest_nav=latest_nav,
        open_position_count=len(positions),
        open_positions=[
            {
                "security_id": security,
                "state": state,
                "settled_quantity_units": quantity,
            }
            for security, state, quantity in positions
        ],
    )


def _collect_evidence_db(db: Path) -> dict[str, Any]:
    state, conn_or_exc = _open_fact_db(db, "evidence_records")
    if state == "missing":
        return _section_missing(f"{db.name} not seeded (seed-evidence 未跑)")
    if state == "not_initialized":
        return _section_not_initialized(f"{db.name} schema not yet seeded")
    if state == "error":
        return _section_error(conn_or_exc)
    conn = conn_or_exc
    try:
        rows = conn.execute(
            "SELECT issuer_namespace, evidence_kind, COUNT(*), MAX(ingested_at)"
            " FROM evidence_records GROUP BY issuer_namespace, evidence_kind"
            " ORDER BY issuer_namespace, evidence_kind"
        ).fetchall()
    except sqlite3.Error as exc:
        return _section_error(exc)
    finally:
        conn.close()
    namespaces = [
        {
            "namespace": namespace,
            "kind": kind,
            "count": count,
            "latest_ingested_at": str(latest),
        }
        for namespace, kind, count, latest in rows
    ]
    return _section_ok(namespaces=namespaces)


def _collect_nightly(path: Path, tail: int) -> dict[str, Any]:
    if not path.is_file():
        return _section_missing(f"nightly history not found: {path}")
    entries: list[dict[str, Any]] = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    entries.append({"date": None, "stage": None, "rc": None, "detail": "unparseable_line"})
                    continue
                if isinstance(entry, dict):
                    entries.append(
                        {
                            "date": entry.get("date"),
                            "stage": entry.get("stage"),
                            "rc": entry.get("rc"),
                            "detail": entry.get("detail"),
                        }
                    )
    except OSError as exc:
        return _section_error(exc)
    failed = sum(1 for e in entries if isinstance(e.get("rc"), int) and e["rc"] != 0)
    dated = [e["date"] for e in entries if e.get("date")]
    return _section_ok(
        entry_count=len(entries),
        failed_stage_count=failed,
        last_date=dated[-1] if dated else None,
        tail=entries[-tail:],
    )


def collect_report(
    trial_root: Path,
    nightly_history: Path,
    tail: int,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "trial_root": str(trial_root),
        "trial": _collect_trial(trial_root),
        "spine": _collect_spine(trial_root),
        "decisions": _collect_decisions(trial_root),
        "arms": {arm: _collect_arm(trial_root, arm) for arm in ARMS},
        "evidence": {
            name: _collect_evidence_db(trial_root / name) for name in EVIDENCE_DBS
        },
        "nightly": _collect_nightly(nightly_history, tail),
    }
    report["contrast"] = _contrast_section(report["arms"], report["decisions"])
    # sidecar 新鲜度披露: immutable 冷读只见已 checkpoint 主文件, 非空 -wal
    # 意味着可能存在未落盘增量 (活写窗口/崩溃残留) —— 如实可见, 不假装新鲜。
    db_paths = {
        "decisions.sqlite3": trial_root / "decisions.sqlite3",
        "spine.sqlite3": trial_root / "spine.sqlite3",
        "evidence.sqlite3": trial_root / "evidence.sqlite3",
        "bars-evidence.sqlite3": trial_root / "bars-evidence.sqlite3",
        **{
            f"arms/{arm}/capital.sqlite3": trial_root
            / "arms"
            / arm
            / "capital.sqlite3"
            for arm in ARMS
        },
    }
    report["sidecars"] = {
        name: {"wal_bytes": _wal_bytes(path)} for name, path in db_paths.items()
    }
    decisions = report["decisions"]
    report["summary"] = {
        "decided_sessions": decisions.get("session_count")
        if decisions.get("status") == "ok"
        else None,
        "run_sessions": decisions.get("run_sessions")
        if decisions.get("status") == "ok"
        else None,
        "no_trade_sessions": decisions.get("no_trade_sessions")
        if decisions.get("status") == "ok"
        else None,
        "sections_degraded": [
            name
            for name, section in (
                ("trial", report["trial"]),
                ("spine", report["spine"]),
                ("decisions", report["decisions"]),
                *(("arms." + arm, report["arms"][arm]) for arm in ARMS),
                *(
                    ("evidence." + name, report["evidence"][name])
                    for name in EVIDENCE_DBS
                ),
                ("nightly", report["nightly"]),
            )
            if section.get("status") != "ok"
        ],
    }
    return report


def _render_human(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"━━━ v3 官方 Trial 状态 ({report['trial_root']}) ━━━")
    lines.append("")

    trial = report["trial"]
    if trial["status"] == "ok":
        for reg in trial["registrations"]:
            genesis = reg["genesis"]
            lines.append(
                f"trial: {reg['trial_id']} · registered {reg['registered_at']}"
                f" · genesis sealed {genesis.get('sealed_at')}"
            )
    else:
        lines.append(f"trial: [{trial['status']}] {trial.get('detail') or trial.get('error')}")

    spine = report["spine"]
    if spine["status"] == "ok":
        lines.append(
            f"spine: enrolled {spine['enrolled_count']} sessions"
            f" ({spine['first_session']} → {spine['last_session']})"
            f" · 终态 {spine['terminal_status_count']}"
        )
    else:
        lines.append(f"spine: [{spine['status']}] {spine.get('detail') or spine.get('error')}")

    decisions = report["decisions"]
    if decisions["status"] == "ok":
        lines.append(
            f"decisions: {decisions['session_count']} sessions ·"
            f" run {decisions['run_sessions']} · no_trade {decisions['no_trade_sessions']}"
        )
        for session, arm_rows in decisions["sessions"].items():
            parts = []
            for arm in ("CHAMPION", "CHALLENGER"):
                row = arm_rows.get(arm)
                if row is None:
                    parts.append(f"{arm}=absent")
                elif row["kind"] == "no_trade":
                    parts.append(f"{arm}={row['reason']}")
                elif row["kind"] == "run":
                    parts.append(f"{arm}=RUN({row.get('line_count')} lines)")
                else:
                    parts.append(f"{arm}={row['kind']}")
            lines.append(f"  {session} · " + " · ".join(parts))
    else:
        lines.append(
            f"decisions: [{decisions['status']}]"
            f" {decisions.get('detail') or decisions.get('error')}"
        )

    for arm in ARMS:
        section = report["arms"][arm]
        if section["status"] == "ok":
            nav = section["latest_nav"]
            nav_text = (
                f"NAV ¥{nav['nav_cents'] / 100:,.2f} @ {nav['as_of']}"
                if nav
                else "NAV 无观察行"
            )
            lines.append(
                f"arm {arm}: {nav_text} · 观察行 {section['nav_observation_count']}"
                f" · 持仓 {section['open_position_count']}"
            )
            for position in section["open_positions"]:
                lines.append(
                    f"    {position['security_id']} {position['state']}"
                    f" ×{position['settled_quantity_units']}"
                )
        else:
            lines.append(
                f"arm {arm}: [{section['status']}]"
                f" {section.get('detail') or section.get('error')}"
            )

    contrast = report.get("contrast") or {}
    if contrast.get("available") and contrast.get("degenerate"):
        lines.append(
            "对比: ⚠ 退化 — 双臂 NAV 序列与逐会话决策全等"
            f" ({contrast['identical_decisions']}/{contrast['paired_sessions']} 会话)"
            " — 试验未产生差异暴露; 权威 Δ 读数见 "
            f"{contrast['authoritative_readout']}"
        )
    elif contrast.get("available"):
        lines.append(
            "对比: "
            f"NAV 序列{'相同' if contrast['nav_series_identical'] else '不同'}"
            f" · 决策相同 {contrast['identical_decisions']}/{contrast['paired_sessions']} 会话"
        )

    for name in EVIDENCE_DBS:
        section = report["evidence"][name]
        if section["status"] == "ok":
            coverage = " · ".join(
                f"{ns['namespace']}/{ns['kind']}={ns['count']}"
                for ns in section["namespaces"]
            )
            lines.append(f"evidence {name}: {coverage or '零记录'}")
        else:
            lines.append(
                f"evidence {name}: [{section['status']}]"
                f" {section.get('detail') or section.get('error')}"
            )

    nightly = report["nightly"]
    if nightly["status"] == "ok":
        lines.append(
            f"nightly: 最后链日 {nightly['last_date']} · 失败阶段 {nightly['failed_stage_count']}"
            f"/{nightly['entry_count']}"
        )
        for entry in nightly["tail"][-6:]:
            lines.append(
                f"    {entry.get('date')} {entry.get('stage')} rc={entry.get('rc')}"
                f" {str(entry.get('detail'))[:70]}"
            )
    else:
        lines.append(
            f"nightly: [{nightly['status']}]"
            f" {nightly.get('detail') or nightly.get('error')}"
        )

    nonempty_wals = [
        name for name, info in report.get("sidecars", {}).items()
        if info.get("wal_bytes", 0) > 0
    ]
    if nonempty_wals:
        lines.append(
            f"⚠ 非空 WAL ({', '.join(nonempty_wals)}): immutable 冷读可能滞后于"
            " 活写者/崩溃残留 — 本报告只含已 checkpoint 数据"
        )

    degraded = report["summary"]["sections_degraded"]
    if degraded:
        lines.append(f"降级 section: {', '.join(degraded)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v3 官方 Trial 只读状态 (零写入)")
    parser.add_argument("--trial-root", default=str(DEFAULT_TRIAL_ROOT))
    parser.add_argument("--nightly-history", default=str(DEFAULT_NIGHTLY_HISTORY))
    parser.add_argument("--tail", type=int, default=12, help="nightly tail 条数")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而非人读摘要")
    args = parser.parse_args(argv)

    trial_root = Path(args.trial_root)
    if not trial_root.is_dir():
        print(
            json.dumps(
                {"error": "trial_root_not_found", "trial_root": str(trial_root)},
                ensure_ascii=False,
            )
        )
        return 2
    report = collect_report(
        trial_root=trial_root,
        nightly_history=Path(args.nightly_history),
        tail=max(args.tail, 0),
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        print(_render_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
