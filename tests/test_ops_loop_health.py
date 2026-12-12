"""生产循环活性哨兵契约 (R311) — hermetic 夹具世界, 零生产数据。

被验契约 (scripts/ops_loop_health.py):
- 六项判定 (scheduler / v2_pipeline / v2_signals / v2_ledger / v3_nightly /
  research_refresh) 逐项 last_session / missing_sessions / status;
- 期望会话复用 ``fetch_lhb_daily.expected_session`` 的 T-1 语义 (不 fork);
- as_of 当日会话不判定 (盘中不假响); 周末/假日 as_of 与交易日同判;
- rc = 非 ok 项数; 日历缺失/过期 = 类型化 rc=3 (分类不可信即运维缺口);
- 只读零写; 同输入逐字节同输出。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ops_loop_health as health  # noqa: E402

# 工作日会话 (跳过 20261212/13 周末), 日历延伸到 as_of 之后以满足非过期判定。
SESSIONS = [
    "20261203",
    "20261204",
    "20261207",
    "20261208",
    "20261209",
    "20261210",
    "20261211",
    "20261214",
    "20261215",
]
EXPECTED_DEFAULT = "20261211"  # as_of=20261212 (周六) 的期望会话


def _write_history(path: Path, days: list[str], stage: str = "ok") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps({"date": day, "stage": stage, "rc": 0}) + "\n" for day in days),
        encoding="utf-8",
    )


def _write_ledger(
    path: Path, trade_dates: list[str], open_trades: list[tuple[str, str, str]] | None = None
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE daily_valuations ("
            "ledger_id TEXT, trade_date TEXT, cash REAL, market_value REAL, nav REAL)"
        )
        conn.execute(
            "CREATE TABLE trades (ticker TEXT, state TEXT, forced_exit_target_date TEXT)"
        )
        for ticker, state, target in open_trades or []:
            conn.execute("INSERT INTO trades VALUES (?, ?, ?)", (ticker, state, target))
        for day in trade_dates:
            iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
            conn.execute(
                "INSERT INTO daily_valuations VALUES ('daily-action-v2', ?, 1.0, 0.0, 1.0)",
                (iso,),
            )
        conn.commit()
    finally:
        conn.close()


def _world(
    tmp_path: Path,
    *,
    pipeline_days: list[str] | None = None,
    nightly_days: list[str] | None = None,
    research_days: list[str] | None = None,
    signal_days: list[str] | None = None,
    valuation_days: list[str] | None = None,
    open_trades: list[tuple[str, str, str]] | None = None,
    pid: int | None = None,
    calendar: list[str] | None = None,
) -> health.HealthPaths:
    """构造完整夹具世界 (默认全部健康), 返回注入路径。"""
    root = tmp_path / "repo"
    sessions = SESSIONS if calendar is None else calendar
    paths = health.HealthPaths(
        calendar=root / "data" / "reports" / "trade_calendar.json",
        pipeline_history=root / "logs" / "cron" / "status_history.jsonl",
        nightly_history=root / "logs" / "cron" / "v3_nightly_history.jsonl",
        research_history=root / "logs" / "cron" / "research_refresh_history.jsonl",
        signal_log_dir=root / "data" / "reports" / "setup_output_log",
        ledger=root / "data" / "paper_trading_v2" / "ledger.sqlite3",
        daemon_pid=root / "logs" / ".daily_daemon.pid",
    )
    paths.calendar.parent.mkdir(parents=True, exist_ok=True)
    paths.calendar.write_text(json.dumps(sessions), encoding="utf-8")

    healthy = [EXPECTED_DEFAULT]
    _write_history(paths.pipeline_history, healthy if pipeline_days is None else pipeline_days)
    _write_history(paths.nightly_history, healthy if nightly_days is None else nightly_days)
    _write_history(paths.research_history, healthy if research_days is None else research_days)
    _write_ledger(
        paths.ledger,
        healthy if valuation_days is None else valuation_days,
        open_trades,
    )
    paths.signal_log_dir.mkdir(parents=True, exist_ok=True)
    for day in healthy if signal_days is None else signal_days:
        (paths.signal_log_dir / f"{day}.jsonl").write_text("", encoding="utf-8")
    paths.daemon_pid.parent.mkdir(parents=True, exist_ok=True)
    paths.daemon_pid.write_text(str(os.getpid() if pid is None else pid), encoding="utf-8")
    return paths


def _by_name(payload: dict) -> dict[str, dict]:
    return {check["name"]: check for check in payload["checks"]}


@pytest.fixture(autouse=True)
def _fresh_research_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认研究数据全鲜 (隔离真实数据集; 单测按需覆盖 check_freshness)。"""

    def _fake(*, repo_root, calendar_path, today):
        return {
            "today": today,
            "expected_session": None,
            "datasets": [
                {"dataset": name, "stale": False, "latest": today, "expected": today}
                for name in (
                    "bars", "lhb", "court", "price_cache", "fund_flow_cache", "industry_index"
                )
            ],
        }

    monkeypatch.setattr(health, "check_freshness", _fake)


