"""退出结算日预演 (隔离副本, R246 Op1 — R108 decide 预演的结算侧姊妹).

官方前向 Trial 首次真实退出结算 (2026-09-22, 600162.SH ×300 双臂) 之前,
对生产 trial root 的**隔离副本**预演整条退出结算链, 把「结算日爆雷不可
回填」(证据线 append-only, R243 同款理由) 的执行风险从 09-22 当晚后移到
人眼可拦截窗 (结算日前夜起随时可跑)。退出结算代码路径 (advance 的 exit
lane) 此前只有 fixture 级覆盖 (test_trial_session_driver R216 continuation
用例), 从未在真实形态数据上执行过——本工具是该路径对真实数据的首次全链
证明 (宿主冒烟)。

流程 (零平行实现, 全部复用官方单一实现):

1. 从 ``collect_evidence`` 的 exit_preflight 段 (R243 单一实现) 冷读生产
   root, 派生 OPEN exit obligations 与唯一退出会话 (零 obligation /
   多退出会话歧义 = typed 拒绝);
2. 排练 bar 源: advance 窗口 (``_advance_window_sessions`` 单一实现,
   零 T+10 算术 fork) 内已有 ``daily_*.csv`` 逐字节复制; 缺失会话以
   **最新真实 CSV** 为模板合成平价链 (pre_close = 模板收盘, OHLC = 同一
   价, pct_chg = 0 — 非一字板形态; vol/amount 复制模板), 确定性逐字节
   可复现, 只写排练目录, 绝不写真实 bar 源;
3. 官方 ``v3_trial_session.py advance --execute`` 子进程 (夜间链同款参数
   面) 对副本执行: 重发布窗口 bar 证据 (同内容幂等收敛, 夜链逐夜重驱
   实证) → 出场在退出会话结算 (停牌/一字 UNKNOWN 顺延语义由驱动器自裁);
4. ``collect_evidence`` 冷读副本核验: settlements 双臂对称 + CLOSED lot
   逐项形状 (proceeds/qty/退出费会话作用域) + OPEN obligation 归零;
5. 生产 root 与 identity 目录前后树 digest 自证 (rc=4 最响亮失败)。

安全边界 (scripts/ 纯诊断安全类别, 镜像 ``v3_trial_preflight.py``):

- 生产 trial root 与 identity 目录**字节级零写**; 副本之外的唯一写入是
  scratch 目录 (排练 bar 源 + 副本);
- 复制前 fail-closed 守卫: root 缺失 / symlink / 非空 ``-wal`` (活跃写
  者或 crash 残留 — 撕裂副本风险) / 退出义务不可派生 一律类型化拒绝
  (rc=2), 生产面结构性零写;
- 副本落 ``--scratch-root`` (默认 data/tmp/v3_settlement_preflight/),
  成功默认清理, 失败保留供诊断 (``--keep`` 强制保留; 路径在报告披露);
- 排练时钟 ``--at`` (默认退出会话日 15:05 UTC ≈ 夜链实际时刻), advance
  的全部判定门 (窗口完备性/入场窗覆盖/会话前向唯序) 由官方 CLI 自裁,
  本工具不做平行实现。

本工具不构成权限、不改变任何决策语义: 副本里的结算与生产 root 无关,
真实结算仍以结算日晚间夜链 advance 为准。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parent.parent
SESSION_CLI: Final[Path] = Path(__file__).resolve().with_name("v3_trial_session.py")

# 脚本可从任意 cwd 调用 — src 导入面锚定 repo 根 (镜像 v3_trial_session.main)
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

#: 排练时钟默认时刻: 退出会话日 15:05 UTC (夜链 23:05 北京实际时刻附近)。
_DEFAULT_AT_UTC_TIME: Final = time(15, 5)

_SYS_EXECUTABLE: Final = sys.executable


class SettlementPreflightError(RuntimeError):
    """Typed fail-closed rejection (mirrors the repo's CLI error contract)."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details


def _emit(payload: dict[str, Any]) -> int:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


def _fail(code: str, detail: str, rc: int = 2, **fields: Any) -> int:
    print(
        json.dumps(
            {"ok": False, "code": code, "detail": detail, **fields},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return rc


def _ok(payload: dict[str, Any]) -> int:
    return _emit({"ok": True, **payload})


def _tree_digest(root: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _assert_no_symlinks(root: Path) -> None:
    for path in [root, *root.rglob("*")]:
        if path.is_symlink():
            raise SettlementPreflightError(
                "trial_root_symlink",
                "production trial root must not contain symlinks",
                path=str(path),
            )


def _wal_paths(root: Path) -> list[Path]:
    return sorted(root.rglob("*-wal"))


def _assert_wal_quiescent(root: Path) -> dict[str, int]:
    sizes = {str(path): path.stat().st_size for path in _wal_paths(root)}
    live = {path: size for path, size in sizes.items() if size > 0}
    if live:
        raise SettlementPreflightError(
            "trial_root_not_quiescent",
            "production root has non-empty -wal files (active writer or"
            " crash residue; copying would tear) — checkpoint first",
            live=live,
        )
    return sizes


def collect_evidence(root: Path, trial_id: str, arms=tuple[str, ...], *,
                     calendar_dates=None):
    """读数单一实现 (scripts.v3_trial_evidence) — 模块级名, 测试替换点。"""
    from scripts.v3_trial_evidence import collect_evidence as _collect

    return _collect(root, trial_id, arms, calendar_dates=calendar_dates)


def _read_exit_obligations(
    root: Path, trial_id: str, arms: tuple[str, ...], calendar_dates
) -> list[dict[str, Any]]:
    """生产 root 冷读 → OPEN exit obligations (exit_preflight 段单一实现)。"""
    payload = collect_evidence(root, trial_id, arms, calendar_dates=calendar_dates)
    if payload.get("status") == "not_seeded":
        raise SettlementPreflightError(
            "trial_root_not_seeded",
            "governance facts absent from the trial root (startup incomplete)",
            root=str(root),
        )
    preflight = payload.get("exit_preflight") or {}
    if preflight.get("status") == "calendar_unavailable":
        raise SettlementPreflightError(
            "calendar_unavailable",
            "authoritative calendar unavailable — exit obligations cannot"
            " be derived (pass --calendar)",
        )
    obligations: list[dict[str, Any]] = []
    for arm, result in (preflight.get("arms") or {}).items():
        if result.get("status") != "ok":
            raise SettlementPreflightError(
                "exit_preflight_not_ok",
                f"exit preflight for arm {arm} did not reach ok",
                arm=arm,
                result_status=result.get("status"),
                details=result.get("details"),
            )
        obligations.extend(result.get("obligations") or [])
    return obligations


def _derive_exit_plan(obligations: list[dict[str, Any]]) -> dict[str, Any]:
    """唯一退出会话 + 每臂信号会话 (多退出会话 = 歧义拒绝)。"""
    if not obligations:
        raise SettlementPreflightError(
            "no_open_exit_obligations",
            "no OPEN exit obligations derivable from the ledger — nothing"
            " to rehearse (run after entry settlement, before exit)",
        )
    exit_sessions = {item["target_exit_session"] for item in obligations}
    if len(exit_sessions) > 1:
        raise SettlementPreflightError(
            "ambiguous_exit_sessions",
            "multiple distinct target exit sessions — the single-window"
            " rehearsal shape does not apply (drive sessions individually)",
            exit_sessions=sorted(exit_sessions),
        )
    signal_by_arm: dict[str, str] = {}
    for item in obligations:
        signal_by_arm.setdefault(str(item.get("arm")), item["signal_session"])
        if signal_by_arm[str(item.get("arm"))] != item["signal_session"]:
            raise SettlementPreflightError(
                "ambiguous_signal_sessions",
                "an arm carries open obligations from multiple signal"
                " sessions — single-window rehearsal shape does not apply",
                arm=item.get("arm"),
            )
    arms = sorted(signal_by_arm)
    signals = {signal_by_arm[arm] for arm in arms}
    if len(signals) > 1:
        raise SettlementPreflightError(
            "ambiguous_signal_sessions",
            "arms carry obligations from different signal sessions —"
            " dual-arm symmetry broken (evidence-line divergence)",
            signals=sorted(signals),
        )
    return {
        "exit_session": exit_sessions.pop(),
        "signal_session": signals.pop(),
        "arms": arms,
        "obligations": obligations,
    }


def _advance_window(
    calendar: Path, signal_session: str, through_session: str
) -> list[date]:
    """冻结 advance 窗口 (v3_trial_session 单一实现, CLI 镜像)。

    CLI 镜像的 typed 失败以 ``_fail`` print + ``SystemExit`` 载荷透传 —
    stdout 重定向捕获其 JSON, 保持本工具单 JSON 输出契约。
    """
    import contextlib
    import io

    from scripts.v3_trial_session import _advance_window_sessions

    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            return _advance_window_sessions(
                calendar_path=calendar,
                signal_session=date.fromisoformat(signal_session),
                through_session=date.fromisoformat(through_session),
            )
    except SystemExit as exc:
        raise SettlementPreflightError(
            "advance_window_rejected",
            "the frozen advance window was rejected by the official"
            " window derivation",
            cli_message=str(exc),
            cli_output=buffer.getvalue()[:2000],
        ) from exc


def _latest_real_csv(real_source: Path) -> Path:
    files = sorted(real_source.glob("daily_*.csv"))
    if not files:
        raise SettlementPreflightError(
            "bar_source_empty",
            "the real bar source carries no daily_*.csv snapshots —"
            " refresh via btst_court_fetch before rehearsing",
            path=str(real_source),
        )
    return files[-1]


def prepare_rehearsal_bar_source(
    *, real_source: Path, out_dir: Path, window: list[date]
) -> dict[str, Any]:
    """排练 bar 源: 已有日逐字节复制, 缺失日以最新真实 CSV 合成平价链。

    合成规则 (确定性逐字节): 模板 = 最新真实 CSV; 每行 trade_date 改写为
    目标会话, pre_close = OHLC = 模板行收盘 (平价, pct_chg = 0 — 非一字
    板形态, 退出按开盘价正常结算), vol/amount 原样复制。绝不写真实源。
    """
    template = _latest_real_csv(real_source)
    template_lines = template.read_text(encoding="utf-8").splitlines()
    if len(template_lines) < 2:
        raise SettlementPreflightError(
            "bar_source_template_empty",
            "the latest real snapshot has no rows to synthesize from",
            path=str(template),
        )
    header = template_lines[0]
    body = template_lines[1:]
    out_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    synthesized: list[str] = []
    for session in window:
        name = f"daily_{session:%Y%m%d}.csv"
        existing = real_source / name
        target = out_dir / name
        if existing.is_file():
            target.write_bytes(existing.read_bytes())
            copied.append(session.isoformat())
            continue
        rows = [header]
        for line in body:
            fields = line.split(",")
            if len(fields) != len(header.split(",")):
                raise SettlementPreflightError(
                    "bar_source_template_malformed",
                    "the template snapshot row does not match its header",
                    path=str(template),
                )
            close = fields[5]
            fields[1] = session.strftime("%Y%m%d")
            fields[2] = fields[3] = fields[4] = fields[5] = fields[6] = close
            fields[7] = "0.0"
            rows.append(",".join(fields))
        target.write_text("\n".join(rows) + "\n", encoding="utf-8")
        synthesized.append(session.isoformat())
    return {
        "template": str(template),
        "copied": copied,
        "synthesized": synthesized,
        "out_dir": str(out_dir),
    }


def _run_advance(argv: list[str], cwd: str) -> tuple[int, dict, str]:
    completed = subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, timeout=3600
    )
    cli_payload: dict = {}
    try:
        cli_payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        cli_payload = {"ok": False, "code": "cli_output_unparseable"}
    return completed.returncode, cli_payload, completed.stderr[-2000:]


def _verify_settlements(
    copy_root: Path,
    trial_id: str,
    arms: tuple[str, ...],
    calendar_dates,
    exit_session: str,
) -> dict[str, Any]:
    """结算后冷读副本: settlements 双臂对称 + CLOSED 逐项形状 + OPEN 归零。"""
    payload = collect_evidence(copy_root, trial_id, arms, calendar_dates=calendar_dates)
    settlements = payload.get("settlements") or {}
    if settlements.get("status") == "none_yet":
        raise SettlementPreflightError(
            "settlement_shape_unexpected",
            "the rehearsal advance completed but no CLOSED lot is visible"
            " in the copy — the exit did not settle",
        )
    preflight = payload.get("exit_preflight") or {}
    for arm, result in (preflight.get("arms") or {}).items():
        if result.get("status") == "ok" and result.get("open_obligations"):
            raise SettlementPreflightError(
                "settlement_shape_unexpected",
                f"arm {arm} still carries open obligations after the"
                " rehearsal advance",
                arm=arm,
                open_obligations=result.get("open_obligations"),
            )
    report: dict[str, Any] = {}
    for arm, result in (settlements.get("arms") or {}).items():
        if result.get("status") != "ok":
            raise SettlementPreflightError(
                "settlement_shape_unexpected",
                f"settlement readout for arm {arm} did not reach ok",
                arm=arm,
                result_status=result.get("status"),
            )
        items = result.get("settlements") or []
        if not items:
            raise SettlementPreflightError(
                "settlement_shape_unexpected",
                f"arm {arm} settled zero lots — expected the rehearsed"
                " exits",
                arm=arm,
            )
        # R322 C1: evidence 枚举全量 CLOSED lot (R307 取证), 生产 root 在
        # 历史真实结算后副本必然携带旧 lot; 只核验本次预演退出会话窗口内的
        # lot, 但过滤后为空仍 fail-closed (不用历史 lot 冒充预演成功)。
        scoped_items = [
            item for item in items if item.get("exit_session") == exit_session
        ]
        if not scoped_items:
            raise SettlementPreflightError(
                "settlement_shape_unexpected",
                f"arm {arm} settled no CLOSED lot at the rehearsed exit"
                " session — historical settlements do not prove the"
                " rehearsal exit",
                arm=arm,
                expected=exit_session,
                actual_exit_sessions=sorted(
                    {str(item.get("exit_session")) for item in items}
                ),
            )
        for item in scoped_items:
            if item.get("proceeds_cents", 0) <= 0 or item.get(
                "quantity_units", 0
            ) <= 0:
                raise SettlementPreflightError(
                    "settlement_shape_unexpected",
                    "a settlement carries non-positive proceeds/quantity",
                    arm=arm,
                    item=item,
                )
            if item.get("exit_fees_cents") is None:
                raise SettlementPreflightError(
                    "settlement_shape_unexpected",
                    "exit fees are not associated (session-scoped fee"
                    " join missed) — the settlement fact is incomplete",
                    arm=arm,
                    item=item,
                )
        report[arm] = scoped_items
    symmetry = (settlements.get("paired_symmetry") or {}).get("status")
    if symmetry != "ok":
        raise SettlementPreflightError(
            "settlement_shape_unexpected",
            "dual-arm settlement symmetry is not ok (evidence-line"
            " divergence in the copy)",
            paired_symmetry=symmetry,
        )
    return {"settlements": report, "paired_symmetry": symmetry}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="退出结算日预演 (隔离副本, 生产 root 字节级零写)"
    )
    parser.add_argument("--trial-root", required=True, type=Path)
    parser.add_argument("--identity-dir", required=True, type=Path)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument(
        "--arms", default="champion,challenger", help="逗号分隔臂名"
    )
    parser.add_argument("--calendar", required=True, type=Path)
    parser.add_argument(
        "--bar-source", required=True, type=Path,
        help="court raw daily_*.csv 目录 (真实源, 只读)",
    )
    parser.add_argument(
        "--at", default=None,
        help="排练时钟 (UTC ISO; 默认退出会话日 15:05Z ≈ 夜链时刻)",
    )
    parser.add_argument(
        "--scratch-root",
        default=REPO_ROOT / "data/tmp/v3_settlement_preflight",
        type=Path,
    )
    parser.add_argument(
        "--keep", action="store_true", help="成功路径也保留副本"
    )
    args = parser.parse_args(argv)
    # 子进程 cwd (REPO_ROOT) 与调用方 cwd 不同 — 全部输入路径先解析为
    # 绝对路径, 相对路径从调用方 cwd 语义收敛 (否则 identity/bar 源在
    # 子进程视角下指向错误位置)。
    for field in ("trial_root", "identity_dir", "calendar", "bar_source",
                  "scratch_root"):
        setattr(args, field, getattr(args, field).resolve())
    arms = tuple(args.arms.split(","))

    # ---- 阶段 1: 守卫 (先于任何复制副作用, 生产面结构性零写) ----
    calendar_dates = None
    obligations: list[dict[str, Any]] = []
    wal_bytes: dict = {}
    try:
        if not args.trial_root.is_dir():
            raise SettlementPreflightError(
                "trial_root_missing",
                "production trial root is not a directory",
            )
        # 守卫次序: 生产 root 完整性 (symlink/WAL, 复制安全) → 输入存在
        # (identity/bar 源) → 派生 (日历/义务/窗口)。任何失败都先于复制,
        # 生产面结构性零写。
        _assert_no_symlinks(args.trial_root)
        wal_bytes = _assert_wal_quiescent(args.trial_root)
        if not args.identity_dir.is_dir():
            raise SettlementPreflightError(
                "identity_dir_missing",
                "governance identity directory is not a directory",
                path=str(args.identity_dir),
            )
        if not args.bar_source.is_dir():
            raise SettlementPreflightError(
                "bar_source_missing",
                "the real bar source directory does not exist",
                path=str(args.bar_source),
            )
        from src.screening.offensive.v3.evidence.trading_schedule import (
            TradingScheduleError,
            load_authoritative_dates,
        )

        try:
            calendar_dates = load_authoritative_dates(args.calendar)
        except (TradingScheduleError, OSError):
            calendar_dates = None  # 下游 calendar_unavailable 形态接管
        plan_source = _read_exit_obligations(
            args.trial_root, args.trial_id, arms, calendar_dates
        )
        plan = _derive_exit_plan(plan_source)
        exit_session: date = date.fromisoformat(plan["exit_session"])
        at = (
            datetime.fromisoformat(args.at)
            if args.at is not None
            else datetime.combine(exit_session, _DEFAULT_AT_UTC_TIME,
                                  tzinfo=timezone.utc)
        )
        window = _advance_window(
            args.calendar, plan["signal_session"], plan["exit_session"]
        )
    except SettlementPreflightError as exc:
        return _fail(
            exc.code,
            exc.message,
            production_root_untouched=True,
            **exc.details,
        )

    # ---- 阶段 2: 排练 bar 源 + 副本复制 ----
    rehearsal_bars = prepare_rehearsal_bar_source(
        real_source=args.bar_source,
        out_dir=args.scratch_root / "rehearsal-bars",
        window=window,
    )
    identity_before = _tree_digest(args.identity_dir)
    root_before = _tree_digest(args.trial_root)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    copy_root = args.scratch_root / f"{args.trial_id}_{stamp}" / "copy"
    copy_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(args.trial_root, copy_root)

    # ---- 阶段 3: 官方 advance CLI 子进程 (夜链同款参数面) ----
    advance_argv = [
        _SYS_EXECUTABLE,
        str(SESSION_CLI),
        "advance",
        "--identity-dir", str(args.identity_dir),
        "--trial-root", str(copy_root),
        "--trial-id", args.trial_id,
        "--research-program", "research.btst.regime",
        "--calendar", str(args.calendar),
        "--signal-session", plan["signal_session"],
        "--through-session", plan["exit_session"],
        "--bar-source", str(args.scratch_root / "rehearsal-bars"),
        "--now", at.isoformat(),
        "--execute",
    ]
    advance_rc, advance_payload, stderr_tail = _run_advance(
        advance_argv, cwd=str(REPO_ROOT)
    )

    # ---- 阶段 4: 零写自证 (先于一切核验结论) ----
    untouched = (
        _tree_digest(args.trial_root) == root_before
        and _tree_digest(args.identity_dir) == identity_before
    )

    # ---- 阶段 5: 结算核验 (副本冷读) ----
    verification: dict[str, Any] = {}
    failure: SettlementPreflightError | None = None
    if advance_rc == 0 and advance_payload.get("ok") is True and untouched:
        try:
            verification = _verify_settlements(
                copy_root, args.trial_id, arms, calendar_dates,
                plan["exit_session"],
            )
        except SettlementPreflightError as exc:
            failure = exc
        rehearsal_ok = failure is None
    else:
        rehearsal_ok = False

    keep_copy = args.keep or not rehearsal_ok
    copy_path = str(copy_root) if keep_copy else None
    if not keep_copy:
        shutil.rmtree(copy_root.parent, ignore_errors=True)
        shutil.rmtree(args.scratch_root / "rehearsal-bars", ignore_errors=True)

    if not untouched:
        return _fail(
            "production_root_mutated",
            "the rehearsal changed production bytes (this is a preflight"
            " bug — do not trust this tool until investigated)",
            rc=4,
            mode="settlement-preflight",
            production_root_untouched=False,
            copy_root=copy_path,
            advance_rc=advance_rc,
            stderr_tail=stderr_tail or None,
        )
    if failure is not None:
        return _fail(
            failure.code,
            failure.message,
            rc=3,
            mode="settlement-preflight",
            exit_session=plan["exit_session"],
            signal_session=plan["signal_session"],
            rehearsal_at=at.isoformat(),
            copy_root=copy_path,
            advance_rc=advance_rc,
            production_root_untouched=untouched,
            rehearsal_bars=rehearsal_bars,
            stderr_tail=stderr_tail or None,
            **failure.details,
        )
    if not rehearsal_ok:
        return _fail(
            advance_payload.get("code") or "rehearsal_failed",
            "the rehearsal advance was rejected by the official CLI"
            " (typed code passthrough; the copy is retained for"
            " diagnosis)",
            rc=3,
            mode="settlement-preflight",
            exit_session=plan["exit_session"],
            signal_session=plan["signal_session"],
            rehearsal_at=at.isoformat(),
            copy_root=copy_path,
            advance_rc=advance_rc,
            advance_payload=advance_payload,
            production_root_untouched=untouched,
            rehearsal_bars=rehearsal_bars,
            stderr_tail=stderr_tail or None,
        )
    return _ok(
        {
            "mode": "settlement-preflight",
            "exit_session": plan["exit_session"],
            "signal_session": plan["signal_session"],
            "rehearsal_at": at.isoformat(),
            "copy_root": copy_path,
            "advance_rc": advance_rc,
            "production_root_untouched": True,
            "wal_bytes": wal_bytes,
            "rehearsal_bars": rehearsal_bars,
            "paired_symmetry": verification["paired_symmetry"],
            "settlements": verification["settlements"],
            "stderr_tail": stderr_tail or None,
        }
    )


if __name__ == "__main__":
    sys.exit(main())
