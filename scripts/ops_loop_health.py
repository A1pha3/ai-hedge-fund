#!/usr/bin/env python3
"""生产循环活性哨兵 (R311, 只读) — 「机器还在生产吗」一条命令。

## 为什么存在

2026-10-26 起生产循环静默死亡: 常驻 daemon 被 brokered 宿主回收 (daemon.log
末行 `Brokered program policy check unavailable`, 无时间戳), launchd 已于
2026-10-05 被卸; 此后 **23 个交易会话零管道产出** 而无人知晓 —— 直到
2026-12-12 owner 再唤醒 autodev 才被人工发现 (R309 定谳 + R311 Observe)。

既有可观测面没有一处回答「生产者是否跑过」:

- ``research_freshness.py``: 答**数据集内容**新鲜度 (今日 6/6 陈旧), 但陈旧
  与「调度器死了」不可区分, 且不覆盖 v2 台账/夜链执行。
- ``setup_output_log`` 覆盖哨点: 只在管道**内部**触发 —— 管道不跑即静默。
- ``logs/.daily_run_status.json``: 停在 20261025, 但没有任何「多久没更新」
  的判定, 陈旧文件反而给虚假安全感。

## 判什么

六项, 逐项给 ``last_session`` / ``expected_session`` / ``missing_sessions``:

1. ``scheduler``      — ``logs/.daily_daemon.pid`` 的进程是否仍存活 (根因面)
2. ``v2_pipeline``    — ``logs/cron/status_history.jsonl`` 最后执行会话
3. ``v2_signals``     — ``data/reports/setup_output_log/<expected>.jsonl`` 是否落盘
4. ``v2_ledger``      — v2 台账 ``daily_valuations`` 最后交易日
5. ``v3_nightly``     — ``logs/cron/v3_nightly_history.jsonl`` 最后执行会话
6. ``research_refresh`` — ``logs/cron/research_refresh_history.jsonl`` 最后执行会话

**期望会话 = 权威日历中严格早于 as_of 的最近会话** (T-1 语义) —— 与
``fetch_lhb_daily.expected_session`` 同一规则 (复用该单一实现, 不 fork)。
as_of 当日的会话在管道 18:01 前尚未发生, 计入会制造盘中假响; 该日由次日
的判定承担。周末/假日 as_of 与交易日同判 (日历决定期望, 不看星期)。

## 边界 (如实)

- **只读**: 绝不写任何文件, 绝不启动调度、绝不跑管道。恢复是外部调度的
  职责 (skill: 外部 Agent 负责唤醒与资源调度), 输出里给出恢复命令而已。
- 判定只看「执行痕迹是否存在」, 不判定执行质量 (rc 内容由各链自己的历史
  与 ``research_freshness`` / ``v3_trial_status`` 承担)。
- 输出确定性: 同一 (as_of, 文件内容) 恒同输出, 无墙钟依赖。

## 用法

    uv run python scripts/ops_loop_health.py                # 今日 as_of
    uv run python scripts/ops_loop_health.py --as-of 20261212
    uv run python scripts/ops_loop_health.py --json

退出码 = 非 ok 项数 (0..6, 供任意外部调度器直接消费); 日历缺失/畸形/
过期 = 类型化拒绝 rc=3 (分类不可信即运维缺口, R57 同款语义)。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from fetch_lhb_daily import (  # noqa: E402
    LhbFetchError,
    expected_session,
    load_calendar_sessions,
)
from research_freshness import check_freshness  # noqa: E402

REPO_ROOT = _SCRIPTS.parent

STATUS_OK = "ok"
STATUS_STALE = "stale"
STATUS_MISSING = "missing"
STATUS_CORRUPT = "corrupt"
STATUS_NEVER = "never"

# (所属检查项, 命令) —— 恢复命令只在**该检查项**非 ok 时披露:
# scheduler 已 OK 却建议重启 daemon 是误导性指令 (R312 收口)。
RECOVERY_COMMANDS = (
    ("scheduler", "nohup bash scripts/daily_daemon.sh >> logs/cron/daemon.log 2>&1 &"),
)


@dataclass(frozen=True)
class HealthPaths:
    """全部输入路径 (测试注入; 生产用 DEFAULTS)。"""

    calendar: Path
    pipeline_history: Path
    nightly_history: Path
    research_history: Path
    signal_log_dir: Path
    ledger: Path
    daemon_pid: Path


DEFAULT_PATHS = HealthPaths(
    calendar=REPO_ROOT / "data" / "reports" / "trade_calendar.json",
    pipeline_history=REPO_ROOT / "logs" / "cron" / "status_history.jsonl",
    nightly_history=REPO_ROOT / "logs" / "cron" / "v3_nightly_history.jsonl",
    research_history=REPO_ROOT / "logs" / "cron" / "research_refresh_history.jsonl",
    signal_log_dir=REPO_ROOT / "data" / "reports" / "setup_output_log",
    ledger=REPO_ROOT / "data" / "paper_trading_v2" / "ledger.sqlite3",
    daemon_pid=REPO_ROOT / "logs" / ".daily_daemon.pid",
)


def normalize_day(value: object) -> str | None:
    """'20261025' / '2026-10-25' → '20261025'; 其余一律 None (绝不猜)。"""
    if not isinstance(value, str):
        return None
    compact = value.strip().replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        return None
    return compact


def _sessions_between(sessions: list[str], last: str | None, expected: str) -> list[str]:
    """(last, expected] 区间内的会话; last=None → 空 (无「上次」可比)。"""
    if last is None:
        return []
    return [s for s in sessions if last < s <= expected]


def _missing_block(sessions: list[str], last: str | None, expected: str) -> dict:
    missing = _sessions_between(sessions, last, expected)
    return {
        "missing_sessions": len(missing),
        "missing_first": missing[0] if missing else None,
        "missing_last": missing[-1] if missing else None,
    }


def read_day_rows(path: Path) -> tuple[list[str], int, str | None]:
    """读 JSONL 的 date 字段 → (紧凑日期列表, 无法解析行数, 错误码)。

    错误码语义: ``None`` = 正常读到; ``missing`` = 文件不存在;
    ``corrupt`` = 每行都不可解析 (文件在但内容不可信)。
    """
    if not path.is_file():
        return [], 0, STATUS_MISSING
    days: list[str] = []
    bad = 0
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                try:
                    row = json.loads(text)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    bad += 1
                    continue
                if not isinstance(row, dict):
                    bad += 1
                    continue
                day = normalize_day(row.get("date"))
                if day is None:
                    bad += 1
                    continue
                days.append(day)
    except OSError:
        return [], 0, STATUS_CORRUPT
    if not days and bad:
        return [], bad, STATUS_CORRUPT
    return days, bad, None


def check_history(path: Path, sessions: list[str], expected: str, label: str) -> dict:
    days, bad, error = read_day_rows(path)
    base = {"name": label, "artifact": str(path)}
    if error is not None:
        return {
            **base,
            "status": error,
            "last_session": None,
            "missing_sessions": None,
            "missing_first": None,
            "missing_last": None,
            "detail": f"{label} 历史不可读 ({error})",
        }
    if not days:
        return {
            **base,
            "status": STATUS_NEVER,
            "last_session": None,
            "missing_sessions": None,
            "missing_first": None,
            "missing_last": None,
            "detail": f"{label} 无任何执行记录",
        }
    last = max(days)
    block = _missing_block(sessions, last, expected)
    ok = last >= expected
    return {
        **base,
        "status": STATUS_OK if ok else STATUS_STALE,
        "last_session": last,
        "bad_rows": bad,
        **block,
        "detail": (
            f"{label} 最后执行 {last} (= 期望会话)"
            if ok
            else f"{label} 最后执行 {last}, 缺 {block['missing_sessions']} 个交易会话"
        ),
    }


def check_signal_logs(directory: Path, sessions: list[str], expected: str) -> dict:
    base = {"name": "v2_signals", "artifact": str(directory)}
    if not directory.is_dir():
        return {
            **base,
            "status": STATUS_MISSING,
            "last_session": None,
            "missing_sessions": None,
            "missing_first": None,
            "missing_last": None,
            "detail": "信号证据目录不存在",
        }
    days = []
    for path in directory.glob("*.jsonl"):
        stem = path.stem
        # 兄弟工件 <day>.scan_runs/.capacity 词法上不等长于 8, 天然排除
        if len(stem) == 8 and stem.isdigit():
            days.append(stem)
    if not days:
        return {
            **base,
            "status": STATUS_NEVER,
            "last_session": None,
            "missing_sessions": None,
            "missing_first": None,
            "missing_last": None,
            "detail": "无任何信号证据文件",
        }
    last = max(days)
    block = _missing_block(sessions, last, expected)
    ok = last >= expected
    return {
        **base,
        "status": STATUS_OK if ok else STATUS_STALE,
        "last_session": last,
        **block,
        "detail": (
            f"信号证据覆盖到 {last} (= 期望会话)"
            if ok
            else f"信号证据停在 {last}, 缺 {block['missing_sessions']} 个交易会话"
        ),
    }


def check_ledger(ledger: Path, sessions: list[str], expected: str) -> dict:
    base = {"name": "v2_ledger", "artifact": str(ledger)}
    if not ledger.is_file():
        return {
            **base,
            "status": STATUS_MISSING,
            "last_session": None,
            "missing_sessions": None,
            "missing_first": None,
            "missing_last": None,
            "detail": "v2 台账不存在",
        }
    try:
        conn = sqlite3.connect(f"file:{ledger}?mode=ro&immutable=1", uri=True)
        try:
            row = conn.execute("SELECT MAX(trade_date) FROM daily_valuations").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {
            **base,
            "status": STATUS_CORRUPT,
            "last_session": None,
            "missing_sessions": None,
            "missing_first": None,
            "missing_last": None,
            "detail": f"v2 台账不可读 ({exc})",
        }
    last = normalize_day(row[0] if row else None)
    if last is None:
        return {
            **base,
            "status": STATUS_NEVER,
            "last_session": None,
            "missing_sessions": None,
            "missing_first": None,
            "missing_last": None,
            "detail": "v2 台账无估值行",
        }
    block = _missing_block(sessions, last, expected)
    ok = last >= expected
    return {
        **base,
        "status": STATUS_OK if ok else STATUS_STALE,
        "last_session": last,
        **block,
        "detail": (
            f"台账估值到 {last} (= 期望会话)"
            if ok
            else f"台账估值停在 {last}, 缺 {block['missing_sessions']} 个交易会话"
        ),
    }


def check_overdue_exits(ledger: Path, expected: str) -> dict:
    """未平仓但 T+10 强制退出目标日已过 = 该退未退 (经济风险, 非普通陈旧)。

    只读台账持久化的 ``forced_exit_target_date``, 不复推策略 (退出合同由
    台账记录, 推导属 lifecycle 职责)。目标日 <= 期望会话 且仍 open/
    exit_pending → 违约已发生。
    """
    base = {"name": "v2_exits", "artifact": str(ledger)}
    empty = {
        "last_session": None,
        "missing_sessions": None,
        "missing_first": None,
        "missing_last": None,
    }
    if not ledger.is_file():
        return {**base, **empty, "status": STATUS_MISSING, "detail": "v2 台账不存在"}
    try:
        conn = sqlite3.connect(f"file:{ledger}?mode=ro&immutable=1", uri=True)
        try:
            rows = conn.execute(
                "SELECT ticker, state, forced_exit_target_date FROM trades"
                " WHERE state IN ('open', 'exit_pending')"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {**base, **empty, "status": STATUS_CORRUPT, "detail": f"v2 台账不可读 ({exc})"}
    overdue = []
    for ticker, _state, target in rows:
        target_day = normalize_day(target)
        if target_day is None or target_day > expected:
            continue
        overdue.append(f"{ticker}@{target_day}")
    overdue.sort()
    if overdue:
        return {
            **base,
            **empty,
            "status": STATUS_STALE,
            "last_session": None,
            "detail": f"{len(overdue)} 笔该退未退 (目标日已过): {', '.join(overdue[:6])}",
        }
    return {
        **base,
        **empty,
        "status": STATUS_OK,
        "detail": f"无逾期未平仓 (在持 {len(rows)} 笔)",
    }


def check_research_data(repo_root: Path, calendar: Path, as_of: str) -> dict:
    """研究数据新鲜度 (R312 C9): 组合 ``research_freshness.check_freshness``。

    单一实现: 数据集清单/会话语义/court 容差全部由该模块持有, 本函数只把
    「N 类陈旧」折成一条检查并逐类点名 — 复制清单会立刻漂移。
    """
    base = {"name": "research_data", "artifact": str(repo_root)}
    empty = {
        "last_session": None,
        "missing_sessions": None,
        "missing_first": None,
        "missing_last": None,
    }
    try:
        report = check_freshness(repo_root=repo_root, calendar_path=calendar, today=as_of)
    except LhbFetchError as exc:
        return {
            **base,
            **empty,
            "status": STATUS_CORRUPT,
            "detail": f"研究数据新鲜度不可判定 ({exc.code})",
        }
    datasets = report.get("datasets") or []
    stale = [str(row.get("dataset")) for row in datasets if row.get("stale")]
    if not datasets:
        return {**base, **empty, "status": STATUS_NEVER, "detail": "研究数据新鲜度无数据集"}
    if stale:
        return {
            **base,
            **empty,
            "status": STATUS_STALE,
            "detail": f"研究数据陈旧 {len(stale)}/{len(datasets)} 类: {', '.join(stale)}",
        }
    return {
        **base,
        **empty,
        "status": STATUS_OK,
        "detail": f"研究数据 {len(datasets)} 类全鲜",
    }


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 存在但无权信号 = 存活
    return True


def check_scheduler(pid_file: Path) -> dict:
    base = {"name": "scheduler", "artifact": str(pid_file)}
    if not pid_file.is_file():
        return {
            **base,
            "status": STATUS_MISSING,
            "pid": None,
            "detail": "无 daemon pid 文件 — 调度器从未启动或已被清理",
        }
    raw = pid_file.read_text(encoding="utf-8", errors="replace").strip()
    if not raw.isdigit():
        return {
            **base,
            "status": STATUS_CORRUPT,
            "pid": None,
            "detail": f"pid 文件不可解析 ({raw[:20]!r})",
        }
    pid = int(raw)
    if _process_alive(pid):
        return {**base, "status": STATUS_OK, "pid": pid, "detail": f"daemon pid {pid} 存活"}
    return {
        **base,
        "status": STATUS_STALE,
        "pid": pid,
        "detail": f"daemon pid {pid} 无活动进程 (陈旧 pid 文件) — 调度器已死",
    }


def collect(paths: HealthPaths, as_of: str) -> dict:
    """六项判定 → 结构化 payload (纯函数, 只读)。"""
    sessions = load_calendar_sessions(paths.calendar)
    # T-1 语义 + 日历过期判定: 直接复用续传面的单一实现, 不 fork 规则。
    expected = expected_session(paths.calendar, as_of)

    checks = [
        check_scheduler(paths.daemon_pid),
        check_history(paths.pipeline_history, sessions, expected, "v2_pipeline"),
        check_signal_logs(paths.signal_log_dir, sessions, expected),
        check_ledger(paths.ledger, sessions, expected),
        check_history(paths.nightly_history, sessions, expected, "v3_nightly"),
        check_history(paths.research_history, sessions, expected, "research_refresh"),
        check_overdue_exits(paths.ledger, expected),
        check_research_data(paths.calendar.parent.parent.parent, paths.calendar, as_of),
    ]
    unhealthy = [c for c in checks if c["status"] != STATUS_OK]
    return {
        "as_of": as_of,
        "expected_session": expected,
        "calendar_sessions": len(sessions),
        "calendar_max": sessions[-1],
        "checks": checks,
        "unhealthy": len(unhealthy),
        "ok": not unhealthy,
        "recovery": [
            command
            for owner, command in RECOVERY_COMMANDS
            if any(c["name"] == owner and c["status"] != STATUS_OK for c in checks)
        ],
    }


def render(payload: dict) -> str:
    lines = [
        f"生产循环健康: {payload['unhealthy']} 项异常 (rc={payload['unhealthy']})",
        f"  as_of={payload['as_of']}  期望会话={payload['expected_session']}"
        f"  日历={payload['calendar_sessions']} 会话 (max {payload['calendar_max']})",
    ]
    for check in payload["checks"]:
        mark = "OK  " if check["status"] == STATUS_OK else "警报"
        lines.append(f"  [{mark}] {check['name']:<17} {check['detail']}")
    if payload["recovery"]:
        lines.append("恢复 (外部调度职责, 哨兵只列命令不执行):")
        for command in payload["recovery"]:
            lines.append(f"  {command}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--as-of", default=None, help="判定日 YYYYMMDD (默认今日)")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = parser.parse_args(argv)

    as_of = normalize_day(args.as_of) if args.as_of else None
    if as_of is None:
        from datetime import date

        as_of = date.today().strftime("%Y%m%d")

    try:
        payload = collect(DEFAULT_PATHS, as_of)
    except LhbFetchError as exc:
        print(
            json.dumps(
                {"ok": False, "code": exc.code, "details": exc.details, "as_of": as_of},
                ensure_ascii=False,
            )
        )
        return 3

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(render(payload))
    return payload["unhealthy"]


if __name__ == "__main__":
    raise SystemExit(main())