# ---------------------------------------------------------------- 健康基线


def test_all_producers_current_is_ok(tmp_path: Path) -> None:
    payload = health.collect(_world(tmp_path), "20261212")
    assert payload["expected_session"] == EXPECTED_DEFAULT
    assert payload["unhealthy"] == 0
    assert payload["ok"] is True
    assert payload["recovery"] == []
    assert [c["status"] for c in payload["checks"]] == ["ok"] * 8


def test_render_lists_every_check(tmp_path: Path) -> None:
    text = health.render(health.collect(_world(tmp_path), "20261212"))
    for name in (
        "scheduler",
        "v2_pipeline",
        "v2_signals",
        "v2_ledger",
        "v3_nightly",
        "research_refresh",
        "v2_exits",
        "research_data",
    ):
        assert name in text


# ------------------------------------------------------------ 陈旧与缺失判定


def test_stale_pipeline_counts_missing_sessions_exactly(tmp_path: Path) -> None:
    """最后执行 20261207, 期望 20261211 → 缺 1208/1209/1210/1211 共 4 个。"""
    paths = _world(tmp_path, pipeline_days=["20261207"])
    check = _by_name(health.collect(paths, "20261212"))["v2_pipeline"]
    assert check["status"] == "stale"
    assert check["last_session"] == "20261207"
    assert check["missing_sessions"] == 4
    assert check["missing_first"] == "20261208"
    assert check["missing_last"] == "20261211"


def test_missing_history_file_is_not_ok(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.pipeline_history.unlink()
    payload = health.collect(paths, "20261212")
    assert _by_name(payload)["v2_pipeline"]["status"] == "missing"
    assert payload["unhealthy"] == 1


def test_corrupt_history_is_not_ok(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.nightly_history.write_text("not-json\n{]\n", encoding="utf-8")
    check = _by_name(health.collect(paths, "20261212"))["v3_nightly"]
    assert check["status"] == "corrupt"
    assert check["last_session"] is None


def test_partial_corruption_keeps_last_known_session(tmp_path: Path) -> None:
    paths = _world(tmp_path, nightly_days=["20261203"])
    with paths.nightly_history.open("a", encoding="utf-8") as handle:
        handle.write("garbage\n")
    check = _by_name(health.collect(paths, "20261212"))["v3_nightly"]
    assert check["status"] == "stale"
    assert check["last_session"] == "20261203"
    assert check["bad_rows"] == 1


def test_signal_log_gap_reports_last_covered_day(tmp_path: Path) -> None:
    paths = _world(tmp_path, signal_days=["20261209"])
    check = _by_name(health.collect(paths, "20261212"))["v2_signals"]
    assert check["status"] == "stale"
    assert check["last_session"] == "20261209"
    assert check["missing_sessions"] == 2


def test_signal_log_sibling_artifacts_are_not_coverage(tmp_path: Path) -> None:
    """<day>.scan_runs/<day>.capacity 兄弟工件不得冒充当日信号证据 (R82 家族)。"""
    paths = _world(tmp_path, signal_days=["20261209"])
    (paths.signal_log_dir / "20261210.scan_runs.jsonl").write_text("", encoding="utf-8")
    (paths.signal_log_dir / "20261211.capacity.jsonl").write_text("", encoding="utf-8")
    check = _by_name(health.collect(paths, "20261212"))["v2_signals"]
    assert check["status"] == "stale"
    assert check["last_session"] == "20261209"


def test_ledger_valuation_staleness(tmp_path: Path) -> None:
    paths = _world(tmp_path, valuation_days=["20261210"])
    check = _by_name(health.collect(paths, "20261212"))["v2_ledger"]
    assert check["status"] == "stale"
    assert check["last_session"] == "20261210"
    assert check["missing_sessions"] == 1


def test_ledger_absent_is_not_ok(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.ledger.unlink()
    assert _by_name(health.collect(paths, "20261212"))["v2_ledger"]["status"] == "missing"


def test_ledger_without_valuations_is_never(tmp_path: Path) -> None:
    paths = _world(tmp_path, valuation_days=[])
    check = _by_name(health.collect(paths, "20261212"))["v2_ledger"]
    assert check["status"] == "never"
    assert check["last_session"] is None


# ------------------------------------------------------------------ 调度进程


def test_dead_pid_is_reported_as_dead_scheduler(tmp_path: Path) -> None:
    paths = _world(tmp_path, pid=999_999_999)
    check = _by_name(health.collect(paths, "20261212"))["scheduler"]
    assert check["status"] == "stale"
    assert check["pid"] == 999_999_999
    assert "无活动进程" in check["detail"]


def test_absent_pid_file_is_missing_scheduler(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.daemon_pid.unlink()
    assert _by_name(health.collect(paths, "20261212"))["scheduler"]["status"] == "missing"


def test_undecodable_pid_file_is_corrupt(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.daemon_pid.write_text("not-a-pid", encoding="utf-8")
    assert _by_name(health.collect(paths, "20261212"))["scheduler"]["status"] == "corrupt"


# ------------------------------------------------------------ 日历语义 (T-1)


def test_same_day_session_is_not_judged(tmp_path: Path) -> None:
    """as_of 当日 = 会话日且当日管道尚未跑 → 不得报缺 (T-1 语义, 盘中不假响)。"""
    paths = _world(tmp_path, pipeline_days=["20261210"])
    payload = health.collect(paths, "20261211")
    assert payload["expected_session"] == "20261210"
    assert _by_name(payload)["v2_pipeline"]["status"] == "ok"


def test_weekend_as_of_uses_last_session(tmp_path: Path) -> None:
    payload = health.collect(_world(tmp_path), "20261213")  # 周日
    assert payload["expected_session"] == "20261211"


def test_calendar_missing_is_typed_rejection(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.calendar.unlink()
    with pytest.raises(Exception) as excinfo:
        health.collect(paths, "20261212")
    assert "calendar_not_found" in str(excinfo.value)


def test_stale_calendar_is_typed_rejection(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.calendar.write_text(json.dumps(["20261203", "20261204"]), encoding="utf-8")
    with pytest.raises(Exception) as excinfo:
        health.collect(paths, "20261212")
    assert "calendar_stale" in str(excinfo.value)


# --------------------------------------------------------- CLI 契约与只读性


def test_cli_rc_equals_unhealthy_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _world(
        tmp_path,
        pipeline_days=["20261207"],
        signal_days=["20261209"],
        pid=999_999_999,
    )
    monkeypatch.setattr(health, "DEFAULT_PATHS", paths)
    assert health.main(["--as-of", "20261212", "--json"]) == 3


def test_cli_healthy_rc_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "DEFAULT_PATHS", _world(tmp_path))
    assert health.main(["--as-of", "20261212"]) == 0


def test_cli_calendar_error_returns_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _world(tmp_path)
    paths.calendar.unlink()
    monkeypatch.setattr(health, "DEFAULT_PATHS", paths)
    assert health.main(["--as-of", "20261212", "--json"]) == 3


def test_cli_recovery_commands_only_when_unhealthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(health, "DEFAULT_PATHS", _world(tmp_path))
    assert health.main(["--as-of", "20261212"]) == 0
    assert "daily_daemon.sh" not in capsys.readouterr().out

    # R312: 恢复命令按检查项归属 —— daemon 重启建议只在 scheduler 非 ok 时出现
    broken = _world(tmp_path / "broken", pid=999_999_999)
    monkeypatch.setattr(health, "DEFAULT_PATHS", broken)
    assert health.main(["--as-of", "20261212"]) == 1
    assert "daily_daemon.sh" in capsys.readouterr().out


def test_recovery_absent_when_only_producers_stale(tmp_path: Path) -> None:
    """R312: scheduler 已 OK 时不建议重启 daemon (误导性指令收口)。"""
    paths = _world(tmp_path, pipeline_days=["20261207"], signal_days=["20261209"])
    payload = health.collect(paths, "20261212")
    assert _by_name(payload)["scheduler"]["status"] == "ok"
    assert payload["unhealthy"] == 2  # pipeline + signals (ledger/nightly/research 夹具健康)
    assert payload["recovery"] == []


def test_recovery_present_when_scheduler_dead(tmp_path: Path) -> None:
    paths = _world(tmp_path, pid=999_999_999)
    payload = health.collect(paths, "20261212")
    assert payload["recovery"] == [
        "nohup bash scripts/daily_daemon.sh >> logs/cron/daemon.log 2>&1 &"
    ]


def test_overdue_exit_position_is_flagged(tmp_path: Path) -> None:
    """未平仓且 T+10 目标日已过 = 该退未退 (经济风险面, R312 C3)。"""
    paths = _world(
        tmp_path,
        open_trades=[("600162", "open", "2026-12-09"), ("000566", "exit_pending", "2026-12-08")],
    )
    payload = health.collect(paths, "20261212")
    check = _by_name(payload)["v2_exits"]
    assert check["status"] == "stale"
    assert "2 笔该退未退" in check["detail"]
    assert "000566@20261208" in check["detail"] and "600162@20261209" in check["detail"]


def test_target_equal_to_expected_session_is_overdue(tmp_path: Path) -> None:
    """目标日 == 期望会话 (已收盘的最后一个交易日) 仍 open = 当日开盘该退未退。"""
    paths = _world(tmp_path, open_trades=[("600162", "open", "2026-12-11")])
    check = _by_name(health.collect(paths, "20261212"))["v2_exits"]
    assert check["status"] == "stale"
    assert "600162@20261211" in check["detail"]


def test_future_target_or_closed_position_is_ok(tmp_path: Path) -> None:
    paths = _world(
        tmp_path,
        open_trades=[
            ("600162", "open", "2026-12-14"),   # 目标日仍在未来
            ("000566", "closed", "2026-12-01"),  # 已平仓, 目标日过去无妨
            ("301234", "skipped", "2026-12-01"),
        ],
    )
    check = _by_name(health.collect(paths, "20261212"))["v2_exits"]
    assert check["status"] == "ok"
    assert "无逾期未平仓" in check["detail"]


def test_exit_check_on_missing_ledger_is_missing(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    paths.ledger.unlink()
    payload = health.collect(paths, "20261212")
    assert _by_name(payload)["v2_exits"]["status"] == "missing"
    assert payload["unhealthy"] == 2  # ledger + exits


def test_exit_check_without_trades_table_is_corrupt(tmp_path: Path) -> None:
    paths = _world(tmp_path)
    conn = sqlite3.connect(paths.ledger)
    conn.execute("DROP TABLE trades")
    conn.commit()
    conn.close()
    assert _by_name(health.collect(paths, "20261212"))["v2_exits"]["status"] == "corrupt"


def test_research_data_stale_names_datasets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """研究数据陈旧 → 非 ok 且逐类点名 (复用 check_freshness 单一实现)。"""

    def _fake(*, repo_root, calendar_path, today):
        return {
            "datasets": [
                {"dataset": "bars", "stale": True},
                {"dataset": "lhb", "stale": False},
                {"dataset": "court", "stale": True},
            ]
        }

    monkeypatch.setattr(health, "check_freshness", _fake)
    check = _by_name(health.collect(_world(tmp_path), "20261212"))["research_data"]
    assert check["status"] == "stale"
    assert "2/3" in check["detail"]
    assert "bars" in check["detail"] and "court" in check["detail"]


def test_research_data_all_fresh_is_ok(tmp_path: Path) -> None:
    check = _by_name(health.collect(_world(tmp_path), "20261212"))["research_data"]
    assert check["status"] == "ok"
    assert "6 类全鲜" in check["detail"]


def test_cli_output_is_deterministic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    paths = _world(tmp_path, pipeline_days=["20261209"], valuation_days=["20261210"])
    monkeypatch.setattr(health, "DEFAULT_PATHS", paths)
    health.main(["--as-of", "20261212", "--json"])
    first = capsys.readouterr().out
    health.main(["--as-of", "20261212", "--json"])
    second = capsys.readouterr().out
    assert first == second
    assert json.loads(first) == health.collect(paths, "20261212")


def test_tool_writes_nothing(tmp_path: Path) -> None:
    paths = _world(tmp_path, pipeline_days=["20261209"])
    root = paths.calendar.parent.parent.parent

    def snapshot() -> dict[str, tuple[int, int]]:
        return {
            str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    before = snapshot()
    health.collect(paths, "20261212")
    health.render(health.collect(paths, "20261212"))
    assert snapshot() == before
